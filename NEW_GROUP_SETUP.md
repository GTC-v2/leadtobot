# New group and random IDs — Telegram Lead Desk 1.6.0

## What changes

- TEAM-070 through TEAM-120: 51 unique numbers, randomly chosen from unused numbers.
- Pending users have no team number until approved. Use the Approve button in the
  access request, or `/approve USER-123` using the actual request reference in `/users`.
- Configured bot administrators remain automatically approved and receive IDs too;
  they count toward the 51-number capacity. Admins and bots remain excluded from lead distribution.
- Revoke/reapprove keeps the same number. Revoked IDs are reserved until a team reset.
- Private queues, mobile buttons, call notes and the locally customized welcome remain.
- Installation alone preserves all current members, IDs, leads and group settings.

## 1. Install in the Telegram bot project

Stop the bot with Ctrl+C. Download telegram-new-group-update.zip into Downloads.
These commands belong in the Telegram bot project, not leadtobot:

```powershell
cd "$env:USERPROFILE\Downloads\telegram-leads-bot\telegram-leads-bot"
Expand-Archive -LiteralPath "$env:USERPROFILE\Downloads\telegram-new-group-update.zip" -DestinationPath . -Force
.\.venv\Scripts\python.exe apply_random_team_update.py
.\.venv\Scripts\python.exe bot.py --version
```

Expected version: `Telegram Lead Desk 1.6.0-random-team-ids`.
The installer backs up both original code and the database. It refuses unexpected
source layouts instead of overwriting your local edits. If it reports an error,
stop and share that output; never share .env or the bot token.

## 2. Choose what happens to the old leads

Keep the bot stopped. Preview the current data:

```powershell
.\.venv\Scripts\python.exe reset_for_new_group.py
```

Run exactly ONE reset option after choosing the intended lead policy.

For a completely empty lead database for the new group:

```powershell
.\.venv\Scripts\python.exe reset_for_new_group.py --apply --leads empty
```

To carry over untouched available/queued leads for later distribution:

```powershell
.\.venv\Scripts\python.exe reset_for_new_group.py --apply --leads keep-unused
```

Both options create a full database backup first, then clear registered users,
approvals, the group connection, pending group/DM messages and active call history.
The complete old history remains in the backup. Old users must request access again.
Internal record counters and processed update IDs remain to stop old buttons from
targeting new users or leads. A repeated reset is refused.

With `empty`, all old leads and their duplicate detection records are removed.
With `keep-unused`, untouched available/queued leads become unassigned; active,
worked, DNC and callback records become archived and cannot be distributed.
Their phone entries remain to block repeat import of worked numbers. Old callbacks
are canceled; their original details remain in the backup. `/stats` can therefore
show an `archived` count after this option. The new team gets no automatic assignments.

Neither option edits source CSVs or leadtobot's batch progress. Keep the backup;
restoring it later would also undo new work. Do not copy backups over a running database.

## 3. Configure the new administrators

```powershell
code .env
```

Keep BOT_TOKEN and DATABASE_PATH. Set ADMIN_IDS to your Telegram user ID plus only
the administrators authorized for the new team. Remove old admins who should no
longer have access. Example format: `ADMIN_IDS=123456789,987654321` (use real IDs).
If ADMIN_IDS is also set directly in your terminal environment, that value takes
precedence over .env; update or remove that terminal variable too.

The group connection is stored in the database, not the bot token. No new BotFather
token is needed for changing group. Remove the bot from the old group in Telegram
if it should no longer be a member there; the reset cannot remove Telegram memberships.

## 4. Connect the new group

Add the bot to the new group as an administrator. Your configured admin account must
also be a group administrator. Start the bot:

```powershell
.\.venv\Scripts\python.exe bot.py
```

In the NEW GROUP, send `/bindgroup@YourActualBotUsername`, replacing the username
with your bot's actual username. This binds the new group and prints a confirmation.
You do not need to enter a numeric group ID using this method.

Alternatively, to obtain the ID, send `/id@YourActualBotUsername` in that group
while the bot is running. This command must be sent from a configured admin account.
The existing offline `bot.py --set-group NEGATIVE_ID` command also remains available
with the bot stopped; it verifies destination permissions.

## 5. Approve and distribute

Each member opens the bot privately and sends /start. Admins approve the access
requests privately using their Approve buttons. The caller receives their random
team ID. Pending requests have USER references rather than assigned team IDs.
Check /users for the directory and identities.

Import the chosen CSV privately as admin. When the desired callers are approved,
run /distribute and inspect /queues. /distribute excludes configured bot admins,
group admins/owners and bots. Callers use Get Next Lead privately.

## Validation

97 automated tests passed on synthetic databases, including simultaneous approval
of all 51 IDs, pending registrations, range exhaustion, stable IDs, migration from
the old 90 limit, reset rollback, backups, stale buttons, queues and notes. Installer
checks also passed for preserving custom welcome text, backups and repeated execution.
Tests ran on Linux using a simulated Telegram API, not against your live group.
Windows uses the bot's existing Windows process lock implementation.

Optional local tests, with the bot stopped:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -q
```

If your local welcome text differs, an older welcome-specific assertion may need
its expected copy updated; the installer intentionally preserves your welcome.
