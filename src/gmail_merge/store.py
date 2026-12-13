"""Local SQLite tracking of what was sent to whom."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

DEFAULT_DB = "gmail-merge.db"

PENDING = "pending"
SENT = "sent"
REPLIED = "replied"
BOUNCED = "bounced"
FAILED = "failed"
STATUSES = (PENDING, SENT, REPLIED, BOUNCED, FAILED)
# Contacts in these states never get the initial email again.
DONE_STATUSES = (SENT, REPLIED, BOUNCED)

SCHEMA = """
CREATE TABLE IF NOT EXISTS contacts (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign        TEXT NOT NULL,
    email           TEXT NOT NULL COLLATE NOCASE,
    data            TEXT NOT NULL DEFAULT '{}',
    status          TEXT NOT NULL DEFAULT 'pending',
    stage           INTEGER NOT NULL DEFAULT 0,
    thread_id       TEXT,
    gmail_id        TEXT,
    rfc_message_id  TEXT,
    subject         TEXT,
    first_sent_at   TEXT,
    last_sent_at    TEXT,
    replied_at      TEXT,
    bounced_at      TEXT,
    last_error      TEXT,
    updated_at      TEXT NOT NULL,
    UNIQUE (campaign, email)
);
CREATE TABLE IF NOT EXISTS send_log (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign  TEXT NOT NULL,
    email     TEXT NOT NULL,
    stage     INTEGER NOT NULL,
    gmail_id  TEXT,
    sent_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_send_log_sent_at ON send_log (sent_at);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""
SCHEMA_VERSION = "1"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def to_ts(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat(timespec="seconds")


def from_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


@dataclass(frozen=True)
class ContactRow:
    campaign: str
    email: str
    data: dict[str, str]
    status: str
    stage: int
    thread_id: str | None
    gmail_id: str | None
    rfc_message_id: str | None
    subject: str | None
    first_sent_at: datetime | None
    last_sent_at: datetime | None
    replied_at: datetime | None
    bounced_at: datetime | None
    last_error: str | None

    @classmethod
    def from_sql(cls, row: sqlite3.Row) -> ContactRow:
        return cls(
            campaign=row["campaign"],
            email=row["email"],
            data=json.loads(row["data"] or "{}"),
            status=row["status"],
            stage=row["stage"],
            thread_id=row["thread_id"],
            gmail_id=row["gmail_id"],
            rfc_message_id=row["rfc_message_id"],
            subject=row["subject"],
            first_sent_at=from_ts(row["first_sent_at"]),
            last_sent_at=from_ts(row["last_sent_at"]),
            replied_at=from_ts(row["replied_at"]),
            bounced_at=from_ts(row["bounced_at"]),
            last_error=row["last_error"],
        )


@dataclass(frozen=True)
class SentRecord:
    gmail_id: str
    thread_id: str
    rfc_message_id: str | None


class Store:
    def __init__(self, path: str | Path = DEFAULT_DB):
        self.path = Path(path)
        self.conn = sqlite3.connect(str(self.path))
        self.conn.row_factory = sqlite3.Row
        with self.conn:
            self.conn.executescript(SCHEMA)
            self.conn.execute(
                "INSERT OR IGNORE INTO meta (key, value) VALUES ('schema_version', ?)",
                (SCHEMA_VERSION,),
            )

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> Store:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # -- reads -------------------------------------------------------------

    def get(self, campaign: str, email: str) -> ContactRow | None:
        row = self.conn.execute(
            "SELECT * FROM contacts WHERE campaign = ? AND email = ?", (campaign, email)
        ).fetchone()
        return ContactRow.from_sql(row) if row else None

    def list(self, campaign: str, statuses: tuple[str, ...] | None = None) -> list[ContactRow]:
        sql = "SELECT * FROM contacts WHERE campaign = ?"
        params: list = [campaign]
        if statuses:
            sql += f" AND status IN ({','.join('?' * len(statuses))})"
            params.extend(statuses)
        sql += " ORDER BY id"
        return [ContactRow.from_sql(r) for r in self.conn.execute(sql, params)]

    def campaigns(self) -> list[str]:
        rows = self.conn.execute("SELECT DISTINCT campaign FROM contacts ORDER BY campaign")
        return [r[0] for r in rows]

    def summary(self, campaign: str) -> dict[str, int]:
        counts = {status: 0 for status in STATUSES}
        for row in self.conn.execute(
            "SELECT status, COUNT(*) FROM contacts WHERE campaign = ? GROUP BY status",
            (campaign,),
        ):
            counts[row[0]] = row[1]
        return counts

    def stage_counts(self, campaign: str, status: str = SENT) -> dict[int, int]:
        rows = self.conn.execute(
            "SELECT stage, COUNT(*) FROM contacts WHERE campaign = ? AND status = ? "
            "GROUP BY stage ORDER BY stage",
            (campaign, status),
        )
        return {r[0]: r[1] for r in rows}

    def sent_since(self, since: datetime) -> int:
        """Messages sent (any campaign) since ``since``; used for the daily limit."""
        row = self.conn.execute(
            "SELECT COUNT(*) FROM send_log WHERE sent_at >= ?", (to_ts(since),)
        ).fetchone()
        return int(row[0])

    def sent_in_last_24h(self, now: datetime) -> int:
        return self.sent_since(now - timedelta(hours=24))

    # -- writes ------------------------------------------------------------

    def upsert_pending(self, campaign: str, email: str, data: dict[str, str], now: datetime):
        """Add a contact, or refresh its data while it has not been emailed yet."""
        with self.conn:
            self.conn.execute(
                """
                INSERT INTO contacts (campaign, email, data, status, updated_at)
                VALUES (?, ?, ?, 'pending', ?)
                ON CONFLICT (campaign, email) DO UPDATE
                    SET data = excluded.data, updated_at = excluded.updated_at
                    WHERE contacts.status IN ('pending', 'failed')
                """,
                (campaign, email, json.dumps(data, ensure_ascii=False), to_ts(now)),
            )

    def mark_sent(
        self, campaign: str, email: str, sent: SentRecord, subject: str | None, now: datetime
    ) -> None:
        ts = to_ts(now)
        with self.conn:
            self.conn.execute(
                """
                UPDATE contacts SET status = 'sent', stage = 0, thread_id = ?, gmail_id = ?,
                    rfc_message_id = ?, subject = ?, first_sent_at = ?, last_sent_at = ?,
                    last_error = NULL, updated_at = ?
                WHERE campaign = ? AND email = ?
                """,
                (
                    sent.thread_id,
                    sent.gmail_id,
                    sent.rfc_message_id,
                    subject,
                    ts,
                    ts,
                    ts,
                    campaign,
                    email,
                ),
            )
            self._log(campaign, email, 0, sent.gmail_id, ts)

    def mark_followup_sent(
        self, campaign: str, email: str, stage: int, sent: SentRecord, now: datetime
    ) -> None:
        ts = to_ts(now)
        with self.conn:
            self.conn.execute(
                """
                UPDATE contacts SET stage = ?, gmail_id = ?,
                    rfc_message_id = COALESCE(?, rfc_message_id),
                    thread_id = COALESCE(thread_id, ?),
                    last_sent_at = ?, last_error = NULL, updated_at = ?
                WHERE campaign = ? AND email = ?
                """,
                (
                    stage,
                    sent.gmail_id,
                    sent.rfc_message_id,
                    sent.thread_id,
                    ts,
                    ts,
                    campaign,
                    email,
                ),
            )
            self._log(campaign, email, stage, sent.gmail_id, ts)

    def mark_failed(
        self, campaign: str, email: str, error: str, now: datetime, *, initial: bool
    ) -> None:
        """Record an error. A failed initial send is retried by the next ``send`` run."""
        with self.conn:
            if initial:
                self.conn.execute(
                    "UPDATE contacts SET status = 'failed', last_error = ?, updated_at = ? "
                    "WHERE campaign = ? AND email = ?",
                    (error, to_ts(now), campaign, email),
                )
            else:
                self.conn.execute(
                    "UPDATE contacts SET last_error = ?, updated_at = ? "
                    "WHERE campaign = ? AND email = ?",
                    (error, to_ts(now), campaign, email),
                )

    def mark_replied(self, campaign: str, email: str, at: datetime | None, now: datetime) -> None:
        with self.conn:
            self.conn.execute(
                "UPDATE contacts SET status = 'replied', replied_at = ?, updated_at = ? "
                "WHERE campaign = ? AND email = ?",
                (to_ts(at or now), to_ts(now), campaign, email),
            )

    def mark_bounced(self, campaign: str, email: str, at: datetime | None, now: datetime) -> None:
        with self.conn:
            self.conn.execute(
                "UPDATE contacts SET status = 'bounced', bounced_at = ?, updated_at = ? "
                "WHERE campaign = ? AND email = ?",
                (to_ts(at or now), to_ts(now), campaign, email),
            )

    def _log(self, campaign: str, email: str, stage: int, gmail_id: str | None, ts: str) -> None:
        self.conn.execute(
            "INSERT INTO send_log (campaign, email, stage, gmail_id, sent_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (campaign, email, stage, gmail_id, ts),
        )
