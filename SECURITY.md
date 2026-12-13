# Security Policy

## Supported versions

| Version | Supported |
| ------- | --------- |
| 1.x     | ✅        |
| < 1.0   | ❌        |

## Reporting a vulnerability

**Please do not report security vulnerabilities in public issues.**

Use GitHub's private reporting instead: go to the [Security tab](https://github.com/dariusdodow/gmail-merge/security) and click **Report a vulnerability**, or open <https://github.com/dariusdodow/gmail-merge/security/advisories/new> directly.

Please include:

- a description of the issue and its impact,
- steps to reproduce (a minimal campaign folder with **fake** data is ideal),
- the version (`gmail-merge --version`), OS and Python version.

You can expect an acknowledgement within 7 days. Once a fix is ready we'll publish a release and credit you in the advisory, unless you prefer to stay anonymous.

## Keeping your own setup safe

gmail-merge runs entirely on your machine. The sensitive files are:

| File | Contains | Advice |
| --- | --- | --- |
| `credentials.json` | your Google OAuth client ID and secret | keep private; never commit |
| `token.json` | an OAuth token that can send email as you and read your mail | keep private; never commit; delete it to sign out |
| `gmail-merge.db` | contacts, their status and Gmail thread IDs | personal data; never commit |
| `contacts.csv` | your contact list | personal data; never commit |

All of these are covered by the repository's `.gitignore`. If a token leaks, revoke access at <https://myaccount.google.com/permissions> and delete `token.json`. If `credentials.json` leaks, delete the OAuth client in Google Cloud Console and create a new one.

gmail-merge requests only the `gmail.send` and `gmail.readonly` scopes. It never modifies or deletes mail, and it reads thread metadata (sender, subject, a few headers) only to detect replies and bounces.
