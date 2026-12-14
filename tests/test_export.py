import codecs
import csv
import json

import pytest

from gmail_merge import cli
from gmail_merge.store import SentRecord, Store

from .conftest import T0


@pytest.mark.parametrize("all_campaigns", [False, True])
def test_status_export_roundtrip(tmp_path, capsys, monkeypatch, all_campaigns):
    cli.main(["init", str(tmp_path)])
    config = tmp_path / "campaign.toml"
    campaign = cli.load_campaign(config).name
    data = {"name": 'José, "Example"', "note": "line one\nline two"}
    with Store(tmp_path / "gmail-merge.db") as store:
        store.upsert_pending(campaign, "a@example.com", data, T0)
        store.mark_sent(campaign, "a@example.com", SentRecord("m", "t", None), "s", T0)
        store.upsert_pending("other", "b@example.org", {}, T0)
    monkeypatch.setattr(
        cli.GmailClient, "from_files", lambda *a, **k: pytest.fail("must stay offline")
    )
    export = tmp_path / "results.csv"
    args = ["status", "-c", str(config), "--export", str(export)]
    if all_campaigns:
        args.append("--all")
    assert cli.main(args) == 0
    assert str(export) in capsys.readouterr().out
    assert export.read_bytes().startswith(codecs.BOM_UTF8)
    with export.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        rows = list(reader)
        assert reader.fieldnames == [
            "email",
            "status",
            "stage",
            "first_sent_at",
            "last_sent_at",
            "replied_at",
            "bounced_at",
            "last_error",
            "data",
        ]
    assert len(rows) == (2 if all_campaigns else 1)
    sent = next(r for r in rows if r["email"] == "a@example.com")
    assert json.loads(sent["data"]) == data
    assert sent["status"] == "sent" and sent["stage"] == "0"
    assert sent["first_sent_at"] == sent["last_sent_at"] == T0.isoformat(timespec="seconds")
    assert sent["replied_at"] == sent["bounced_at"] == sent["last_error"] == ""


def test_export_empty_database_without_config(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Store("gmail-merge.db").close()
    assert cli.main(["status", "--export", "empty.csv"]) == 0
    with open("empty.csv", encoding="utf-8-sig", newline="") as stream:
        assert len(list(csv.reader(stream))) == 1


def test_export_write_error_is_reported(tmp_path, capsys):
    cli.main(["init", str(tmp_path)])
    assert (
        cli.main(["status", "-c", str(tmp_path / "campaign.toml"), "--export", str(tmp_path)]) == 1
    )
    assert "error:" in capsys.readouterr().err
