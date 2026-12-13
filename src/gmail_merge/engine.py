"""Sending the first email and the follow-ups of a campaign."""

from __future__ import annotations

import random
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from gmail_merge.config import Campaign, FollowUp
from gmail_merge.contacts import Contact
from gmail_merge.gmail import Mailer, SendingLimitError, build_message, reply_subject
from gmail_merge.replies import ThreadCheck, ThreadState, classify_thread
from gmail_merge.store import (
    DONE_STATUSES,
    SENT,
    ContactRow,
    Store,
    utcnow,
)
from gmail_merge.templating import EmailTemplate, RenderedEmail

PREVIEW_SEPARATOR = "-" * 72


class TemplateFieldsError(ValueError):
    """Some contacts lack values that the template needs."""

    def __init__(self, problems: list[tuple[str, set[str]]]):
        self.problems = problems
        lines = [f"  {email}: {', '.join(sorted(fields))}" for email, fields in problems[:10]]
        if len(problems) > 10:
            lines.append(f"  ... and {len(problems) - 10} more")
        super().__init__(
            "these contacts are missing values used in the template "
            "(fill them in, add a default like {{company|your team}}, or pass --allow-missing):\n"
            + "\n".join(lines)
        )


@dataclass
class RunResult:
    sent: int = 0
    previewed: int = 0
    failed: int = 0
    skipped: int = 0
    replied: int = 0
    bounced: int = 0
    not_due: int = 0
    stopped: str | None = None
    errors: list[str] = field(default_factory=list)


class RateLimiter:
    """Random pause between sends, so the messages don't go out in a burst."""

    def __init__(
        self,
        min_delay: float,
        max_delay: float,
        *,
        sleep: Callable[[float], None] = time.sleep,
        rng: random.Random | None = None,
    ):
        self.min_delay = min_delay
        self.max_delay = max(max_delay, min_delay)
        self._sleep = sleep
        self._rng = rng or random.Random()
        self._first = True

    def wait(self) -> float:
        """Call before every send; the first call returns immediately."""
        if self._first:
            self._first = False
            return 0.0
        delay = self._rng.uniform(self.min_delay, self.max_delay)
        if delay > 0:
            self._sleep(delay)
        return delay


def is_due(last_sent_at: datetime | None, after_days: float, now: datetime) -> bool:
    if last_sent_at is None:
        return False
    return now >= last_sent_at + timedelta(days=after_days)


def next_followup(
    row: ContactRow, followups: list[FollowUp], now: datetime
) -> tuple[int, FollowUp] | None:
    """Return (stage number, follow-up) if this contact is due one now, else ``None``.

    ``row.stage`` counts follow-ups already sent (0 = only the first email).
    Each follow-up's ``after_days`` counts from the previous email.
    """
    if row.status != SENT or row.stage >= len(followups):
        return None
    step = followups[row.stage]
    if not is_due(row.last_sent_at, step.after_days, now):
        return None
    return row.stage + 1, step


def format_preview(index: int, total: int, to: str, rendered: RenderedEmail, note: str = "") -> str:
    head = f"[{index}/{total}] To: {to}" + (f"  ({note})" if note else "")
    parts = [
        PREVIEW_SEPARATOR,
        head,
        f"Subject: {rendered.subject or ''}",
        "",
        rendered.text.rstrip(),
    ]
    if rendered.html:
        parts += ["", f"[+ HTML version, {len(rendered.html)} characters]"]
    return "\n".join(parts)


