import base64
import email
import email.policy
import json
import random
from unittest.mock import MagicMock

import httplib2
import pytest
from googleapiclient.errors import HttpError

from gmail_merge.gmail import (
    THREAD_HEADERS,
    GmailClient,
    SendingLimitError,
    build_message,
    encode_message,
    execute_with_retry,
    reply_subject,
    save_token,
)
from gmail_merge.templating import RenderedEmail


def http_error(status: int, reason: str = "", message: str = "error") -> HttpError:
    resp = httplib2.Response({"status": str(status)})
    content = json.dumps(
        {"error": {"code": status, "message": message, "errors": [{"reason": reason}]}}
    ).encode()
    return HttpError(resp, content)


def test_build_message_text_only():
    msg = build_message(to="ana@example.com", rendered=RenderedEmail("Hi", "Hello Ana"))
    assert msg["To"] == "ana@example.com"
    assert msg["Subject"] == "Hi"
    assert msg["From"] is None  # Gmail fills in the authenticated account
    assert not msg.is_multipart()
    assert msg.get_content().strip() == "Hello Ana"


def test_build_message_with_html_and_headers():
    msg = build_message(
        to="ana@example.com",
        rendered=RenderedEmail("Hi", "text", "<p>html</p>"),
        sender="me@example.com",
        sender_name="Me Myself",
        reply_to="replies@example.com",
        cc=["c@example.com"],
        bcc=["b@example.com", "d@example.com"],
        in_reply_to="<abc@mail.gmail.com>",
    )
    assert msg["From"] == "Me Myself <me@example.com>"
    assert msg["Reply-To"] == "replies@example.com"
    assert msg["Cc"] == "c@example.com"
    assert msg["Bcc"] == "b@example.com, d@example.com"
    assert msg["In-Reply-To"] == "<abc@mail.gmail.com>"
    assert msg["References"] == "<abc@mail.gmail.com>"
    assert msg.get_content_type() == "multipart/alternative"
    types = [part.get_content_type() for part in msg.iter_parts()]
    assert types == ["text/plain", "text/html"]


def test_unicode_subject_and_body_survive_encoding():
    msg = build_message(to="a@example.com", rendered=RenderedEmail("Olá Zoë", "Grüße 👋"))
    parsed = email.message_from_bytes(
        base64.urlsafe_b64decode(encode_message(msg)), policy=email.policy.default
    )
    assert parsed["Subject"] == "Olá Zoë"
    assert parsed.get_content().strip() == "Grüße 👋"


@pytest.mark.parametrize(
    "subject,expected",
    [("Hello", "Re: Hello"), ("Re: Hello", "Re: Hello"), ("RE: x", "RE: x"), (None, "Re:")],
)
def test_reply_subject(subject, expected):
    assert reply_subject(subject) == expected


def make_mock_service():
    service = MagicMock()
    messages = service.users.return_value.messages.return_value
    messages.send.return_value.execute.return_value = {"id": "m1", "threadId": "t1"}
    messages.get.return_value.execute.return_value = {
        "payload": {"headers": [{"name": "Message-ID", "value": "<m1@mail.gmail.com>"}]}
    }
    service.users.return_value.getProfile.return_value.execute.return_value = {
        "emailAddress": "Me@Example.com"
    }
    return service, messages


def test_client_send_new_thread():
    service, messages = make_mock_service()
    client = GmailClient(service)
    msg = build_message(to="ana@example.com", rendered=RenderedEmail("Hi", "Body"))
    sent = client.send(msg)

    body = messages.send.call_args.kwargs["body"]
    assert messages.send.call_args.kwargs["userId"] == "me"
    assert "threadId" not in body
    decoded = email.message_from_bytes(base64.urlsafe_b64decode(body["raw"]))
    assert decoded["To"] == "ana@example.com"
    assert (sent.gmail_id, sent.thread_id, sent.rfc_message_id) == (
        "m1",
        "t1",
        "<m1@mail.gmail.com>",
    )


def test_client_send_in_existing_thread():
    service, messages = make_mock_service()
    GmailClient(service).send(
        build_message(to="a@example.com", rendered=RenderedEmail("s", "b")), "t9"
    )
    assert messages.send.call_args.kwargs["body"]["threadId"] == "t9"


def test_client_send_survives_message_id_lookup_failure():
    service, messages = make_mock_service()
    messages.get.return_value.execute.side_effect = http_error(404)
    sent = GmailClient(service, sleep=lambda s: None).send(
        build_message(to="a@example.com", rendered=RenderedEmail("s", "b"))
    )
    assert sent.rfc_message_id is None
    assert sent.thread_id == "t1"


def test_client_address_is_cached_and_lowercased():
    service, _ = make_mock_service()
    client = GmailClient(service)
    assert client.address() == "me@example.com"
    assert client.address() == "me@example.com"
    assert service.users.return_value.getProfile.return_value.execute.call_count == 1


def test_client_get_thread_requests_metadata_only():
    service, _ = make_mock_service()
    threads = service.users.return_value.threads.return_value
    threads.get.return_value.execute.return_value = {"id": "t1", "messages": []}
    assert GmailClient(service).get_thread("t1") == {"id": "t1", "messages": []}
    kwargs = threads.get.call_args.kwargs
    assert kwargs == {
        "userId": "me",
        "id": "t1",
        "format": "metadata",
        "metadataHeaders": THREAD_HEADERS,
    }


def test_retry_on_rate_limit_then_success():
    sleeps = []
    fn = MagicMock(side_effect=[http_error(429, "rateLimitExceeded"), http_error(503), "ok"])
    assert execute_with_retry(fn, sleep=sleeps.append, rng=random.Random(1)) == "ok"
    assert fn.call_count == 3
    assert len(sleeps) == 2
    assert 1 <= sleeps[0] < 2 and 2 <= sleeps[1] < 3  # exponential backoff + jitter


def test_retry_on_403_user_rate_limit():
    fn = MagicMock(side_effect=[http_error(403, "userRateLimitExceeded"), "ok"])
    assert execute_with_retry(fn, sleep=lambda s: None) == "ok"


def test_retry_gives_up_after_max_retries():
    fn = MagicMock(side_effect=http_error(500))
    with pytest.raises(HttpError):
        execute_with_retry(fn, max_retries=2, sleep=lambda s: None)
    assert fn.call_count == 3


def test_client_errors_are_not_retried():
    fn = MagicMock(side_effect=http_error(400, "invalidArgument", "Invalid To header"))
    with pytest.raises(HttpError):
        execute_with_retry(fn, sleep=lambda s: None)
    assert fn.call_count == 1


@pytest.mark.parametrize(
    "error",
    [
        http_error(429, "rateLimitExceeded", "Mail sending limit exceeded"),
        http_error(403, "dailyLimitExceeded", "Daily Limit Exceeded"),
    ],
)
def test_sending_limit_stops_immediately(error):
    fn = MagicMock(side_effect=error)
    with pytest.raises(SendingLimitError):
        execute_with_retry(fn, sleep=lambda s: None)
    assert fn.call_count == 1


def test_save_token_writes_file(tmp_path):
    path = tmp_path / "sub" / "token.json"
    save_token(path, '{"token": "x"}')
    assert json.loads(path.read_text()) == {"token": "x"}
