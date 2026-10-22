# Remove the unwanted unassigned lead pool

This utility is for Telegram Lead Desk 1.5.0. Extract beside bot.py in your
telegram-leads-bot project. It uses your existing DATABASE_PATH from .env
(or the terminal environment), defaulting to data/leads.sqlite3.
It does not replace bot.py, store.py, your welcome text, or configuration.

## Run

1. Stop the running bot with Ctrl+C in its VS Code terminal.
2. Download telegram-clear-unassigned.zip to Downloads.
3. In PowerShell:

```powershell
cd "$env:USERPROFILE\Downloads\telegram-leads-bot\telegram-leads-bot"
Expand-Archive -LiteralPath "$env:USERPROFILE\Downloads\telegram-clear-unassigned.zip" -DestinationPath . -Force
.\.venv\Scripts\python.exe clear_unassigned_leads.py --apply --expected 1000
```

The script prints the database path and saves a full SQLite backup into a
backups folder beside the database before removing anything.
Successful output includes `Removed: 1000 unassigned leads`.
If it stops with an error, keep the output for troubleshooting.

4. After success, restart:

```powershell
.\.venv\Scripts\python.exe bot.py
```

5. Send /stats privately as admin. The removed available pool will be gone
   (a zero-count status may be omitted). Upload the replacement CSV privately
   to the bot. Check its import summary, then /distribute when callers are ready.
   /queues shows the resulting queue counts; it does not distribute leads.

## Scope

Only leads with status available and no owner are removed, together with their
phone deduplication entries. There is no import batch ID in this bot version:
this clears the entire unassigned pool, not a CSV selected by filename.
The exact-count check prevents proceeding unless that pool contains 1,000 leads.

Your 13 existing queued leads, worked leads, callbacks, notes, user approvals,
group configuration and notifications are retained. Distribution of a new CSV
will add to existing personal queues. Phone numbers belonging to retained
leads remain protected by duplicate detection. Canceled numbers may be imported again.

The utility refuses cleanup if candidate leads have linked history, notes in
progress or guarded notifications. It uses the bot's process lock and a SQLite
transaction. Close other manual database editors during maintenance as well.
Retain the backup; restoring it later would also revert subsequent work, so
do not overwrite a running database with a backup.

Your original CSV and leadtobot batching progress are not changed. Running the
batcher again still advances to its next batch.

Preview only, without deletion:

```powershell
.\.venv\Scripts\python.exe clear_unassigned_leads.py
```

## Validation

Seven synthetic database tests passed: precise removal and complete backup;
preservation of other records; canceled-phone reuse and retained duplicate
protection; preview/count guards; linked-record guards; transaction rollback;
running-bot locking; and refusal to create a missing database. These are local
automated tests, not tests against your live Telegram bot. The lock uses the
existing bot's platform-specific implementation; tests ran on Linux.

Optional test command from the bot project:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_clear_unassigned.py -q
```
