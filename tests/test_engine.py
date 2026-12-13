"""Sending and follow-up logic, end to end against the fake Gmail service."""

from dataclasses import replace
from datetime import timedelta

import pytest

from gmail_merge.config import FollowUp
from gmail_merge.contacts import load_contacts
from gmail_merge.engine import RateLimiter, TemplateFieldsError, is_due, next_followup
from gmail_merge.gmail import SendingLimitError
from gmail_merge.store import ContactRow

from .conftest import T0


def contacts_of(h):
    return load_contacts(h.dir / "contacts.csv").contacts


def row(status="sent", stage=0, last_sent=T0):
    return ContactRow(
        campaign="c",
        email="a@example.com",
        data={},
        status=status,
        stage=stage,
        thread_id="t1",
        gmail_id="m1",
        rfc_message_id="<m1@x>",
        subject="Hi",
        first_sent_at=T0,
        last_sent_at=last_sent,
        replied_at=None,
        bounced_at=None,
        last_error=None,
    )


STEPS = [FollowUp(after_days=3, template=None), FollowUp(after_days=4, template=None)]


# -- pure follow-up scheduling ------------------------------------------------


def test_is_due():
    assert not is_due(T0, 3, T0 + timedelta(days=2, hours=23))
    assert is_due(T0, 3, T0 + timedelta(days=3))
    assert not is_due(None, 3, T0 + timedelta(days=30))
    assert is_due(T0, 0.5, T0 + timedelta(hours=12))


def test_next_followup_first_step():
    assert next_followup(row(), STEPS, T0 + timedelta(days=3)) == (1, STEPS[0])
    assert next_followup(row(), STEPS, T0 + timedelta(days=2)) is None


def test_next_followup_second_step_counts_from_previous_email():
    last = T0 + timedelta(days=3)
    assert next_followup(row(stage=1, last_sent=last), STEPS, last + timedelta(days=3)) is None
    assert next_followup(row(stage=1, last_sent=last), STEPS, last + timedelta(days=4)) == (
        2,
        STEPS[1],
    )


def test_next_followup_sequence_finished():
    assert next_followup(row(stage=2), STEPS, T0 + timedelta(days=99)) is None


@pytest.mark.parametrize("status", ["replied", "bounced", "pending", "failed"])
def test_next_followup_only_for_sent_contacts(status):
    assert next_followup(row(status=status), STEPS, T0 + timedelta(days=99)) is None


def test_rate_limiter_skips_first_wait_then_sleeps_in_range():
    sleeps = []
    limiter = RateLimiter(5, 10, sleep=sleeps.append)
    assert limiter.wait() == 0
    for _ in range(20):
        limiter.wait()
    assert len(sleeps) == 20
    assert all(5 <= s <= 10 for s in sleeps)


def test_rate_limiter_zero_delay_does_not_sleep():
    sleeps = []
    limiter = RateLimiter(0, 0, sleep=sleeps.append)
    limiter.wait()
    limiter.wait()
    assert sleeps == []


# -- first email --------------------------------------------------------------


def test_dry_run_sends_nothing_and_writes_nothing(harness):
    h = harness()
    result = h.engine.send(contacts_of(h), dry_run=True)
    assert result.previewed == 3
    assert h.gmail.sent == []
    assert h.gmail.calls == []  # did not even need to sign in
    assert h.store.list("test-campaign") == []
    preview = "\n".join(h.logs)
    assert "Subject: Hello Acme" in preview
    assert "Hi Ana, a note for Acme." in preview


def test_send_delivers_personalized_emails_and_tracks_them(harness):
    h = harness()
    result = h.engine.send(contacts_of(h))
    assert result.sent == 3 and result.failed == 0
    assert [m["message"]["To"] for m in h.gmail.sent] == [
        "ana@example.com",
        "bo@example.org",
        "cy@example.net",
    ]
    first = h.gmail.sent[0]["message"]
    assert first["Subject"] == "Hello Acme"
    assert "Hi Ana, a note for Acme." in first.get_payload(decode=True).decode()

    tracked = h.store.get("test-campaign", "ana@example.com")
    assert tracked.status == "sent" and tracked.stage == 0
    assert tracked.thread_id == h.gmail.sent[0]["threadId"]
    assert tracked.rfc_message_id.startswith("<m")
    assert tracked.subject == "Hello Acme"
    assert tracked.first_sent_at == T0
    # random delay between sends, none before the first one
    assert len(h.sleeps) == 2 and all(1 <= s <= 2 for s in h.sleeps)


def test_send_is_resumable_and_never_emails_twice(harness):
    h = harness()
    h.engine.send(contacts_of(h), limit=1)
    assert len(h.gmail.sent) == 1
    result = h.engine.send(contacts_of(h))
    assert result.sent == 2 and result.skipped == 1
    result = h.engine.send(contacts_of(h))
    assert result.sent == 0 and result.skipped == 3
    assert len(h.gmail.sent) == 3


