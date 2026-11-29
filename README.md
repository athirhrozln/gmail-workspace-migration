# Gmail to Google Workspace migration tools

Two Python scripts I built and tested while planning a move of about 50 staff from **personal Gmail accounts** to **Google Workspace**:

- **`migrate.py`** copies all emails, with their labels, from personal Gmail accounts into Workspace mailboxes.
- **`tandatangan.py`** sets the same email signature for every staff member at once, with preview, backup and undo. ("Tandatangan" is Malay for signature.)

Full write-up with screenshots: **[athirahrozlan.com/case-studies/email-migration](https://athirahrozlan.com/case-studies/email-migration/)**

**Status:** Completed (tested in my own Google Workspace trial, November 2026). No client data was used.

![How migrate.py works](images/diagram.svg)

## Why I built it

Google offers two free ways to bring personal Gmail into Workspace, and each has a downside for an office of 50 people:

- **Data Migration** (uses the Gmail API, Google's official way for programs to work with Gmail): fast and needs no password, but moves **one account at a time**, and each staff member must approve a request email within 24 hours.
- **IMAP import** (IMAP is the standard way email apps read a mailbox): runs many accounts at once, but was about 20 times slower per account in my test, and a **delta sync** (copying only new emails) still scans the whole mailbox again.

I wanted real numbers before writing a quote, so I tested both, built my own script, and compared all three on the same mailboxes.

## Results

| Test | Method | Emails | Time | Delta sync |
|---|---|---:|---:|---:|
| Small mailbox | Google Data Migration | 1,047 | 10 min 37 s | only before the job is closed |
| Small mailbox | Google IMAP import | ~1,048 | 3 h 34 min | 2 h 48 min |
| Small mailbox | **migrate.py** | 1,064 | ~10.6 min* | ~1 s |
| Large mailbox | Google Data Migration | 39,919 | 6 h 36 min | only before the job is closed |
| Large mailbox | **migrate.py** | 40,038 | 3 h 13 min | ~10 s |
| 2 mailboxes at once | **migrate.py** | 1,483 | 6.9 min | 3 s |

\* Includes stopping to fix a bug mid-run. These are single test runs in my own setup, so real results will vary. Drafts cannot be imported through the Gmail API, and Gmail rejects some attachment types for security (1 email in the large mailbox).

![Large mailbox finished](images/t7b-import-done.png)

## How migrate.py works

1. **Reads each email only once.** It reads the "All Mail" folder over IMAP and picks up each email's labels at the same time through a Gmail IMAP extension (`X-GM-LABELS`). Google's IMAP import reads Inbox and All Mail separately, so many emails are handled twice.
2. **Imports through the Gmail API** with a **service account** (a "robot" account for programs) and **domain-wide delegation** (permission from the Workspace admin), limited to two narrow **scopes** (specific permissions): `gmail.insert` and `gmail.labels`.
3. **Sends 8 emails in parallel** per mailbox, with automatic retry on temporary Google errors (HTTP 429/5xx).
4. **Keeps a ledger** (a record of what is done) in a small **SQLite** file. Running the script again only sends new or failed emails, so a delta sync takes seconds and a stopped run resumes where it left off.
5. **Several mailboxes at once** with `--workers`, and a CSV report at the end.

Emails up to 4 MB are sent as **base64** (an encoding that turns any content into safe plain text); larger ones use a **resumable upload** (sent in parts). This fixed an `'ascii' codec` error I hit on emails containing emoji.

## How tandatangan.py works

1. **Preview** every signature on one HTML page before changing anything (`--pratonton`).
2. **Back up** each person's current signature to a CSV file.
3. **Apply and check** by reading the signature back from Gmail.
4. **Undo** from the backup with one command (`--pulih`).

| Preview | Result in Gmail |
|---|---|
| ![Signature preview](images/t6-preview.png) | ![New signature in Gmail compose](images/t6-compose.png) |

Uses the same service account with one extra scope: `gmail.settings.basic`.

## Tech stack

Python 3 · Gmail API (`google-api-python-client`, `google-auth`) · IMAP (`imaplib`) · SQLite · Google Cloud IAM · Google Workspace Admin console

## How to run

> The scripts print their progress messages in Malay (berjaya = done, gagal = failed, dilangkau = skipped).

**1. Install**
```
python -m pip install -r requirements.txt
```

**2. Google Cloud** (signed in as a Workspace admin)
- Create a project, enable the **Gmail API**, create a **service account**, and download its **JSON key** as `service-account.json` into this folder.
- New Workspace organisations block key creation by default (`iam.managed.disableServiceAccountKeyCreation`). Grant yourself the Organisation Policy Administrator role and turn the rule off **for this project only**. Turn it back on when you finish.

**3. Admin console:** Security → Access and data control → API controls → Manage Domain Wide Delegation → add the service account's Client ID with:
```
https://www.googleapis.com/auth/gmail.insert,https://www.googleapis.com/auth/gmail.labels,https://www.googleapis.com/auth/gmail.settings.basic
```

**4. Migrate emails.** Each source Gmail needs 2-Step Verification and an **app password** (a separate 16-letter password made only for one app). Copy `examples/akaun.example.csv` to `akaun.csv` and fill it in, then:
```
python migrate.py akaun.csv                       # full move, or resume / delta sync
python migrate.py akaun.csv --workers 3           # 3 mailboxes at the same time
python migrate.py akaun.csv --since 2025-01-01    # only emails after a date
```

**5. Set signatures.** Copy `examples/staf.example.csv` to `staf.csv`, change `SYARIKAT`, `LAMAN_WEB` and `WARNA` at the top of `tandatangan.py`, then:
```
python tandatangan.py staf.csv --pratonton        # preview only, no changes
python tandatangan.py staf.csv                    # apply (backup first)
python tandatangan.py --pulih backup_tandatangan_YYYYMMDD_HHMM.csv   # undo
```

## Security notes

- `service-account.json`, `akaun.csv` and the run files are listed in `.gitignore`. Never commit them.
- App passwords give full read access to a mailbox. Collect them in a private, controlled way, and ask staff to delete them after the move.
- Emails pass through the computer that runs the script, so a client must agree to this in writing.
- After the project: delete the app passwords, the JSON key (or the whole Cloud project), the domain-wide delegation entry, and the extra IAM role.

## Limits

- Email only: drafts, contacts and calendars are not moved.
- Needs an app password from each staff member. Google's Data Migration does not, so it is still the better choice when staff cannot share one.
- Tested with up to 2 mailboxes at once, not 50. At that size, internet speed and Gmail's download limits matter more, so start with a pilot of about five accounts.
- Gmail adds a "--" line above signatures. Each user controls this in their own settings; it cannot be changed through the API.

## Author

Nurul Athirah Rozlan · [athirahrozlan.com](https://athirahrozlan.com) · [LinkedIn](https://www.linkedin.com/in/athirahrozlan)
