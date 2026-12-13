from pathlib import Path

import pytest

from gmail_merge import __version__, cli
from gmail_merge.store import SentRecord, Store

from .conftest import T0, make_service

ROOT = Path(__file__).resolve().parents[1]


def test_examples_match_the_files_created_by_init():
    """examples/ (shown on GitHub) and the packaged scaffold must stay identical."""
    scaffold = ROOT / "src" / "gmail_merge" / "scaffold"
    for name in cli.SCAFFOLD_FILES:
        assert (ROOT / "examples" / name).read_bytes() == (scaffold / name).read_bytes(), name


def test_version(capsys):
    with pytest.raises(SystemExit):
        cli.main(["--version"])
    assert __version__ in capsys.readouterr().out


def test_no_command_prints_help(capsys):
    assert cli.main([]) == 0
    assert "followup" in capsys.readouterr().out


def test_init_creates_files_and_does_not_overwrite(tmp_path, capsys):
    assert cli.main(["init", str(tmp_path)]) == 0
    for name in [
        "campaign.toml",
        "contacts.csv",
        "template.txt",
        "followup1.txt",
        "gmail-merge.db",
    ]:
        assert (tmp_path / name).exists(), name
    (tmp_path / "contacts.csv").write_text("email\nmine@example.com\n", encoding="utf-8")
    cli.main(["init", str(tmp_path)])
    assert "mine@example.com" in (tmp_path / "contacts.csv").read_text(encoding="utf-8")
    assert "exists" in capsys.readouterr().out


def test_send_dry_run_after_init(tmp_path, capsys):
    cli.main(["init", str(tmp_path)])
    code = cli.main(["send", "--dry-run", "-c", str(tmp_path / "campaign.toml")])
    out = capsys.readouterr().out
    assert code == 0
    assert "Subject: Quick question about Acme Robotics" in out
    assert "Dry run: 3 email(s) previewed" in out


def test_send_with_mocked_gmail(tmp_path, capsys, monkeypatch):
    cli.main(["init", str(tmp_path)])
    service = make_service()
    monkeypatch.setattr(
        cli.GmailClient,
        "from_files",
        classmethod(lambda cls, *a, **k: cls(service, sleep=lambda s: None)),
    )
    monkeypatch.setattr("gmail_merge.engine.time.sleep", lambda s: None)
    config = str(tmp_path / "campaign.toml")
    toml = (tmp_path / "campaign.toml").read_text(encoding="utf-8")
    (tmp_path / "campaign.toml").write_text(
        toml.replace("min_delay_seconds = 20", "min_delay_seconds = 0").replace(
            "max_delay_seconds = 60", "max_delay_seconds = 0"
        ),
        encoding="utf-8",
    )
    assert cli.main(["send", "--yes", "-c", config]) == 0
    assert len(service.fake.sent) == 3
    capsys.readouterr()

    assert cli.main(["status", "--list", "-c", config]) == 0
    out = capsys.readouterr().out
    assert "sent          3" in out and "alex.rivera@example.com" in out


def test_send_refuses_without_confirmation_when_not_interactive(tmp_path, capsys, monkeypatch):
    cli.main(["init", str(tmp_path)])
    service = make_service()
    monkeypatch.setattr(
        cli.GmailClient, "from_files", classmethod(lambda cls, *a, **k: cls(service))
    )
    monkeypatch.setattr("sys.stdin.isatty", lambda: False, raising=False)
    cli.main(["send", "-c", str(tmp_path / "campaign.toml")])
    assert service.fake.sent == []


def test_missing_campaign_file_is_a_clean_error(tmp_path, capsys):
    assert cli.main(["send", "-c", str(tmp_path / "nope.toml")]) == 1
    assert "gmail-merge init" in capsys.readouterr().err


def test_missing_credentials_is_a_clean_error(tmp_path, capsys):
    cli.main(["init", str(tmp_path)])
    code = cli.main(["send", "--yes", "-c", str(tmp_path / "campaign.toml")])
    assert code == 1
    assert "credentials.json" in capsys.readouterr().err


def test_status_without_config_reads_the_database(tmp_path, capsys, monkeypatch):
    with Store(tmp_path / "gmail-merge.db") as store:
        store.upsert_pending("old-campaign", "a@example.com", {}, T0)
        store.mark_sent("old-campaign", "a@example.com", SentRecord("m", "t", None), "s", T0)
    monkeypatch.chdir(tmp_path)
    assert cli.main(["status"]) == 0
    assert "old-campaign" in capsys.readouterr().out


def test_invalid_limit(capsys):
    with pytest.raises(SystemExit):
        cli.main(["send", "--limit", "0"])
