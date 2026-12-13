"""Gmail API access: OAuth, building MIME messages, sending and reading threads."""

from __future__ import annotations

import base64
import json
import os
import random
import time
from collections.abc import Callable
from email.message import EmailMessage
from email.utils import formataddr, formatdate
from pathlib import Path
from typing import Any, Protocol

from gmail_merge.replies import headers_of
from gmail_merge.store import SentRecord
from gmail_merge.templating import RenderedEmail

SCOPES = [
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/gmail.readonly",
]
DEFAULT_CREDENTIALS = "credentials.json"
DEFAULT_TOKEN = "token.json"
THREAD_HEADERS = [
    "From",
    "Subject",
    "Date",
    "Message-ID",
    "Auto-Submitted",
    "X-Autoreply",
    "X-Autorespond",
    "Precedence",
    "X-Failed-Recipients",
]
RETRY_STATUSES = {429, 500, 502, 503, 504}
RATE_REASONS = {"rateLimitExceeded", "userRateLimitExceeded", "backendError"}
QUOTA_REASONS = {"dailyLimitExceeded", "quotaExceeded"}


class AuthError(RuntimeError):
    """OAuth setup problem (missing credentials.json, revoked token...)."""


class SendingLimitError(RuntimeError):
    """Gmail refuses to send more today. Stop and retry later."""


class Mailer(Protocol):
    """What the engine needs from Gmail. :class:`GmailClient` implements it."""

    def address(self) -> str: ...

    def send(self, message: EmailMessage, thread_id: str | None = None) -> SentRecord: ...

    def get_thread(self, thread_id: str) -> dict: ...


# -- OAuth -----------------------------------------------------------------


def get_credentials(
    credentials_path: str | Path = DEFAULT_CREDENTIALS,
    token_path: str | Path = DEFAULT_TOKEN,
    *,
    open_browser: bool = True,
):
    """Load the saved token, refresh it, or run the OAuth browser flow."""
    from google.auth.exceptions import RefreshError
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow

    credentials_path = Path(credentials_path)
    token_path = Path(token_path)
    creds = None
    if token_path.exists():
        try:
            creds = Credentials.from_authorized_user_file(str(token_path), SCOPES)
        except (ValueError, json.JSONDecodeError):
            creds = None
    if creds and creds.valid:
        return creds
    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
        except RefreshError:
            creds = None
    if not creds or not creds.valid:
        if not credentials_path.exists():
            raise AuthError(
                f"OAuth client file not found: {credentials_path}\n"
                "Create an OAuth client ID (type: Desktop app) in Google Cloud Console, "
                "download the JSON and save it as credentials.json. "
                "See the README section 'Google Cloud setup'."
            )
        flow = InstalledAppFlow.from_client_secrets_file(str(credentials_path), SCOPES)
        creds = flow.run_local_server(port=0, open_browser=open_browser)
    save_token(token_path, creds.to_json())
    return creds


