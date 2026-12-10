# Leadgenerationalbot — Telegram Lead Desk 1.14.5

Private lead queues for approved group members. This release adds password access,
username labels, admin pause/resume and 16 caller / 16 delivery workers. Ten
simultaneous callers are covered by automated tests. Telegram rate limits,
network faults and the host computer still affect response times.

Version 1.14 adds named lead lists and automatic balancing when a new caller is
approved. Existing lead ownership, history, credentials and settings are retained
on upgrade. Previously imported leads are placed in the default `Main` list.

## Fresh Windows setup

Create **@leadgenerationalbot** with your current account in the verified @BotFather.
Save its token privately. Stop any running bot before updating files.

From this project folder in PowerShell:

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe setup_leadbot.py
.\.venv\Scripts\python.exe bot.py --env-file .env.leadbot
```

Setup prompts for the token with hidden input, creates `.env.leadbot` and selects
a unique database path. It starts with **no leads, members or group connection**.
An existing `.env.leadbot` is never overwritten. Old data is not loaded or deleted
automatically. Do not run historical patch ZIP installers on this release.

If you do not know your NEW admin Telegram ID, leave ADMIN_IDS blank in setup:

1. Start the bot and privately send `/id`.
2. Stop with Ctrl+C in the actual running terminal.
3. Run `code .env.leadbot`, add the new numeric ID to `ADMIN_IDS=`, save and restart.
4. Add the bot to your new group as administrator.
5. Send `/bindgroup@leadgenerationalbot` in that group from your configured admin account.

BOT_USERNAME is verified against Telegram at startup. A token belonging to a
different bot is refused before polling. Your deleted account's ID must not be
reused as the new administrator.

## Approval and passwords

Members join the main group, set a Telegram username and press Start privately
in the bot. Without a username, their name and a `USER-123` request reference
are displayed. Ownership and permissions use the permanent numeric Telegram
account ID, never the username. After changing a username, send `/start` to
refresh the directory. Existing leads remain with that same account.

In the configured admin's PRIVATE bot chat:

```text
/users
/approve @callername
/setpassword @callername REPLACE_WITH_A_PRIVATE_PASSWORD
```

Use a unique password of 5–128 characters and share it privately with the member.
They send `/login PASSWORD` in their private bot chat. Approval, password login
and main-group membership are all required. Passwords do not grant approval.
Admins must also log in to inspect leads with `/lead`; management controls remain
available without a password session.

Defaults: **individual passwords and 24-hour sessions**. Members enter the same
password again after expiry; a new password is not needed daily. Alternatives:

```text
/setpassword all REPLACE_WITH_A_PRIVATE_TEAM_PASSWORD
/sessionpolicy persistent
```

The first command switches to one shared password for approved members. Setting
an individual password switches back to individual mode. A mode change invalidates
all sessions. `/sessionpolicy daily` restores 24-hour sessions; either policy
change logs everyone out. Persistent sessions last until logout, reset or revoke.

Passwords are salted and hashed with scrypt. Credential commands are redacted
before durable inbox insertion; plaintext passwords are not stored in the bot
DB or logs. Telegram itself receives these messages; delete password messages
from the private chat after use if desired. Five incorrect attempts block login
for that account for 15 minutes. An admin password reset or `/lock @callername`
clears the attempt block and requires a new login.

## Import and distribute

Upload a normalized UTF-8 CSV privately as admin. `/import` shows instructions
but is not required before upload. Standard columns:

```csv
business_name,first_name,last_name,email,phone,address
```

Only `phone` is required. Use international numbers starting with `+` (including
UK `+44` or Australian `+61`). Optional blanks are accepted; emails are unchanged.
`phone_2`, `city`, `state`, `postcode` and `location` are also accepted. Limits:
5 MiB / 20,000 rows. Any row sharing an existing phone is skipped. Convert other
source headers into this format before upload.

Give each uploaded CSV a caption such as `UK customers` or `Australia customers`.
The caption becomes its list name; without a caption, the filename is used.
Uploading another CSV with the same name appends new non-duplicate leads to that
list. Duplicate phones are checked across **all lists**. Importing does not
automatically switch the active list or reset previous progress.

Only admins can browse and select lists:

```text
/lists
/use 2
/queues
```

Use the actual number from `/lists`, or `/use UK customers`. Selection schedules
automatic balancing of that list's untouched leads among all eligible approved
callers. Only one list is active at a time. Get next lead draws from that list;
an existing current lead is kept so the caller can finish it. After that, only
leads and due callbacks from the selected list are served. Other lists' callbacks
and reminders pause until reselected; their original due times and owners are
retained. Undo cannot reopen an inactive-list outcome. Read-only history remains
available. Switching away and back preserves each list's progress and reservations.
Previously delivered Telegram messages cannot be removed by switching, and a
send already in flight may still arrive.
`/queues` shows ready counts for the active list; active calls, callbacks and total
owned include all lists. `/lists 2` shows the next page of uploaded lists.

When an admin approves a new caller (by command or approval button), the bot
automatically rebalances remaining untouched leads in the active list. There is
no need to upload the original CSV again. For example, five callers with 600
untouched leads between them get 100 each after a sixth eligible caller is approved.
Current leads, live calls, callbacks, notes and any previously worked/opened leads
stay with their owners. Completed leads never return to circulation. Only the
untouched portion is balanced evenly; lifetime totals can differ.

The job runs in the background and survives restart. Simultaneous approvals are
coalesced; changes to approval or list selection during membership checks cause
a fresh check. Telegram errors leave queues unchanged and schedule a retry. The
admin receives completion details privately. A paused bot waits for `/resume`;
an unbound bot waits for the main group connection. Approval does not bypass the
shared/individual password requirement. Configured bot admins, main-group
admins/owners and bot accounts remain excluded. Password login is needed to
read leads, but not for the admin to reserve a caller's queue.

`/distribute` remains available to reserve only unassigned leads in the active
list without moving existing reservations. `/rebalance` manually balances its
untouched leads. Automatic balancing includes all eligible approved callers,
even if an earlier manual distribution selected a smaller subset.

## Remote admin control

```text
/pause
/resume
/botstatus
/revoke @callername
/lock @callername
```

`/pause` blocks caller reads/actions, retires pending private lead cards and holds
group notifications. Progress and ownership remain intact. Pause survives process
restart. `/resume` restores access; callers use `/current` or `/next`. A send
already in flight cannot be recalled, and delivered cards remain in chat history.
Telegram connectivity is necessary for the bot to receive the admin command.

This is a remote pause, **not termination of Python**. The bot stays online so
it can be resumed from Telegram. Ctrl+C shuts down the process. Run only one copy
per token/database and keep the computer awake while hosting locally.

`/revoke` removes approval and invalidates login; leads stay reserved. `/lock`
keeps approval and ownership but requires a fresh password login. Legacy TEAM
references remain accepted for existing installations but are no longer displayed;
historical notes and already-sent messages are not rewritten.

## Remove the old database

The optional helper permanently deletes only the selected old database and its
WAL/SHM sidecars. It refuses if the old bot is running. Backups, configuration
and code are not deleted. Stop the bot, then preview:

```powershell
.\.venv\Scripts\python.exe remove_old_database.py --env-file .env.crypto --expect-name crypto-leads-20261022_233443-d320a6b70704.sqlite3
```

Repeat with `--apply` to delete it. Skip this if it was already removed. Never
restart with `.env.crypto`; use `.env.leadbot` for the new bot. Local deletion does
not remove messages stored in Telegram.

## Reliability and checks

The durable inbox resumes pending work after restart. Requests for each caller
are serialized; separate callers run concurrently. SQLite write transactions
prevent overlapping assignments. Telegram calls run outside write transactions.
Acknowledgements and deliveries have separate workers. Phone-contact cooldowns
are separate from text delivery; server retry-after delays are respected.

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe check_bot_health.py --env-file .env.leadbot
```