def test_new_contacts_added_later_are_picked_up(harness):
    h = harness()
    h.engine.send(contacts_of(h))
    with open(h.dir / "contacts.csv", "a", encoding="utf-8") as fh:
        fh.write("dee@example.com,Dee,Hooli\n")
    result = h.engine.send(contacts_of(h))
    assert result.sent == 1
    assert h.gmail.sent[-1]["message"]["To"] == "dee@example.com"


def test_missing_template_values_stop_before_sending(harness):
    h = harness(
        contacts="email,first_name,company\nana@example.com,Ana,\nbo@example.org,Bo,Globex\n"
    )
    with pytest.raises(TemplateFieldsError) as info:
        h.engine.send(contacts_of(h))
    assert info.value.problems == [("ana@example.com", {"company"})]
    assert h.gmail.sent == []


def test_allow_missing_renders_empty_values(harness):
    h = harness(contacts="email,first_name,company\nana@example.com,Ana,\n")
    assert h.engine.send(contacts_of(h), allow_missing=True).sent == 1
    assert h.gmail.sent[0]["message"]["Subject"] == "Hello"


def test_daily_limit_caps_a_run_and_the_next_one(harness):
    h = harness(daily_limit=2)
    assert h.engine.send(contacts_of(h)).sent == 2
    result = h.engine.send(contacts_of(h))
    assert result.sent == 0 and "daily limit" in result.stopped
    h.clock.advance(hours=24, minutes=1)
    assert h.engine.send(contacts_of(h)).sent == 1


def test_confirmation_can_cancel(harness):
    h = harness()
    asked = []
    result = h.engine.send(contacts_of(h), confirm=lambda n, who: asked.append((n, who)) or False)
    assert asked == [(3, "me@example.com")]
    assert result.stopped == "cancelled" and h.gmail.sent == []


def test_failed_send_is_recorded_and_retried(harness, monkeypatch):
    h = harness()
    real_send = h.client.send

    def flaky(message, thread_id=None):
        if message["To"] == "bo@example.org":
            raise RuntimeError("Invalid To header")
        return real_send(message, thread_id)

    monkeypatch.setattr(h.client, "send", flaky)
    result = h.engine.send(contacts_of(h))
    assert (result.sent, result.failed) == (2, 1)
    failed = h.store.get("test-campaign", "bo@example.org")
    assert failed.status == "failed" and "Invalid To" in failed.last_error

    monkeypatch.setattr(h.client, "send", real_send)
    assert h.engine.send(contacts_of(h)).sent == 1
    assert h.store.get("test-campaign", "bo@example.org").status == "sent"


def test_gmail_sending_limit_stops_the_run(harness, monkeypatch):
    h = harness()
    calls = []

    def limited(message, thread_id=None):
        calls.append(message["To"])
        raise SendingLimitError("Mail sending limit exceeded")

    monkeypatch.setattr(h.client, "send", limited)
    result = h.engine.send(contacts_of(h))
    assert calls == ["ana@example.com"]
    assert "sending limit" in result.stopped


def test_from_name_sets_from_header(harness):
    h = harness()
    h.engine.campaign = replace(h.campaign, from_name="Me Myself")
    h.engine.send(contacts_of(h), limit=1)
    assert h.gmail.sent[0]["message"]["From"] == "Me Myself <me@example.com>"


# -- follow-ups -----------------------------------------------------------------


def sent_harness(harness):
    h = harness()
    h.engine.send(contacts_of(h))
    h.gmail.calls.clear()
    return h


def thread_of(h, email):
    return h.store.get("test-campaign", email).thread_id


def test_no_followups_before_they_are_due(harness):
    h = sent_harness(harness)
    h.clock.advance(days=2)
    result = h.engine.followup()
    assert result.sent == 0 and result.not_due == 3
    assert not any(c[0] == "threads.get" for c in h.gmail.calls)  # no API calls needed


def test_followup_sent_in_thread_to_contacts_without_reply(harness):
    h = sent_harness(harness)
    h.gmail.add_message(thread_of(h, "ana@example.com"), sender="Ana <ana@example.com>")
    h.clock.advance(days=3)

    result = h.engine.followup()
    assert (result.sent, result.replied) == (2, 1)
    assert h.store.get("test-campaign", "ana@example.com").status == "replied"

    followups = h.gmail.sent[3:]
    assert [m["message"]["To"] for m in followups] == ["bo@example.org", "cy@example.net"]
    bo = h.store.get("test-campaign", "bo@example.org")
    first = h.gmail.sent[1]
    fu = followups[0]
    assert fu["threadId"] == first["threadId"] == bo.thread_id
    assert fu["message"]["Subject"] == "Re: Hello Globex"
    assert fu["message"]["In-Reply-To"] == f"<{first['id']}@mail.gmail.com>"
    assert "Hi Bo, bumping this." in fu["message"].get_payload(decode=True).decode()
    assert bo.stage == 1 and bo.last_sent_at == h.clock.now


