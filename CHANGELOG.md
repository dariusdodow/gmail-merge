# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- `status --export FILE` exports the selected campaigns' contact statuses and original fields to an Excel-compatible UTF-8 CSV.

## [1.0.0] - 2026-12-13

First public release.

### Added

- `gmail-merge init` creates a ready-to-edit campaign folder (campaign file, contacts, templates, follow-ups) and can sign in to Gmail with `--auth`.
- `gmail-merge send` sends personalized emails from a CSV through the Gmail API with OAuth.
  - `{{placeholder}}` and `{{placeholder|default}}` substitution in subject, plain text and HTML bodies, with HTML escaping.
  - Missing values are detected for every contact before anything is sent (`--allow-missing` to override).
  - `--dry-run` previews every email without signing in or sending.
  - Confirmation prompt (`--yes` to skip) and `--limit N`.
  - Resumable: contacts already emailed are never emailed twice, and new CSV rows are picked up.
- `gmail-merge followup` sends follow-ups in the same Gmail thread after a configurable number of days, only to contacts who haven't replied.
  - Reply, bounce and out-of-office detection from the Gmail thread.
- `gmail-merge status` shows a per-status summary, follow-up stages and reply rate; `--refresh` checks Gmail for new replies and bounces, and `--list` shows every contact.
- Rolling 24-hour daily limit, random delays between sends, and exponential backoff on Gmail rate-limit and server errors. Runs stop cleanly when Gmail's sending limit is reached.
- Local SQLite tracking of status (`pending`, `sent`, `replied`, `bounced`, `failed`) and follow-up stage.
- CSV loading with header normalization, delimiter detection, BOM/Windows-1252 support, and validation of email addresses and duplicates.
- Works on Windows, macOS and Linux with Python 3.10–3.13.

[Unreleased]: https://github.com/dariusdodow/gmail-merge/compare/v1.0.0...HEAD
[1.0.0]: https://github.com/dariusdodow/gmail-merge/releases/tag/v1.0.0
