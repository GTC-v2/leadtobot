# Personal queues update

For version 1.4.2, see MOBILE-UPDATE.md for installation and the latest caller messages. `/queue` now returns the menu without counts; allocation counts are admin-only. The allocation rules below still apply.

Version: `Telegram Lead Desk 1.4.1-callers-only`

## What changes

Each caller has a reserved personal queue. **Get Next Lead** returns their active lead if one exists, otherwise their oldest due callback, otherwise the next lead in their own queue. It never takes an unassigned lead or another caller's lead.

Imports still check every phone against the existing database. New accepted leads wait unassigned until an admin runs `/distribute` privately. Approve all intended callers before running it. This avoids allocating a whole upload to the first person who registers.

### Distribute leads

```text
/distribute
```

This splits **all currently unassigned leads**, including any awaiting distribution from earlier imports, evenly among registered, approved human callers who currently belong to the main group. Configured bot admins (ADMIN_IDS), main-group admins/owners, and all bot accounts are excluded automatically. Approved users who have left the group are also excluded. The admin result lists excluded accounts and reasons. If there are no eligible callers, leads remain unassigned. A failed membership check leaves distribution unapplied so the bot can retry.

To choose a specific subset of approved callers:

```text
/distribute TEAM-0002 TEAM-0003 TEAM-0004
```

Replace these example IDs with the actual IDs from `/users`. Explicitly selected users must all be approved, non-admin human members of the main group; an invalid selection aborts the whole operation. Specifying an admin or bot ID cannot override the exclusion. Repeated IDs are counted once.

The split differs by at most one lead **for that distribution**. For 1,003 leads and 10 callers, three receive 101 and seven receive 100. When there is a remainder, extra leads go first to recipients with fewer total leads already owned, then by team ID. Every lead in the available pool is allocated. If there are fewer leads than callers, some receive zero.

Previously assigned admin test leads also stay assigned; they are not redistributed by this patch. Existing ownership is never moved: queued leads, active calls, completed leads, callbacks and notes stay with their original caller. Previous uneven allocations therefore may mean total ownership remains uneven. Each new distribution splits only the unassigned pool; it does not rebalance old queues.

The admin gets the added count and ready count for each recipient. Recipients with new leads get one short private shift message without an allocation count. No per-lead distribution notices are posted to the main group.

### Check allocations

```text
/queues
/queues 2
```

Admin-only, private summary: unassigned count and eight members per page, showing their team IDs, names, approval, ready leads, active leads, callbacks and total ownership. Total ownership includes completed leads.

Each caller can privately use:

```text
/queue
/next
```

An empty personal queue does not draw from anyone else. Future callbacks remain reserved. Ask an admin for another distribution after more leads are imported. New callers receive a share of future distributions; existing queues are not taken away from other callers. Revoking access keeps that person's allocation reserved, as before. Reapproval restores access to it.

## Install in your existing Windows project

1. Download the updated `telegram-bot-personal-queues-update.zip` into Downloads, replacing any earlier copy with that name.
2. Stop the running bot with **Ctrl+C** in its terminal.
3. Back up and apply the patch:

```powershell
cd "$env:USERPROFILE\Downloads\telegram-leads-bot\telegram-leads-bot"
$queueBackupStamp = Get-Date -Format "yyyyMMdd-HHmmss"
.\.venv\Scripts\python.exe bot.py --backup ".\backups\before-queues-$queueBackupStamp.sqlite3"
```

After the backup succeeds:

```powershell
Expand-Archive -LiteralPath "$env:USERPROFILE\Downloads\telegram-bot-personal-queues-update.zip" -DestinationPath . -Force
.\.venv\Scripts\python.exe bot.py --version
.\.venv\Scripts\python.exe bot.py
```

Version output must be `Telegram Lead Desk 1.4.1-callers-only`.

No dependency or environment changes are needed. The patch contains source code, tests and update guides. It preserves your database, token, group binding, users, IDs, approvals, all contact fields, notes, outcomes and call timers. Startup adds an index to support personal queues; it does not redistribute data automatically.

This patch changes the meaning of **Get Next Lead** immediately after restart. Existing active leads and due callbacks still work; unassigned leads now require `/distribute`. Import instructions in the bot also explain this step. Run only one bot instance against the same database, as before. Keep using that database for deduplication across imports.

## Telegram check after restarting

1. As admin, privately send `/users` and make sure the intended callers have pressed Start, joined the main group and been approved.
2. Send `/queues` to check how many leads are unassigned.
3. Send `/distribute`. Admins and bot accounts are excluded automatically; optional team IDs select a subset of eligible callers.
4. Send `/queues` again to check the split.
5. From two approved caller accounts, send `/next`. Compare their lead IDs and phone numbers; each should receive a different reserved lead.
6. Run `/distribute` again without importing more data. It should allocate zero new leads and preserve the queues.

Use synthetic test contacts for this check. If your earlier three test leads have all been assigned already, there are no unassigned leads to distribute; import a fresh test CSV with different phone numbers first. Reimporting the same phone numbers will correctly be skipped.

## Validation and limits

69 automated tests passed, including admin/owner/bot exclusions, explicit-ID override rejection, no-eligible-caller handling, preservation of existing admin test leads, exact even splitting, simultaneous allocations, simultaneous next-lead requests, empty-queue isolation, duplicate recipient IDs, repeated commands, rollback, membership failure retries, access restrictions, callback priority, existing-data preservation across restart, and the previous contact/timer workflows. Telegram responses in these tests are simulated; live testing uses your own bot after installation.

The allocation path uses temporary database tables rather than loading all leads into Python memory. The unchanged allocation engine also passed a separate synthetic check of 1,000,003 records across ten recipients, split into seven queues of 100,000 and three of 100,001. Distribution is transactional, so a failed operation rolls back together.

This update does not change the Telegram CSV upload limit: **5 MB / 20,000 rows**. Importing your million-row normalized CSV still needs the separate bulk-import update. The large synthetic test checks allocation, not large Telegram uploads or end-to-end production capacity.

This guide supersedes the shared-pool allocation descriptions in older guides. Contact fields and the compact group feed/manual call timer continue as described in `CONTACTS-UPDATE.md` and `COMPACT-UPDATE.md`.
