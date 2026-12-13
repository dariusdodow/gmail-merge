# Contributing to gmail-merge

Thanks for taking the time to contribute! Bug reports, docs fixes, ideas and code are all welcome.

## Ways to help

- **Report a bug:** [open a bug report](https://github.com/dariusdodow/gmail-merge/issues/new?template=bug_report.yml). Include your OS, Python version, `gmail-merge --version` and the exact command you ran.
- **Suggest a feature:** [open a feature request](https://github.com/dariusdodow/gmail-merge/issues/new?template=feature_request.yml).
- **Pick an issue:** look for the [`good first issue`](https://github.com/dariusdodow/gmail-merge/labels/good%20first%20issue) label. Comment on the issue so nobody else starts the same work.
- **Improve the docs:** even fixing one confusing sentence in the README helps.

> **Never paste real credentials, tokens, contact lists or email addresses** into issues, PRs or test files. Use `@example.com` / `.org` / `.net` addresses (reserved for documentation).

## Development setup

```bash
git clone https://github.com/<you>/gmail-merge.git
cd gmail-merge
python -m venv .venv
# macOS/Linux:
source .venv/bin/activate
# Windows (PowerShell):
.venv\Scripts\Activate.ps1

pip install -e ".[dev]"
```

## Running checks

```bash
pytest                 # all tests; the Gmail API is mocked, no account needed
pytest --cov           # with coverage
ruff check .           # lint
ruff format .          # auto-format
```

CI runs the same checks on Linux, macOS and Windows with Python 3.10 to 3.13. Please make sure they pass locally before opening a PR.

## Project layout

```text
src/gmail_merge/
  cli.py         argument parsing and the init / send / followup / status commands
  engine.py      sending logic: first email, follow-up scheduling, rate limiting
  gmail.py       OAuth, MIME message building, Gmail API calls with retries
  replies.py     reply / bounce / auto-reply detection from a Gmail thread
  templating.py  {{placeholder}} rendering for subject, text and HTML
  contacts.py    CSV loading and validation
  config.py      campaign.toml parsing
  store.py       SQLite tracking database
  scaffold/      files created by `gmail-merge init` (keep in sync with examples/)
tests/           pytest suite; tests/conftest.py contains a fake Gmail service
```

## Pull request guidelines

1. Create a branch from `main`: `git checkout -b fix/short-description`.
2. Keep PRs focused: one fix or feature per PR.
3. Add or update tests for any behavior change. New Gmail API calls must be covered with the fake service in `tests/conftest.py`; tests must never hit the network.
4. Update `README.md` if you change user-facing behavior, and add a line under **Unreleased** in `CHANGELOG.md`.
5. If you change a file in `src/gmail_merge/scaffold/`, make the same change in `examples/` (a test checks they match).
6. Fill in the pull request template.

## Commit messages

Short, imperative subject lines are best, e.g. `Add --export option to status`. Reference issues with `Fixes #12` when applicable.

## Code of Conduct

This project follows the [Code of Conduct](CODE_OF_CONDUCT.md). By participating you agree to uphold it.