The health check does not send messages or consume updates. Tokens, environment
files, DBs, customer CSVs and logs are ignored by Git. Tests use synthetic leads
and mocked Telegram APIs. Live latency and iPhone contact dialing still require
a device test after setup. See TEST-RESULTS.md.

Other update/setup documents are historical references. This README is the
current guide. Docker users can use the new `.env.leadbot` configuration with
`docker compose up --build -d`; the renamed volume starts empty and does not
reuse the old lead-data volume. Do not run Docker and PowerShell bot instances
with the same token simultaneously.

### Contact layout

Lead cards show full name, phone, email and address, in that order. Blank optional
fields are omitted; business-only records use the business name. When both are
present the business is an extra line after the contact details.

CSV columns `full_name,phone,email,address` are supported, alongside the existing
first_name/last_name fields. `Name`/`Full Name` and `Phone Number`/`phone_number`
are accepted header aliases. Full names are preserved without guessing how to
split surnames. Upload with caption `Canada` to name that list, then choose its
ID with `/lists` and `/use ID` as admin. Uploading alone does not activate a list.

### Automatic receive fallback

Version 1.14.4 normally uses Telegram waiting requests (`timeout=2`). If one
returns a transport TimeoutError, it retries with `timeout=0` at the same saved
offset. For five minutes it uses immediate requests with a one-second pause
after each successful batch, then retries normal waiting mode. This temporary
mode survives restart. It does not drop pending updates or change lead ownership.
A failed immediate request still uses the ordinary retry delay. Telegram
`retry_after` is respected in full, including values greater than 30 seconds.
Ctrl+C also shuts down cleanly during retry sleeps.

This is a workaround for intermittent waiting-request timeouts, not proof of a
Wi-Fi fault or a guarantee against network downtime. The first failed waiting
request can still take about the HTTP timeout, and immediate requests can also
fail. The existing health check now displays an active receive fallback deadline.

### Startup connection retries

Version 1.14.5 retries temporary failures in getWebhookInfo and getMe before
starting workers. Delay increases from 2 to 30 seconds; a longer Telegram
retry_after takes precedence. Logs include the safe error type so timeouts, DNS
and certificate errors can be distinguished. Ctrl+C stops startup cleanly.
Invalid credentials, an existing webhook or a mismatched bot username still
stop startup rather than bypassing checks. No TLS verification is disabled.
Connection retries cannot repair an internet outage or a local certificate fault.
