from datetime import datetime, timezone

import pytest

from gmail_merge.replies import ThreadState, classify_thread, is_auto_reply, is_bounce

ME = "me@example.com"


def msg(sender, subject="Re: Hello", labels=("INBOX",), when=1_700_000_000_000, **headers):
    hdrs = [{"name": "From", "value": sender}, {"name": "Subject", "value": subject}]
    hdrs += [{"name": k.replace("_", "-"), "value": v} for k, v in headers.items()]
    return {"labelIds": list(labels), "internalDate": str(when), "payload": {"headers": hdrs}}


def thread(*messages):
    return {"id": "t1", "messages": list(messages)}


ORIGINAL = msg(f"Me <{ME}>", "Hello", labels=("SENT",), when=1_000)


def test_only_our_own_message_means_no_reply():
    assert classify_thread(thread(ORIGINAL), [ME]).state is ThreadState.NO_REPLY


def test_empty_thread():
    assert classify_thread({"messages": []}, [ME]).state is ThreadState.NO_REPLY


def test_reply_from_contact_is_detected():
    reply = msg("Ana <ana@example.com>", when=1_700_000_000_000)
    check = classify_thread(thread(ORIGINAL, reply), [ME])
    assert check.state is ThreadState.REPLIED
    assert check.at == datetime.fromtimestamp(1_700_000_000, tz=timezone.utc)


def test_reply_from_a_colleague_of_the_contact_counts():
    reply = msg("Someone Else <boss@example.com>")
    assert classify_thread(thread(ORIGINAL, reply), [ME]).state is ThreadState.REPLIED


def test_our_own_follow_up_is_not_a_reply_even_without_sent_label():
    ours = msg("ME@EXAMPLE.COM", labels=("INBOX",))
    assert classify_thread(thread(ORIGINAL, ours), [ME]).state is ThreadState.NO_REPLY


def test_drafts_are_ignored():
    draft = msg("ana@example.com", labels=("DRAFT",))
    assert classify_thread(thread(ORIGINAL, draft), [ME]).state is ThreadState.NO_REPLY


@pytest.mark.parametrize(
    "bounce",
    [
        msg(
            "Mail Delivery Subsystem <mailer-daemon@googlemail.com>",
            "Delivery Status Notification (Failure)",
        ),
        msg("postmaster@example.org", "Undeliverable: Hello"),
        msg("bounces@example.org", "Hello", X_Failed_Recipients="ana@example.com"),
        msg("noreply@example.org", "Mail delivery failed: returning message to sender"),
    ],
)
def test_bounces_are_detected(bounce):
    assert classify_thread(thread(ORIGINAL, bounce), [ME]).state is ThreadState.BOUNCED


@pytest.mark.parametrize(
    "auto",
    [
        msg("ana@example.com", "Automatic reply: Hello"),
        msg("ana@example.com", "Out of Office: Hello"),
        msg("ana@example.com", "Re: Hello", Auto_Submitted="auto-replied"),
        msg("ana@example.com", "Re: Hello", X_Autoreply="yes"),
        msg("ana@example.com", "Re: Hello", Precedence="auto_reply"),
    ],
)
def test_auto_replies_are_ignored_by_default(auto):
    check = classify_thread(thread(ORIGINAL, auto), [ME])
    assert check.state is ThreadState.NO_REPLY
    assert check.auto_replies == 1


def test_auto_replies_can_count_as_replies():
    auto = msg("ana@example.com", "Automatic reply: Hello")
    check = classify_thread(thread(ORIGINAL, auto), [ME], count_auto_replies=True)
    assert check.state is ThreadState.REPLIED


def test_real_reply_after_auto_reply():
    auto = msg("ana@example.com", "Out of office", when=2_000)
    real = msg("ana@example.com", "Re: Hello", when=3_000)
    check = classify_thread(thread(ORIGINAL, auto, real), [ME])
    assert check.state is ThreadState.REPLIED
    assert check.auto_replies == 1


def test_auto_submitted_no_is_a_real_reply():
    reply = msg("ana@example.com", Auto_Submitted="no")
    assert classify_thread(thread(ORIGINAL, reply), [ME]).state is ThreadState.REPLIED


def test_messages_are_checked_in_time_order():
    reply = msg("ana@example.com", when=5_000)
    bounce = msg("mailer-daemon@googlemail.com", "Delivery Status Notification", when=2_000)
    assert classify_thread(thread(reply, ORIGINAL, bounce), [ME]).state is ThreadState.BOUNCED


def test_header_helpers():
    assert is_bounce({"from": "MAILER-DAEMON@example.com"})
    assert not is_bounce({"from": "ana@example.com", "subject": "Re: hello"})
    assert is_auto_reply({"auto-submitted": "auto-generated"})
    assert not is_auto_reply({"subject": "Re: hello"})