class Engine:
    def __init__(
        self,
        campaign: Campaign,
        store: Store,
        mailer_factory: Callable[[], Mailer],
        *,
        sleep: Callable[[float], None] = time.sleep,
        rng: random.Random | None = None,
        clock: Callable[[], datetime] = utcnow,
        log: Callable[[str], None] = print,
    ):
        self.campaign = campaign
        self.store = store
        self._mailer_factory = mailer_factory
        self._mailer: Mailer | None = None
        self._sleep = sleep
        self._rng = rng or random.Random()
        self.clock = clock
        self.log = log

    @property
    def mailer(self) -> Mailer:
        if self._mailer is None:
            self._mailer = self._mailer_factory()
        return self._mailer

    def _limiter(self) -> RateLimiter:
        return RateLimiter(
            self.campaign.min_delay, self.campaign.max_delay, sleep=self._sleep, rng=self._rng
        )

    def remaining_today(self) -> int:
        used = self.store.sent_in_last_24h(self.clock())
        return max(0, self.campaign.daily_limit - used)

    def _build(self, to: str, rendered: RenderedEmail, **kwargs):
        return build_message(
            to=to,
            rendered=rendered,
            sender=self.mailer.address() if self.campaign.from_name else None,
            sender_name=self.campaign.from_name,
            reply_to=self.campaign.reply_to,
            cc=self.campaign.cc,
            bcc=self.campaign.bcc,
            **kwargs,
        )

    # -- first email -------------------------------------------------------

    def pending_contacts(self, contacts: list[Contact]) -> list[Contact]:
        """Contacts that have not received the first email of this campaign yet."""
        pending = []
        for contact in contacts:
            row = self.store.get(self.campaign.name, contact.email)
            if row is None or row.status not in DONE_STATUSES:
                pending.append(contact)
        return pending

    def send(
        self,
        contacts: list[Contact],
        *,
        dry_run: bool = False,
        limit: int | None = None,
        allow_missing: bool = False,
        confirm: Callable[[int, str], bool] | None = None,
    ) -> RunResult:
        result = RunResult()
        template: EmailTemplate = self.campaign.load_template()
        pending = self.pending_contacts(contacts)
        result.skipped = len(contacts) - len(pending)
        if result.skipped:
            self.log(
                f"{result.skipped} contact(s) already emailed in '{self.campaign.name}', skipping."
            )
        if not pending:
            self.log("Nothing to send.")
            return result

        problems = [(c.email, m) for c in pending if (m := template.missing(c.fields))]
        if problems and not allow_missing:
            raise TemplateFieldsError(problems)

        batch = pending if limit is None else pending[:limit]
        if not dry_run:
            remaining = self.remaining_today()
            if remaining <= 0:
                result.stopped = (
                    f"daily limit reached ({self.campaign.daily_limit} emails per 24h). "
                    "Run again later."
                )
                self.log(result.stopped)
                return result
            if len(batch) > remaining:
                self.log(
                    f"Daily limit: sending {remaining} of {len(batch)} now; "
                    "run 'send' again tomorrow for the rest."
                )
                batch = batch[:remaining]

        if dry_run:
            for i, contact in enumerate(batch, start=1):
                rendered = template.render(contact.fields, strict=not allow_missing)
                self.log(format_preview(i, len(batch), contact.email, rendered))
                result.previewed += 1
            self.log(PREVIEW_SEPARATOR)
            self.log(f"Dry run: {result.previewed} email(s) previewed, nothing was sent.")
            return result

        sender = self.mailer.address()
        if confirm is not None and not confirm(len(batch), sender):
            result.stopped = "cancelled"
            self.log("Cancelled, nothing was sent.")
            return result

        limiter = self._limiter()
        now = self.clock()
        for contact in batch:
            self.store.upsert_pending(self.campaign.name, contact.email, contact.fields, now)
        for i, contact in enumerate(batch, start=1):
            limiter.wait()
            now = self.clock()
            try:
                rendered = template.render(contact.fields, strict=not allow_missing)
                sent = self.mailer.send(self._build(contact.email, rendered))
            except SendingLimitError as exc:
                result.stopped = f"Gmail sending limit reached: {exc}. Run again later."
                self.store.mark_failed(
                    self.campaign.name, contact.email, str(exc), now, initial=True
                )
                self.log(result.stopped)
                break
            except Exception as exc:
                result.failed += 1
                result.errors.append(f"{contact.email}: {exc}")
                self.store.mark_failed(
                    self.campaign.name, contact.email, str(exc), now, initial=True
                )
                self.log(f"[{i}/{len(batch)}] FAILED {contact.email}: {exc}")
                continue
            self.store.mark_sent(self.campaign.name, contact.email, sent, rendered.subject, now)
            result.sent += 1
            self.log(f"[{i}/{len(batch)}] sent to {contact.email}")
        self.log(f"Done: {result.sent} sent, {result.failed} failed.")
        return result

    # -- replies -----------------------------------------------------------

    def check_thread(self, row: ContactRow) -> ThreadCheck | None:
        """Classify the contact's thread; ``None`` if Gmail could not be read."""
        if not row.thread_id:
            return ThreadCheck(ThreadState.NO_REPLY)
        try:
            thread = self.mailer.get_thread(row.thread_id)
        except SendingLimitError:
            raise
        except Exception as exc:
            self.log(f"  {row.email}: could not read thread ({exc}), skipping")
            return None
        return classify_thread(
            thread,
            [self.mailer.address()],
            count_auto_replies=self.campaign.count_auto_replies,
        )

    def _apply_check(
        self, row: ContactRow, check: ThreadCheck | None, result: RunResult, write: bool
    ) -> bool:
        """Record a reply/bounce. Returns True if the contact must not be emailed now."""
        if check is None:
            result.skipped += 1
            return True
        if check.state is ThreadState.REPLIED:
            result.replied += 1
            if write:
                self.store.mark_replied(self.campaign.name, row.email, check.at, self.clock())
            self.log(f"  {row.email}: replied")
            return True
        if check.state is ThreadState.BOUNCED:
            result.bounced += 1
            if write:
                self.store.mark_bounced(self.campaign.name, row.email, check.at, self.clock())
            self.log(f"  {row.email}: bounced")
            return True
        return False

    def refresh(self) -> RunResult:
        """Check every contact still waiting for a reply and update its status."""
        result = RunResult()
        for row in self.store.list(self.campaign.name, statuses=(SENT,)):
            self._apply_check(row, self.check_thread(row), result, write=True)
        return result

    # -- follow-ups --------------------------------------------------------

    def followup(
        self,
        *,
        dry_run: bool = False,
        limit: int | None = None,
        confirm: Callable[[int, str], bool] | None = None,
    ) -> RunResult:
        result = RunResult()
        followups = self.campaign.followups
        if not followups:
            self.log("No follow-ups configured. Add [[followups]] to your campaign file.")
            return result
        templates = [step.load() for step in followups]
        now = self.clock()

        due: list[tuple[ContactRow, int]] = []
        for row in self.store.list(self.campaign.name, statuses=(SENT,)):
            nxt = next_followup(row, followups, now)
            if nxt is None:
                if row.stage < len(followups):
                    result.not_due += 1
                continue
            due.append((row, nxt[0]))

        if not due:
            self.log(f"No follow-ups due right now ({result.not_due} contact(s) waiting).")
            return result

        self.log(f"Checking {len(due)} thread(s) for replies...")
        to_send: list[tuple[ContactRow, int]] = []
        for row, stage in due:
            if not self._apply_check(row, self.check_thread(row), result, write=not dry_run):
                to_send.append((row, stage))

        if limit is not None:
            to_send = to_send[:limit]
        if not dry_run:
            remaining = self.remaining_today()
            if remaining <= 0:
                result.stopped = "daily limit reached. Run again later."
                self.log(result.stopped)
                return result
            to_send = to_send[:remaining]
        if not to_send:
            self.log("No follow-ups to send.")
            return result

        def render(row: ContactRow, stage: int) -> RenderedEmail:
            rendered = templates[stage - 1].render(row.data, strict=False)
            subject = rendered.subject or reply_subject(row.subject)
            return RenderedEmail(subject=subject, text=rendered.text, html=rendered.html)

        if dry_run:
            for i, (row, stage) in enumerate(to_send, start=1):
                self.log(
                    format_preview(
                        i, len(to_send), row.email, render(row, stage), f"follow-up {stage}"
                    )
                )
                result.previewed += 1
            self.log(PREVIEW_SEPARATOR)
            self.log(f"Dry run: {result.previewed} follow-up(s) previewed, nothing was sent.")
            return result

        if confirm is not None and not confirm(len(to_send), self.mailer.address()):
            result.stopped = "cancelled"
            self.log("Cancelled, nothing was sent.")
            return result

        limiter = self._limiter()
        for i, (row, stage) in enumerate(to_send, start=1):
            limiter.wait()
            now = self.clock()
            try:
                rendered = render(row, stage)
                message = self._build(
                    row.email,
                    rendered,
                    in_reply_to=row.rfc_message_id,
                    references=row.rfc_message_id,
                )
                sent = self.mailer.send(message, thread_id=row.thread_id)
            except SendingLimitError as exc:
                result.stopped = f"Gmail sending limit reached: {exc}. Run again later."
                self.log(result.stopped)
                break
            except Exception as exc:
                result.failed += 1
                result.errors.append(f"{row.email}: {exc}")
                self.store.mark_failed(self.campaign.name, row.email, str(exc), now, initial=False)
                self.log(f"[{i}/{len(to_send)}] FAILED follow-up {stage} to {row.email}: {exc}")
                continue
            self.store.mark_followup_sent(self.campaign.name, row.email, stage, sent, now)
            result.sent += 1
            self.log(f"[{i}/{len(to_send)}] follow-up {stage} sent to {row.email}")
        self.log(f"Done: {result.sent} follow-up(s) sent, {result.failed} failed.")
        return result
