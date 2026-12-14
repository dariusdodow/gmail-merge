"""Command line interface: ``gmail-merge init | send | followup | status``."""

from __future__ import annotations

import argparse
import csv
import json
import shutil
import sys
from importlib import resources
from pathlib import Path

from gmail_merge import __version__
from gmail_merge.config import DEFAULT_CONFIG, Campaign, ConfigError, load_campaign
from gmail_merge.contacts import CsvError, load_contacts
from gmail_merge.engine import Engine, TemplateFieldsError
from gmail_merge.gmail import DEFAULT_CREDENTIALS, DEFAULT_TOKEN, AuthError, GmailClient
from gmail_merge.store import DEFAULT_DB, STATUSES, Store

SCAFFOLD_FILES = [
    "campaign.example.toml",
    "contacts.example.csv",
    "template.example.txt",
    "template.example.html",
    "followup1.example.txt",
    "followup2.example.txt",
]

EXIT_OK, EXIT_ERROR, EXIT_INTERRUPTED = 0, 1, 130


def _resolve(base: Path, value: str | None, default: str) -> Path:
    path = Path(value or default).expanduser()
    return path if path.is_absolute() or value else base / path


class Context:
    """Paths shared by every command, resolved relative to the campaign file."""

    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.config_path = Path(args.config).expanduser()
        self.base = self.config_path.resolve().parent
        self.db_path = _resolve(self.base, args.db, DEFAULT_DB)
        self.credentials = _resolve(self.base, args.credentials, DEFAULT_CREDENTIALS)
        self.token = _resolve(self.base, args.token, DEFAULT_TOKEN)

    def mailer_factory(self):
        open_browser = not getattr(self.args, "no_browser", False)
        return lambda: GmailClient.from_files(
            self.credentials, self.token, open_browser=open_browser
        )

    def engine(self, campaign: Campaign, store: Store) -> Engine:
        return Engine(campaign, store, self.mailer_factory())


def _confirm(assume_yes: bool, what: str):
    def ask(count: int, sender: str) -> bool:
        if assume_yes:
            return True
        if not sys.stdin.isatty():
            print("Refusing to send without confirmation in a non-interactive shell; use --yes.")
            return False
        answer = input(f"Send {count} {what} from {sender}? [y/N] ").strip().lower()
        return answer in ("y", "yes")

    return ask


# -- commands --------------------------------------------------------------


def cmd_init(args: argparse.Namespace) -> int:
    target = Path(args.directory).expanduser()
    target.mkdir(parents=True, exist_ok=True)
    scaffold = resources.files("gmail_merge") / "scaffold"
    for name in SCAFFOLD_FILES:
        dest = target / name.replace(".example", "")
        if dest.exists() and not args.force:
            print(f"  exists   {dest}")
            continue
        with resources.as_file(scaffold / name) as src:
            shutil.copyfile(src, dest)
        print(f"  created  {dest}")

    db = Store(target / DEFAULT_DB)
    db.close()
    print(f"  ready    {target / DEFAULT_DB}")

    credentials = target / DEFAULT_CREDENTIALS
    if args.auth:
        try:
            client = GmailClient.from_files(
                credentials, target / DEFAULT_TOKEN, open_browser=not args.no_browser
            )
            print(f"\nAuthorized as {client.address()}. Token saved to {target / DEFAULT_TOKEN}.")
        except AuthError as exc:
            print(f"\n{exc}", file=sys.stderr)
            return EXIT_ERROR

    print(
        "\nNext steps:\n"
        f"  1. Put your Google OAuth client file at {credentials}"
        + ("  (found)" if credentials.exists() else "  (missing, see README)")
        + "\n"
        "  2. Edit contacts.csv, template.txt and campaign.toml\n"
        "  3. Preview:  gmail-merge send --dry-run\n"
        "  4. Send:     gmail-merge send\n"
        "  5. Later:    gmail-merge followup   and   gmail-merge status"
    )
    return EXIT_OK


def cmd_send(args: argparse.Namespace, ctx: Context) -> int:
    campaign = load_campaign(ctx.config_path)
    contacts = load_contacts(campaign.contacts)
    for warning in contacts.warnings:
        print(f"warning: {campaign.contacts.name} {warning}")
    print(f"Campaign '{campaign.name}': {len(contacts)} contact(s) in {campaign.contacts.name}")
    with Store(ctx.db_path) as store:
        result = ctx.engine(campaign, store).send(
            contacts.contacts,
            dry_run=args.dry_run,
            limit=args.limit,
            allow_missing=args.allow_missing,
            confirm=_confirm(args.yes, "email(s)"),
        )
    return EXIT_ERROR if result.failed else EXIT_OK


def cmd_followup(args: argparse.Namespace, ctx: Context) -> int:
    campaign = load_campaign(ctx.config_path)
    with Store(ctx.db_path) as store:
        result = ctx.engine(campaign, store).followup(
            dry_run=args.dry_run,
            limit=args.limit,
            confirm=_confirm(args.yes, "follow-up(s)"),
        )
    return EXIT_ERROR if result.failed else EXIT_OK


def _print_summary(store: Store, name: str, followups: int | None) -> None:
    counts = store.summary(name)
    total = sum(counts.values())
    print(f"Campaign: {name}")
    for status in STATUSES:
        line = f"  {status:<8} {counts[status]:>6}"
        if status == "sent" and counts[status]:
            stages = store.stage_counts(name)
            detail = ", ".join(
                ("first email" if s == 0 else f"follow-up {s}") + f": {n}"
                for s, n in sorted(stages.items())
            )
            line += f"   ({detail})"
        print(line)
    print(f"  {'total':<8} {total:>6}")
    contacted = counts["sent"] + counts["replied"] + counts["bounced"]
    if contacted:
        rate = 100.0 * counts["replied"] / contacted
        print(f"  reply rate: {counts['replied']}/{contacted} ({rate:.1f}%)")
    if followups is not None:
        print(f"  follow-up steps configured: {followups}")


