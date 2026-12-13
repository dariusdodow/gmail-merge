from datetime import timedelta
from pathlib import Path

import pytest

from gmail_merge.config import ConfigError, load_campaign, parse_campaign
from gmail_merge.store import SentRecord, Store

from .conftest import T0

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def test_example_campaign_file_is_valid(tmp_path):
    campaign = load_campaign(EXAMPLES / "campaign.example.toml")
    assert campaign.name == "my-first-campaign"
    assert campaign.contacts == EXAMPLES / "contacts.csv"
    assert campaign.daily_limit == 400
    assert (campaign.min_delay, campaign.max_delay) == (20, 60)
    assert [f.after_days for f in campaign.followups] == [3, 5]


def test_paths_are_relative_to_the_campaign_file(tmp_path):
    c = parse_campaign({"name": "x", "contacts": "c.csv", "template": "sub/t.txt"}, tmp_path)
    assert c.contacts == tmp_path / "c.csv"
    assert c.template == tmp_path / "sub" / "t.txt"
    assert c.followups == []


def test_cc_bcc_accept_string_or_list(tmp_path):
    c = parse_campaign(
        {
            "name": "x",
            "contacts": "c",
            "template": "t",
            "cc": "a@example.com, b@example.com",
            "bcc": ["c@example.com"],
        },
        tmp_path,
    )
    assert c.cc == ["a@example.com", "b@example.com"]
    assert c.bcc == ["c@example.com"]


@pytest.mark.parametrize(
    "data,message",
    [
        ({"contacts": "c", "template": "t"}, "'name' is required"),
        ({"name": "bad name!", "contacts": "c", "template": "t"}, "'name'"),
        ({"name": "x", "template": "t"}, "'contacts' is required"),
        ({"name": "x", "contacts": "c"}, "template"),
        (
            {
                "name": "x",
                "contacts": "c",
                "template": "t",
                "limits": {"min_delay_seconds": 10, "max_delay_seconds": 5},
            },
            "max_delay",
        ),
        (
            {"name": "x", "contacts": "c", "template": "t", "limits": {"daily_limit": 0}},
            "daily_limit",
        ),
        (
            {
                "name": "x",
                "contacts": "c",
                "template": "t",
                "followups": [{"after_days": 0, "template": "f"}],
            },
            "after_days",
        ),
        (
            {"name": "x", "contacts": "c", "template": "t", "followups": [{"after_days": 2}]},
            "follow-up #1",
        ),
    ],
)
def test_invalid_campaigns(tmp_path, data, message):
    with pytest.raises(ConfigError, match=message):
        parse_campaign(data, tmp_path)


def test_missing_and_invalid_files(tmp_path):
    with pytest.raises(ConfigError, match="gmail-merge init"):
        load_campaign(tmp_path / "nope.toml")
    bad = tmp_path / "bad.toml"
    bad.write_text("name = ", encoding="utf-8")
    with pytest.raises(ConfigError, match="invalid TOML"):
        load_campaign(bad)


def test_template_without_subject_is_rejected(tmp_path):
    (tmp_path / "t.txt").write_text("no subject line", encoding="utf-8")
    c = parse_campaign({"name": "x", "contacts": "c", "template": "t.txt"}, tmp_path)
    with pytest.raises(ConfigError, match="Subject"):
        c.load_template()


# -- store ------------------------------------------------------------------------


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "t.db")
    yield s
    s.close()


def test_upsert_does_not_reset_contacts_already_emailed(store):
    store.upsert_pending("c", "a@example.com", {"first_name": "A"}, T0)
    store.mark_sent("c", "a@example.com", SentRecord("m1", "t1", "<m1@x>"), "Hi", T0)
    store.upsert_pending("c", "a@example.com", {"first_name": "Changed"}, T0)
    row = store.get("c", "a@example.com")
    assert row.status == "sent" and row.data == {"first_name": "A"}


def test_pending_contact_data_is_refreshed(store):
    store.upsert_pending("c", "a@example.com", {"first_name": "A"}, T0)
    store.upsert_pending("c", "a@example.com", {"first_name": "B"}, T0)
    assert store.get("c", "a@example.com").data == {"first_name": "B"}


def test_email_lookup_is_case_insensitive(store):
    store.upsert_pending("c", "Ana@Example.com", {}, T0)
    assert store.get("c", "ana@example.com") is not None


def test_campaigns_are_separate(store):
    store.upsert_pending("one", "a@example.com", {}, T0)
    store.upsert_pending("two", "a@example.com", {}, T0)
    assert store.campaigns() == ["one", "two"]
    assert len(store.list("one")) == 1


def test_rolling_24h_send_count_spans_campaigns(store):
    for i, campaign in enumerate(["one", "two"]):
        store.upsert_pending(campaign, "a@example.com", {}, T0)
        store.mark_sent(
            campaign,
            "a@example.com",
            SentRecord(f"m{i}", "t", None),
            "s",
            T0 + timedelta(hours=i * 10),
        )
    assert store.sent_in_last_24h(T0 + timedelta(hours=11)) == 2
    assert store.sent_in_last_24h(T0 + timedelta(hours=25)) == 1


def test_followup_and_reply_bookkeeping(store):
    store.upsert_pending("c", "a@example.com", {}, T0)
    store.mark_sent("c", "a@example.com", SentRecord("m1", "t1", "<m1@x>"), "Hi", T0)
    later = T0 + timedelta(days=3)
    store.mark_followup_sent("c", "a@example.com", 1, SentRecord("m2", "t1", "<m2@x>"), later)
    row = store.get("c", "a@example.com")
    assert (row.stage, row.rfc_message_id, row.last_sent_at, row.first_sent_at) == (
        1,
        "<m2@x>",
        later,
        T0,
    )
    assert store.stage_counts("c") == {1: 1}
    store.mark_replied("c", "a@example.com", None, later)
    assert store.summary("c")["replied"] == 1