def test_full_sequence_then_stop(harness):
    h = sent_harness(harness)
    h.clock.advance(days=3)
    assert h.engine.followup().sent == 3

    h.clock.advance(days=3)
    assert h.engine.followup().sent == 0  # step 2 waits 4 days after step 1

    h.clock.advance(days=1)
    result = h.engine.followup()
    assert result.sent == 3
    assert h.gmail.sent[-1]["message"]["Subject"] == "Last note, Cy"
    assert {r.stage for r in h.store.list("test-campaign")} == {2}

    h.clock.advance(days=30)
    result = h.engine.followup()
    assert result.sent == 0 and result.not_due == 0
    assert len(h.gmail.sent) == 9


def test_reply_after_first_followup_stops_the_sequence(harness):
    h = sent_harness(harness)
    h.clock.advance(days=3)
    h.engine.followup()
    h.gmail.add_message(thread_of(h, "cy@example.net"), sender="cy@example.net")
    h.clock.advance(days=4)
    result = h.engine.followup()
    assert result.sent == 2 and result.replied == 1
    assert "cy@example.net" not in [m["message"]["To"] for m in h.gmail.sent[6:]]


def test_bounce_stops_followups(harness):
    h = sent_harness(harness)
    h.gmail.add_message(
        thread_of(h, "bo@example.org"),
        sender="Mail Delivery Subsystem <mailer-daemon@googlemail.com>",
        subject="Delivery Status Notification (Failure)",
    )
    h.clock.advance(days=3)
    result = h.engine.followup()
    assert result.bounced == 1 and result.sent == 2
    assert h.store.get("test-campaign", "bo@example.org").status == "bounced"


def test_out_of_office_does_not_stop_followups(harness):
    h = sent_harness(harness)
    h.gmail.add_message(
        thread_of(h, "ana@example.com"),
        sender="ana@example.com",
        subject="Automatic reply: Hello Acme",
        headers={"Auto-Submitted": "auto-replied"},
    )
    h.clock.advance(days=3)
    assert h.engine.followup().sent == 3


def test_followup_dry_run_checks_replies_but_changes_nothing(harness):
    h = sent_harness(harness)
    h.gmail.add_message(thread_of(h, "ana@example.com"), sender="ana@example.com")
    h.clock.advance(days=3)
    result = h.engine.followup(dry_run=True)
    assert (result.previewed, result.replied) == (2, 1)
    assert len(h.gmail.sent) == 3
    assert {r.status for r in h.store.list("test-campaign")} == {"sent"}
    assert "follow-up 1" in "\n".join(h.logs)


def test_unreadable_thread_is_skipped(harness, monkeypatch):
    h = sent_harness(harness)
    real = h.client.get_thread
    bad = thread_of(h, "ana@example.com")

    def get_thread(thread_id):
        if thread_id == bad:
            raise RuntimeError("Requested entity was not found")
        return real(thread_id)

    monkeypatch.setattr(h.client, "get_thread", get_thread)
    h.clock.advance(days=3)
    result = h.engine.followup()
    assert result.sent == 2 and result.skipped == 1
    assert h.store.get("test-campaign", "ana@example.com").stage == 0


def test_followups_respect_daily_limit(harness):
    h = harness(daily_limit=3)
    h.engine.send(contacts_of(h))
    h.clock.advance(hours=12)
    h.engine.campaign = replace(
        h.campaign, followups=[FollowUp(0.25, h.campaign.followups[0].template)]
    )
    result = h.engine.followup()
    assert result.sent == 0 and "daily limit" in result.stopped


def test_refresh_updates_statuses(harness):
    h = sent_harness(harness)
    h.gmail.add_message(thread_of(h, "ana@example.com"), sender="ana@example.com")
    h.gmail.add_message(
        thread_of(h, "cy@example.net"),
        sender="postmaster@example.net",
        subject="Undeliverable: Hello",
    )
    result = h.engine.refresh()
    assert (result.replied, result.bounced) == (1, 1)
    assert h.store.summary("test-campaign") == {
        "pending": 0,
        "sent": 1,
        "replied": 1,
        "bounced": 1,
        "failed": 0,
    }


def test_no_followups_configured(harness):
    h = sent_harness(harness)
    h.engine.campaign = replace(h.campaign, followups=[])
    assert h.engine.followup().sent == 0
    assert "No follow-ups configured" in h.logs[-1]