def _print_list(store: Store, name: str) -> None:
    rows = store.list(name)
    if not rows:
        return
    width = max(len(r.email) for r in rows)
    print(f"\n  {'email':<{width}}  {'status':<8}  {'stage':<5}  {'last sent (UTC)':<16}  error")
    for r in rows:
        last = r.last_sent_at.strftime("%Y-%m-%d %H:%M") if r.last_sent_at else "-"
        error = (r.last_error or "")[:60]
        print(f"  {r.email:<{width}}  {r.status:<8}  {r.stage:<5}  {last:<16}  {error}")


def cmd_status(args: argparse.Namespace, ctx: Context) -> int:
    campaign: Campaign | None = None
    if ctx.config_path.is_file():
        campaign = load_campaign(ctx.config_path)
    elif not ctx.db_path.is_file():
        raise ConfigError(f"no {ctx.config_path} and no {ctx.db_path} found here")

    with Store(ctx.db_path) as store:
        if campaign is not None and args.refresh:
            print("Checking Gmail threads for replies and bounces...")
            result = ctx.engine(campaign, store).refresh()
            print(f"  {result.replied} new reply(ies), {result.bounced} new bounce(s)\n")
        names = [campaign.name] if campaign and not args.all else store.campaigns()
        if not names:
            print("No campaigns sent yet.")
        for i, name in enumerate(names):
            if i:
                print()
            steps = len(campaign.followups) if campaign and campaign.name == name else None
            _print_summary(store, name, steps)
            if args.list:
                _print_list(store, name)
        if args.export:
            fields = [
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
            with (
                Path(args.export).expanduser().open("w", encoding="utf-8-sig", newline="") as stream
            ):
                writer = csv.DictWriter(stream, fieldnames=fields)
                writer.writeheader()
                for name in names:
                    for row in store.list(name):
                        record = {field: getattr(row, field) for field in fields}
                        for field in ("first_sent_at", "last_sent_at", "replied_at", "bounced_at"):
                            value = record[field]
                            record[field] = value.isoformat(timespec="seconds") if value else ""
                        record["data"] = json.dumps(row.data, ensure_ascii=False)
                        writer.writerow(record)
            print(f"Exported status to {args.export}")
    return EXIT_OK


# -- parser ----------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gmail-merge",
        description="Personalized mail merge with automatic follow-ups, from your own Gmail.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "-c",
        "--config",
        default=DEFAULT_CONFIG,
        help=f"campaign file (default: {DEFAULT_CONFIG})",
    )
    common.add_argument(
        "--db", help=f"SQLite tracking file (default: {DEFAULT_DB} next to the config)"
    )
    common.add_argument(
        "--credentials",
        help=f"OAuth client file (default: {DEFAULT_CREDENTIALS} next to the config)",
    )
    common.add_argument(
        "--token", help=f"saved OAuth token (default: {DEFAULT_TOKEN} next to the config)"
    )
    common.add_argument(
        "--no-browser",
        action="store_true",
        help="print the Google sign-in URL instead of opening a browser",
    )

    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    p_init = sub.add_parser("init", help="create example campaign files in a folder")
    p_init.add_argument("directory", nargs="?", default=".", help="folder to set up (default: .)")
    p_init.add_argument("--force", action="store_true", help="overwrite existing files")
    p_init.add_argument(
        "--auth", action="store_true", help="sign in to Gmail now and save token.json"
    )
    p_init.add_argument("--no-browser", action="store_true", help="print the sign-in URL instead")

    p_send = sub.add_parser("send", parents=[common], help="send the first email to new contacts")
    p_send.add_argument("--dry-run", action="store_true", help="preview every email, send nothing")
    p_send.add_argument("--limit", type=int, help="send at most N emails this run")
    p_send.add_argument("-y", "--yes", action="store_true", help="don't ask for confirmation")
    p_send.add_argument(
        "--allow-missing",
        action="store_true",
        help="render missing placeholder values as empty instead of stopping",
    )

    p_follow = sub.add_parser(
        "followup", parents=[common], help="send due follow-ups to contacts who haven't replied"
    )
    p_follow.add_argument("--dry-run", action="store_true", help="preview follow-ups, send nothing")
    p_follow.add_argument("--limit", type=int, help="send at most N follow-ups this run")
    p_follow.add_argument("-y", "--yes", action="store_true", help="don't ask for confirmation")

    p_status = sub.add_parser("status", parents=[common], help="show campaign progress")
    p_status.add_argument(
        "--refresh", action="store_true", help="check Gmail for new replies/bounces"
    )
    p_status.add_argument("--list", action="store_true", help="show every contact")
    p_status.add_argument("--all", action="store_true", help="show every campaign in the database")
    p_status.add_argument(
        "--export", metavar="FILE", help="export contact status to a UTF-8 CSV file"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")  # e.g. Windows consoles in cp1252

    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return EXIT_OK
    if getattr(args, "limit", None) is not None and args.limit < 1:
        parser.error("--limit must be at least 1")

    try:
        if args.command == "init":
            return cmd_init(args)
        ctx = Context(args)
        handler = {"send": cmd_send, "followup": cmd_followup, "status": cmd_status}[args.command]
        return handler(args, ctx)
    except (ConfigError, CsvError, TemplateFieldsError, AuthError, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    except KeyboardInterrupt:
        print(
            "\nStopped. Progress is saved; run the same command again to resume.", file=sys.stderr
        )
        return EXIT_INTERRUPTED