def save_token(path: Path, token_json: str) -> None:
    """Write the token readable only by the current user where the OS supports it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(token_json)


def build_service(creds):
    from googleapiclient.discovery import build

    return build("gmail", "v1", credentials=creds, cache_discovery=False)


# -- messages --------------------------------------------------------------


def build_message(
    *,
    to: str,
    rendered: RenderedEmail,
    sender: str | None = None,
    sender_name: str | None = None,
    reply_to: str | None = None,
    cc: list[str] | None = None,
    bcc: list[str] | None = None,
    in_reply_to: str | None = None,
    references: str | None = None,
) -> EmailMessage:
    """Build a text (+ optional HTML) message ready for the Gmail API."""
    msg = EmailMessage()
    if sender:
        msg["From"] = formataddr((sender_name, sender)) if sender_name else sender
    msg["To"] = to
    if cc:
        msg["Cc"] = ", ".join(cc)
    if bcc:
        msg["Bcc"] = ", ".join(bcc)
    if reply_to:
        msg["Reply-To"] = reply_to
    msg["Subject"] = rendered.subject or ""
    msg["Date"] = formatdate(localtime=True)
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        msg["References"] = references or in_reply_to
    msg.set_content(rendered.text or "")
    if rendered.html:
        msg.add_alternative(rendered.html, subtype="html")
    return msg


def encode_message(message: EmailMessage) -> str:
    return base64.urlsafe_b64encode(message.as_bytes()).decode("ascii")


def reply_subject(subject: str | None) -> str:
    subject = (subject or "").strip()
    return subject if subject.lower().startswith("re:") else f"Re: {subject}".strip()


# -- retries ---------------------------------------------------------------


def _error_details(exc: Exception) -> tuple[int | None, str, str]:
    status = getattr(getattr(exc, "resp", None), "status", None)
    try:
        status = int(status) if status is not None else None
    except (TypeError, ValueError):
        status = None
    reason, message = "", str(exc)
    content = getattr(exc, "content", b"") or b""
    try:
        error = json.loads(content.decode("utf-8") if isinstance(content, bytes) else content)
        error = error.get("error", {})
        message = error.get("message", message)
        errors = error.get("errors") or []
        if errors:
            reason = errors[0].get("reason", "")
    except (ValueError, AttributeError):
        pass
    return status, reason, message


def is_sending_limit(status: int | None, reason: str, message: str) -> bool:
    text = message.lower()
    return reason in QUOTA_REASONS or (
        status in (403, 429) and ("sending limit" in text or "daily" in text)
    )


def execute_with_retry(
    request_fn: Callable[[], Any],
    *,
    max_retries: int = 5,
    sleep: Callable[[float], None] = time.sleep,
    rng: random.Random | None = None,
) -> Any:
    """Run ``request_fn()``; back off and retry on rate limits and server errors."""
    from googleapiclient.errors import HttpError

    rng = rng or random.Random()
    for attempt in range(max_retries + 1):
        try:
            return request_fn()
        except HttpError as exc:
            status, reason, message = _error_details(exc)
            if is_sending_limit(status, reason, message):
                raise SendingLimitError(message) from exc
            retryable = status in RETRY_STATUSES or (status == 403 and reason in RATE_REASONS)
            if not retryable or attempt == max_retries:
                raise
            sleep(min(64.0, 2.0**attempt) + rng.uniform(0, 1))
    raise AssertionError("unreachable")  # pragma: no cover


# -- client ----------------------------------------------------------------


class GmailClient:
    """Thin wrapper over the ``gmail.v1`` service object."""

    def __init__(self, service, *, sleep: Callable[[float], None] = time.sleep):
        self.service = service
        self._sleep = sleep
        self._address: str | None = None

    @classmethod
    def from_files(
        cls,
        credentials_path: str | Path = DEFAULT_CREDENTIALS,
        token_path: str | Path = DEFAULT_TOKEN,
        *,
        open_browser: bool = True,
    ) -> GmailClient:
        creds = get_credentials(credentials_path, token_path, open_browser=open_browser)
        return cls(build_service(creds))

    def _run(self, request):
        return execute_with_retry(request.execute, sleep=self._sleep)

    def address(self) -> str:
        if self._address is None:
            profile = self._run(self.service.users().getProfile(userId="me"))
            self._address = profile["emailAddress"].lower()
        return self._address

    def send(self, message: EmailMessage, thread_id: str | None = None) -> SentRecord:
        body: dict[str, Any] = {"raw": encode_message(message)}
        if thread_id:
            body["threadId"] = thread_id
        result = self._run(self.service.users().messages().send(userId="me", body=body))
        gmail_id = result["id"]
        rfc_id = None
        try:
            meta = self._run(
                self.service.users()
                .messages()
                .get(userId="me", id=gmail_id, format="metadata", metadataHeaders=["Message-ID"])
            )
            rfc_id = headers_of(meta).get("message-id")
        except Exception:
            rfc_id = None
        return SentRecord(
            gmail_id=gmail_id, thread_id=result.get("threadId", ""), rfc_message_id=rfc_id
        )

    def get_thread(self, thread_id: str) -> dict:
        return self._run(
            self.service.users()
            .threads()
            .get(userId="me", id=thread_id, format="metadata", metadataHeaders=THREAD_HEADERS)
        )
