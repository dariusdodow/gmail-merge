# gmail-merge

**Free, open-source GMass alternative: send personalized mail-merge emails with automatic follow-ups from your own Gmail account, right from the command line.**

[![CI](https://github.com/dariusdodow/gmail-merge/actions/workflows/ci.yml/badge.svg)](https://github.com/dariusdodow/gmail-merge/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/dariusdodow/gmail-merge)](https://github.com/dariusdodow/gmail-merge/releases)
[![Python](https://img.shields.io/badge/python-3.10%20%7C%203.11%20%7C%203.12%20%7C%203.13-blue)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![Code style: ruff](https://img.shields.io/badge/code%20style-ruff-261230)](https://github.com/astral-sh/ruff)

```text
$ gmail-merge send
Campaign 'spring-outreach': 120 contact(s) in contacts.csv
Send 120 email(s) from you@gmail.com? [y/N] y
[1/120] sent to alex.rivera@example.com
[2/120] sent to sam.chen@example.org
...
$ gmail-merge followup        # three days later
Checking 114 thread(s) for replies...
  sam.chen@example.org: replied
[1/113] follow-up 1 sent to alex.rivera@example.com
```

Your emails go out through the Gmail API from your own account, so they look like normal emails you wrote yourself, land in your Sent folder, and replies arrive in your inbox. No browser extension, no subscription, no third-party server: your contacts and credentials stay on your computer.

## Contents

- [Features](#features)
- [How it works](#how-it-works)
- [Install](#install)
- [Google Cloud setup (one time, ~5 minutes)](#google-cloud-setup-one-time-5-minutes)
- [Usage](#usage)
- [Follow-up example](#follow-up-example)
- [Campaign file](#campaign-file)
- [Templates](#templates)
- [Commands](#commands)
- [FAQ](#faq)
- [Roadmap](#roadmap)
- [Contributing](#contributing)
- [License](#license)

## Features

- **Personalized mail merge.** Contacts come from a CSV file, and any column becomes a placeholder: `{{first_name}}`, `{{company}}`, `{{anything}}`. Fallbacks work too: `{{first_name|there}}`.
- **Plain text + HTML.** Send plain text, HTML, or both (multipart). Values are HTML-escaped automatically.
- **Sent from your Gmail via the official API.** OAuth sign-in. Your token is saved locally in `token.json`, so you sign in once.
- **Dry run.** `--dry-run` prints every email exactly as it will be sent, without signing in or sending anything.
- **Automatic follow-ups.** Define follow-ups 1, 2, 3... that go out *X days* after the previous email, **in the same thread**, and **only if the contact hasn't replied**.
- **Reply and bounce detection.** Before each follow-up the Gmail thread is checked. Replies stop the sequence, bounces are flagged, and out-of-office auto-replies are ignored by default.
- **Stays under Gmail limits.** A rolling 24-hour cap (default 400/day), random delays between emails (default 20–60 s), and automatic retry with backoff on rate-limit errors.
- **Local tracking in SQLite.** Every contact's status (`pending`, `sent`, `replied`, `bounced`, `failed`) and follow-up stage lives in `gmail-merge.db`. Runs are resumable and nobody gets the same email twice.
- **Four simple commands:** `init`, `send`, `followup`, `status`.
- **Cross-platform.** Windows, macOS and Linux on Python 3.10+, tested in CI on all three.

## How it works

```text
contacts.csv ─┐
template.txt ─┼─> gmail-merge send ──> Gmail API ──> recipient
campaign.toml ┘          │
                         └─> gmail-merge.db  (who got what, thread IDs, stage)
                                   │
gmail-merge followup ──────────────┘
  for each contact whose next follow-up is due:
    read the Gmail thread ─> replied?  -> mark "replied", stop
                          ─> bounced?  -> mark "bounced", stop
                          ─> no reply  -> send follow-up N in the same thread
```

## Install

You need **Python 3.10 or newer** ([download](https://www.python.org/downloads/); on Windows, tick *"Add python.exe to PATH"* in the installer).

```bash
git clone https://github.com/dariusdodow/gmail-merge.git
cd gmail-merge
pip install .
```

Check it worked:

```bash
gmail-merge --version
```

> **Tip:** to keep it isolated, install with [pipx](https://pipx.pypa.io/): `pipx install .`
> If the `gmail-merge` command is not found, `python -m gmail_merge` works everywhere.

## Google Cloud setup (one time, ~5 minutes)

gmail-merge talks to Gmail through the official Gmail API, so you need your own (free) OAuth client. You do this once.

1. **Create a project.** Open the [Google Cloud Console](https://console.cloud.google.com/), click the project picker at the top, then **New project**. Name it something like `gmail-merge` and click **Create**.
2. **Enable the Gmail API.** Go to **APIs & Services → Library**, search for **Gmail API**, open it and click **Enable**.
3. **Configure the consent screen.** Go to **Google Auth Platform** (also listed as **APIs & Services → OAuth consent screen**) and click **Get started**:
   - *App name*: `gmail-merge`; *User support email*: your address.
   - *Audience*: **External** for a regular @gmail.com account. Google Workspace users can pick **Internal**.
   - *Contact information*: your address. Accept the policy and click **Create**.
4. **Add yourself as a test user** (External only). Open **Audience → Test users → Add users**, add the Gmail address you will send from, and save.
5. **Create the OAuth client.** Open **Clients → Create client** (or **Credentials → Create credentials → OAuth client ID**):
   - *Application type*: **Desktop app**; *Name*: `gmail-merge desktop`.
   - Click **Create**, then **Download JSON**.
6. **Save the file as `credentials.json`** in your campaign folder (the folder with `campaign.toml`).
7. **Sign in.** The first real `send` (or `gmail-merge init --auth`) opens your browser. Pick your account. Google will say *"Google hasn't verified this app"*: that's expected, because it's your own app. Click **Continue** and allow access. A `token.json` file is saved and reused from then on.

gmail-merge asks for two permissions only:

| Scope | Why |
| --- | --- |
| `gmail.send` | send your emails and follow-ups |
| `gmail.readonly` | read the threads of emails it sent, to detect replies and bounces |

It cannot delete, modify or label anything in your mailbox.

> **Keep `credentials.json` and `token.json` private.** Anyone holding them can send email as you. They are listed in `.gitignore`; never commit or share them.

## Usage

### 1. Create a campaign folder

```bash
mkdir spring-outreach && cd spring-outreach
gmail-merge init
```

This creates editable starter files:

```text
campaign.toml     settings, limits and the follow-up sequence
contacts.csv      your contacts (one row per person)
template.txt      first email (subject + plain text body)
template.html     optional HTML version
followup1.txt     follow-up 1
followup2.txt     follow-up 2
gmail-merge.db    tracking database (created empty)
```

Put your `credentials.json` in this folder (see [Google Cloud setup](#google-cloud-setup-one-time-5-minutes)).

### 2. Add contacts

`contacts.csv` needs an `email` column. Every other column can be used as a placeholder:

```csv
email,first_name,last_name,company,role
alex.rivera@example.com,Alex,Rivera,Acme Robotics,CTO
sam.chen@example.org,Sam,Chen,Northwind Labs,Head of Growth
jordan.lee@example.net,Jordan,Lee,,Founder
```

- Headers are normalized: `First Name`, `first-name` and `first_name` all mean `{{first_name}}`.
- Comma, semicolon (European Excel), tab and pipe separated files are detected automatically. UTF-8 (with or without BOM) and Windows-1252 both work.
- Rows with a missing or invalid email, and duplicates, are skipped with a warning.
- No `first_name` column but a `name` column? `first_name` is filled in from the first word of `name`.

### 3. Write your template

`template.txt`: the first line is the subject, then a blank line, then the body.

```text
Subject: Quick question about {{company|your team}}

Hi {{first_name|there}},

I came across {{company|your company}} and had a quick idea for your work as {{role|a leader there}}.

Would you be open to a 15-minute call next week?

Best,
Your Name
```

### 4. Preview with a dry run

```bash
gmail-merge send --dry-run
```

```text
Campaign 'my-first-campaign': 3 contact(s) in contacts.csv
------------------------------------------------------------------------
[1/3] To: alex.rivera@example.com
Subject: Quick question about Acme Robotics

Hi Alex,

I came across Acme Robotics and had a quick idea for your work as CTO.
...
Dry run: 3 email(s) previewed, nothing was sent.
```

The dry run needs no Google sign-in. If a contact is missing a value that the template uses without a default, gmail-merge stops and lists who's missing what, **before anything is sent**.

### 5. Send

```bash
gmail-merge send            # asks for confirmation
gmail-merge send --limit 20 # send only the first 20 new contacts
gmail-merge send --yes      # no prompt (for scripts / scheduled jobs)
```

It's safe to run `send` again at any time: contacts who already got the email are skipped, and new rows added to the CSV are picked up. If you press `Ctrl+C` or hit the daily limit, run it again later to continue where it stopped.

### 6. Check progress

```bash
gmail-merge status --refresh --list
```

```text
Checking Gmail threads for replies and bounces...
  2 new reply(ies), 1 new bounce(s)

Campaign: spring-outreach
  pending       0
  sent        117   (first email: 4, follow-up 1: 113)
  replied       2
  bounced       1
  failed        0
  total       120
  reply rate: 2/120 (1.7%)
  follow-up steps configured: 2
```

## Follow-up example

Define the sequence in `campaign.toml`. `after_days` counts from the **previous** email:

```toml
[[followups]]
after_days = 3          # 3 days after the first email
template = "followup1.txt"

[[followups]]
after_days = 4          # 4 days after follow-up 1
template = "followup2.txt"

[[followups]]
after_days = 7          # 7 days after follow-up 2
template = "followup3.txt"
```

`followup1.txt` can leave out the subject line. The follow-up is then sent as `Re: <original subject>` in the same Gmail thread, so the recipient sees the whole conversation:

```text
Hi {{first_name|there}},

Just bumping this to the top of your inbox in case it got buried.

Best,
Your Name
```

Then run `followup` once a day:

```bash
gmail-merge followup --dry-run   # see who would get what (checks replies, sends nothing)
gmail-merge followup             # send the follow-ups that are due
```

For each contact whose next step is due, gmail-merge reads the Gmail thread first:

| Thread contains | Result |
| --- | --- |
| a reply from the contact (or anyone else) | marked `replied`, no more follow-ups |
| a bounce (mailer-daemon, postmaster, `X-Failed-Recipients`) | marked `bounced`, no more follow-ups |
| only an out-of-office / auto-reply | ignored; the follow-up still goes out (set `count_auto_replies = true` to change this) |
| nothing new | follow-up sent in the same thread |

### Run follow-ups automatically

**macOS / Linux** (cron, every day at 9:15):

```cron
15 9 * * * cd /path/to/spring-outreach && gmail-merge followup --yes >> followup.log 2>&1
```

**Windows** (Task Scheduler, every day at 9:15):

```powershell
schtasks /Create /SC DAILY /ST 09:15 /TN "gmail-merge followup" /TR "cmd /c cd /d C:\path\to\spring-outreach && gmail-merge followup --yes >> followup.log 2>&1"
```

## Campaign file

`campaign.toml` (all paths are relative to this file):

```toml
name = "spring-outreach"        # unique; used to track who already got this campaign
contacts = "contacts.csv"
template = "template.txt"       # plain text; first line "Subject: ..."
# html_template = "template.html"  # optional HTML version

# from_name = "Your Name"       # display name in the From header
# reply_to = "replies@example.com"
# cc = []
# bcc = ["crm-dropbox@example.com"]

count_auto_replies = false      # true = an out-of-office reply stops follow-ups

[limits]
daily_limit = 400               # emails per rolling 24h, across all campaigns
min_delay_seconds = 20          # random pause between two emails...
max_delay_seconds = 60          # ...somewhere in this range

[[followups]]
after_days = 3
template = "followup1.txt"
# html_template = "followup1.html"
```

## Templates

| Syntax | Meaning |
| --- | --- |
| `{{first_name}}` | value of the `first_name` column. If it's empty, sending stops with a list of who is missing it |
| `{{first_name\|there}}` | value of `first_name`, or `there` if it's empty |
| `{{company\|"Acme, Inc."}}` | defaults may be quoted |
| `{{ First Name }}` | spaces and case don't matter |
| `{{email}}` | the contact's email address |

- **HTML:** set `html_template` to send a multipart email. Values are HTML-escaped, so a `<` in a company name can't break your layout. If you only provide HTML, a plain text version is generated for you.
- **Missing values:** pass `--allow-missing` to send anyway with empty values instead of stopping.

## Commands

| Command | What it does |
| --- | --- |
| `gmail-merge init [DIR] [--auth]` | create starter files in `DIR` (default: current folder); `--auth` signs in right away |
| `gmail-merge send [--dry-run] [--limit N] [--yes] [--allow-missing]` | send the first email to every contact who hasn't had it |
| `gmail-merge followup [--dry-run] [--limit N] [--yes]` | check replies and send the follow-ups that are due |
| `gmail-merge status [--refresh] [--list] [--all] [--export FILE]` | summary per status; `--refresh` checks Gmail for new replies and bounces; `--list` shows every contact; `--export` saves contact status to CSV |

Export a campaign with `gmail-merge status --export results.csv`. Add `--all` to export
all campaigns in the database. The UTF-8 CSV includes an Excel-compatible BOM, status,
follow-up stage, ISO timestamps (blank when unavailable), last error, and original
contact fields as JSON in the `data` column. Exporting alone does not connect to Gmail;
use `--refresh` explicitly to update replies and bounces first. The output path is
relative to the current directory, and an existing file is overwritten.

Options shared by `send`, `followup` and `status`:

| Option | Default |
| --- | --- |
| `-c, --config FILE` | `campaign.toml` |
| `--db FILE` | `gmail-merge.db` next to the campaign file |
| `--credentials FILE` | `credentials.json` next to the campaign file |
| `--token FILE` | `token.json` next to the campaign file |
| `--no-browser` | print the Google sign-in URL instead of opening a browser (servers, SSH) |

Exit codes: `0` success, `1` error or some emails failed, `130` interrupted.

## FAQ

**Is this really free?**
Yes. It's MIT-licensed, has no paid tier, and makes no calls to any server except Google's Gmail API.

**How many emails can I send per day?**
Google allows about **500 per rolling 24 hours** for free @gmail.com accounts and about **2,000** for Google Workspace accounts ([Gmail sending limits](https://support.google.com/a/answer/166852)). The default `daily_limit` of 400 leaves headroom for your normal email; Workspace users can raise it. Follow-ups count toward the limit. If Google still refuses (`sending limit exceeded`), gmail-merge stops cleanly and the next run continues where it left off.

**Will my emails land in spam?**
They're real emails sent from your account through Google's own API, so deliverability is the same as writing them by hand. Good practices still matter: personalize, keep volume modest, avoid spammy wording and lots of links, and email people who'll find it relevant. Random delays between sends avoid bursts.

**Why does Google say "this app isn't verified"?**
You created the OAuth app yourself and haven't submitted it to Google for review. Nobody else uses it, so that's fine: click *Continue*.

**I have to sign in again every 7 days.**
Google expires refresh tokens after 7 days for External apps in *Testing* mode. Either sign in again when asked (the browser opens automatically), or go to **Google Auth Platform → Audience** and click **Publish app**. It stays unverified and only usable by you, but tokens stop expiring weekly.

**I'm on a server without a browser.**
The simplest way: run `gmail-merge init --auth` once on your laptop, then copy `token.json` (and `credentials.json`) to the server. The token refreshes itself from then on. `--no-browser` prints the sign-in URL instead of opening a browser, but Google redirects back to `localhost` on the machine running gmail-merge, so it only helps where a browser can reach that machine.

**Does it track opens or clicks?**
No. Open tracking needs a hosted tracking pixel, which would mean a third-party server and a privacy trade-off. gmail-merge only tracks what it can see in your own mailbox: replies and bounces.

**How are replies detected?**
gmail-merge stores the Gmail thread ID of every email it sends. Before a follow-up it reads that thread (metadata only: sender, subject and a few headers, never the message bodies). Any message not sent by you counts as a reply, except out-of-office/auto-replies (`Auto-Submitted`, `X-Autoreply`, "Automatic reply:" subjects) and bounces.

**What if someone replies from a different address, or starts a new thread?**
It won't be detected automatically. Remove that person from the campaign by editing their status:
`sqlite3 gmail-merge.db "UPDATE contacts SET status='replied' WHERE email='alex.rivera@example.com'"`. A `mark` command is on the roadmap.

**Can I run several campaigns?**
Yes. Use one folder per campaign, or several campaign files sharing one database (`-c other.toml`). `status --all` shows them all. The daily limit is shared across every campaign in a database, because the Gmail limit is per account.

**Can I edit the CSV after sending?**
Yes. New rows get the first email on the next `send`, and rows already sent are skipped. Follow-ups use each contact's data as it was when the first email went out.

**Is my data sent anywhere?**
No. Contacts, templates, the tracking database and your OAuth token stay in your campaign folder. The only network traffic is to Google's APIs.

**Can I use a Google Workspace account or a custom domain?**
Yes. Any account that can use the Gmail API works. For Workspace you can choose the *Internal* audience, and no test users are needed.

## Roadmap

Contributions are welcome! Items marked 🟢 are good first issues.

- [x] 🟢 `status --export results.csv`: export per-contact status to CSV
- [ ] 🟢 Spintax in templates: `{Hi|Hello|Hey} {{first_name}}`
- [ ] 🟢 Do-not-contact list: skip any address listed in `unsubscribed.txt`
- [ ] 🟢 `send --dry-run --preview-dir previews/`: write each rendered email to an `.html`/`.txt` file
- [ ] 🟢 Send window: only send between configurable hours (e.g. 9:00–17:00 local time)
- [ ] `mark` command to set a contact's status manually (replied elsewhere, unsubscribed...)
- [ ] Attachments (per campaign and per contact via a CSV column)
- [ ] `List-Unsubscribe` header and `{{unsubscribe_link}}`
- [ ] Read contacts from Google Sheets and Excel (`.xlsx`)
- [ ] Send from a Gmail *Send-as* alias
- [ ] Scheduled sending (`send --at "2027-01-05 09:00"`)
- [ ] Publish to PyPI (`pip install gmail-merge`)

Have an idea? [Open a feature request](https://github.com/dariusdodow/gmail-merge/issues/new?template=feature_request.yml).

## Contributing

Bug reports, ideas and pull requests are all welcome. See [CONTRIBUTING.md](CONTRIBUTING.md) to get a dev environment running in two minutes, and please follow the [Code of Conduct](CODE_OF_CONDUCT.md). Found a security issue? Please follow [SECURITY.md](SECURITY.md) instead of opening a public issue.

## Disclaimer

gmail-merge is not affiliated with Google or GMass. Use it responsibly: send only to people who'd reasonably expect to hear from you, and follow anti-spam laws that apply to you (CAN-SPAM, GDPR/PECR, CASL...). You are responsible for the emails you send.

## License

[MIT](LICENSE) © 2026 Darius Dodon
