"""Shared fixtures. The Gmail API is never contacted: ``FakeGmailService`` stands in for
the object returned by ``googleapiclient.discovery.build("gmail", "v1")``."""

from __future__ import annotations

import base64
import email
import itertools
from datetime import datetime, timezone
from email.message import Message
from pathlib import Path

import pytest

from gmail_merge.config import load_campaign
from gmail_merge.engine import Engine
from gmail_merge.gmail import GmailClient
from gmail_merge.store import Store

ME = "me@example.com"
T0 = datetime(2026, 1, 5, 9, 0, tzinfo=timezone.utc)


class _Request:
    def __init__(self, fn):
        self._fn = fn

    def execute(self):
        return self._fn()


class FakeGmailService:
    """In-memory mailbox behind the fake gmail.v1 resource tree (see ``make_service``)."""

    def __init__(self, address: str = ME):
        self.address = address
        self.sent: list[dict] = []  # {"id", "threadId", "message": email.message.Message}
        self.threads: dict[str, list[dict]] = {}
        self.calls: list[tuple[str, dict]] = []
        self._ids = itertools.count(1)
        self._clock_ms = int(T0.timestamp() * 1000)

    def getProfile(self, userId):
        self.calls.append(("getProfile", {"userId": userId}))
        return _Request(lambda: {"emailAddress": self.address})

    def _tick(self) -> str:
        self._clock_ms += 60_000
        return str(self._clock_ms)

    def _store_message(self, thread_id: str, msg: dict) -> None:
        self.threads.setdefault(thread_id, []).append(msg)

    def add_message(
        self, thread_id: str, *, sender: str, subject: str = "Re: hi", headers=None, labels=None
    ) -> None:
        """Simulate an incoming message (reply, bounce, auto-reply) in a thread."""
        hdrs = [{"name": "From", "value": sender}, {"name": "Subject", "value": subject}]
        for name, value in (headers or {}).items():
            hdrs.append({"name": name, "value": value})
        self._store_message(
            thread_id,
            {
                "id": f"in{next(self._ids)}",
                "threadId": thread_id,
                "labelIds": labels or ["INBOX", "UNREAD"],
                "internalDate": self._tick(),
                "payload": {"headers": hdrs},
            },
        )


class _Messages:
    def __init__(self, svc: FakeGmailService):
        self.svc = svc

    def send(self, userId, body):
        svc = self.svc
        svc.calls.append(("send", {"userId": userId, "body": body}))

        def run():
            parsed: Message = email.message_from_bytes(base64.urlsafe_b64decode(body["raw"]))
            msg_id = f"m{next(svc._ids)}"
            thread_id = body.get("threadId") or f"t{msg_id}"
            rfc_id = f"<{msg_id}@mail.gmail.com>"
            svc.sent.append({"id": msg_id, "threadId": thread_id, "message": parsed})
            svc._store_message(
                thread_id,
                {
                    "id": msg_id,
                    "threadId": thread_id,
                    "labelIds": ["SENT"],
                    "internalDate": svc._tick(),
                    "payload": {
                        "headers": [
                            {"name": "From", "value": svc.address},
                            {"name": "To", "value": parsed["To"]},
                            {"name": "Subject", "value": parsed["Subject"]},
                            {"name": "Message-Id", "value": rfc_id},
                        ]
                    },
                },
            )
            return {"id": msg_id, "threadId": thread_id, "labelIds": ["SENT"]}

        return _Request(run)

    def get(self, userId, id, format=None, metadataHeaders=None):
        svc = self.svc
        svc.calls.append(("messages.get", {"id": id, "format": format}))

        def run():
            for msgs in svc.threads.values():
                for m in msgs:
                    if m["id"] == id:
                        return m
            raise KeyError(id)

        return _Request(run)


class _Threads:
    def __init__(self, svc: FakeGmailService):
        self.svc = svc

    def get(self, userId, id, format=None, metadataHeaders=None):
        svc = self.svc
        svc.calls.append(("threads.get", {"id": id, "format": format, "headers": metadataHeaders}))
        return _Request(lambda: {"id": id, "messages": list(svc.threads.get(id, []))})


def make_service(address: str = ME):
    """Return an object shaped like ``build("gmail", "v1")``; ``.fake`` is the mailbox."""
    svc = FakeGmailService(address)

    class Users:
        def messages(self_inner):
            return _Messages(svc)

        def threads(self_inner):
            return _Threads(svc)

        def getProfile(self_inner, userId):
            return svc.getProfile(userId)

    class Root:
        def users(self_inner):
            return Users()

    root = Root()
    root.fake = svc
    return root


class Clock:
    def __init__(self, start: datetime = T0):
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs) -> None:
        from datetime import timedelta

        self.now = self.now + timedelta(**kwargs)


CAMPAIGN_TOML = """
name = "test-campaign"
contacts = "contacts.csv"
template = "template.txt"

[limits]
daily_limit = {daily_limit}
min_delay_seconds = 1
max_delay_seconds = 2

[[followups]]
after_days = 3
template = "followup1.txt"

[[followups]]
after_days = 4
template = "followup2.txt"
"""


@pytest.fixture
def project(tmp_path: Path):
    """Write a small campaign folder and return a factory for it."""

    def make(daily_limit: int = 400, contacts: str | None = None) -> Path:
        (tmp_path / "campaign.toml").write_text(
            CAMPAIGN_TOML.format(daily_limit=daily_limit), encoding="utf-8"
        )
        (tmp_path / "contacts.csv").write_text(
            contacts
            or (
                "email,first_name,company\n"
                "ana@example.com,Ana,Acme\n"
                "bo@example.org,Bo,Globex\n"
                "cy@example.net,Cy,Initech\n"
            ),
            encoding="utf-8",
        )
        (tmp_path / "template.txt").write_text(
            "Subject: Hello {{company}}\n\nHi {{first_name}}, a note for {{company}}.\n",
            encoding="utf-8",
        )
        (tmp_path / "followup1.txt").write_text("Hi {{first_name}}, bumping this.\n", "utf-8")
        (tmp_path / "followup2.txt").write_text(
            "Subject: Last note, {{first_name}}\n\nClosing the loop.\n", "utf-8"
        )
        return tmp_path

    return make


@pytest.fixture
def harness(project):
    """An Engine wired to a fake Gmail service, a temp database and a fake clock."""

    class Harness:
        def __init__(self, daily_limit: int = 400, contacts: str | None = None):
            self.dir = project(daily_limit=daily_limit, contacts=contacts)
            self.campaign = load_campaign(self.dir / "campaign.toml")
            self.store = Store(self.dir / "test.db")
            self.service = make_service()
            self.gmail = self.service.fake
            self.client = GmailClient(self.service, sleep=lambda s: None)
            self.clock = Clock()
            self.sleeps: list[float] = []
            self.logs: list[str] = []
            self.engine = Engine(
                self.campaign,
                self.store,
                lambda: self.client,
                sleep=self.sleeps.append,
                clock=self.clock,
                log=self.logs.append,
            )

    created: list[Harness] = []

    def factory(**kwargs) -> Harness:
        h = Harness(**kwargs)
        created.append(h)
        return h

    yield factory
    for h in created:
        h.store.close()
