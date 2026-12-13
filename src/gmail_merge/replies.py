"""Decide from a Gmail thread whether a contact replied or the message bounced.

Works on the dict returned by ``users.threads.get`` (``format="metadata"``).
"""

from __future__ import annotations

import enum
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import getaddresses

BOUNCE_SENDERS = ("mailer-daemon", "postmaster")
BOUNCE_SUBJECT_PREFIXES = (
    "delivery status notification",
    "undeliverable",
    "undelivered mail",
    "mail delivery failed",
    "delivery failure",
    "returned mail",
    "failure notice",
    "mail delivery subsystem",
)
AUTO_REPLY_SUBJECT_PREFIXES = (
    "automatic reply",
    "auto reply",
    "auto-reply",
    "autoreply",
    "out of office",
    "out of the office",
    "away from the office",
    "abwesenheitsnotiz",
    "réponse automatique",
    "respuesta automática",
)
SKIP_LABELS = {"SENT", "DRAFT"}


class ThreadState(enum.Enum):
    NO_REPLY = "no_reply"
    REPLIED = "replied"
    BOUNCED = "bounced"


@dataclass(frozen=True)
class ThreadCheck:
    state: ThreadState
    at: datetime | None = None
    auto_replies: int = 0


def headers_of(message: dict) -> dict[str, str]:
    """Header name (lower-cased) -> value for a Gmail API message resource."""
    headers = message.get("payload", {}).get("headers", []) or []
    return {h.get("name", "").lower(): h.get("value", "") for h in headers}


def sender_address(headers: dict[str, str]) -> tuple[str, str]:
    """(display name, address) of the From header, address lower-cased."""
    parsed = getaddresses([headers.get("from", "")])
    if not parsed:
        return "", ""
    name, address = parsed[0]
    return name.strip(), address.strip().lower()


def is_bounce(headers: dict[str, str]) -> bool:
    name, address = sender_address(headers)
    local = address.split("@", 1)[0]
    if local in BOUNCE_SENDERS or name.lower() == "mail delivery subsystem":
        return True
    if headers.get("x-failed-recipients"):
        return True
    subject = headers.get("subject", "").strip().lower()
    return subject.startswith(BOUNCE_SUBJECT_PREFIXES)


def is_auto_reply(headers: dict[str, str]) -> bool:
    auto_submitted = headers.get("auto-submitted", "").strip().lower()
    if auto_submitted and auto_submitted != "no":
        return True
    if headers.get("x-autoreply") or headers.get("x-autorespond"):
        return True
    if headers.get("precedence", "").strip().lower() in ("auto_reply", "bulk", "junk"):
        return True
    subject = headers.get("subject", "").strip().lower()
    return subject.startswith(AUTO_REPLY_SUBJECT_PREFIXES)


def _message_time(message: dict) -> datetime | None:
    raw = message.get("internalDate")
    if raw is None:
        return None
    try:
        return datetime.fromtimestamp(int(raw) / 1000, tz=timezone.utc)
    except (TypeError, ValueError):
        return None


def classify_thread(
    thread: dict,
    my_addresses: Iterable[str],
    *,
    count_auto_replies: bool = False,
) -> ThreadCheck:
    """Look at every message in ``thread`` that we did not send ourselves.

    * a bounce notification (mailer-daemon, postmaster, X-Failed-Recipients) -> BOUNCED
    * an auto-reply / out-of-office -> ignored unless ``count_auto_replies``
    * anything else from someone else -> REPLIED
    """
    mine = {a.strip().lower() for a in my_addresses if a}
    auto_replies = 0
    messages = sorted(thread.get("messages", []) or [], key=lambda m: int(m.get("internalDate", 0)))
    for message in messages:
        if SKIP_LABELS & set(message.get("labelIds", []) or []):
            continue
        headers = headers_of(message)
        _, address = sender_address(headers)
        if address and address in mine:
            continue
        if is_bounce(headers):
            return ThreadCheck(ThreadState.BOUNCED, _message_time(message), auto_replies)
        if is_auto_reply(headers) and not count_auto_replies:
            auto_replies += 1
            continue
        return ThreadCheck(ThreadState.REPLIED, _message_time(message), auto_replies)
    return ThreadCheck(ThreadState.NO_REPLY, None, auto_replies)
