# Team IDs and move to the real group

Version: `Telegram Lead Desk 1.5.0-team-ids`

## IDs

Displayed IDs use three digits: `TEAM-070` through `TEAM-090`. Existing registered accounts receive unused numbers in registration order during the first database startup after upgrading. New accounts receive the lowest unused number. Numbers stay fixed across restarts, approval changes and display-name changes; they are never reused for another account.

There are **21 IDs total**, including registered admins and pending accounts. New registrations stop with an explanatory message once the range is full. Existing accounts still work. If a database already contains more than 21 accounts, the migration stops without partially renumbering accounts; the range would need expanding first.

These are public labels, not replacement database keys. Telegram identities, internal user IDs, ownership, notes, callbacks, timers and approvals remain attached to the same people. Use `/users` to see the new mapping. Use the new labels in commands such as `/approve TEAM-071`, `/revoke TEAM-071`, `/who TEAM-071` and `/distribute TEAM-071 TEAM-072`. Old approval buttons still target their original internal account; old textual TEAM-000x commands are no longer valid. Sent Telegram messages are not edited, so send `/start` or `/current` to refresh the view.

## Prepare the real group

1. Add the bot to the real group and make it an admin.
2. Your account from `ADMIN_IDS` must also be an admin of that group.
3. While the existing bot is running, send `/id@YourActualBotUsername` **inside the real group**. Copy the negative group ID it returns. This only reads the ID; it does not move the binding.

## Install (keeps your custom welcome)

This installer patches your current `1.4.3-group-notes` files and preserves custom welcome wording, including “Welcome to cold wallet hitterz.” It validates the expected source before writing and backs up the original code. It includes the current automated tests.

Download `telegram-bot-team-live-update.zip` into Downloads. Stop the running bot with **Ctrl+C**, then back up before applying the update:

```powershell
cd "$env:USERPROFILE\Downloads\telegram-leads-bot\telegram-leads-bot"
$teamBackupStamp = Get-Date -Format "yyyyMMdd-HHmmss"
.\.venv\Scripts\python.exe bot.py --backup ".\backups\before-team-live-$teamBackupStamp.sqlite3"
```

After the backup succeeds:

```powershell
Expand-Archive -LiteralPath "$env:USERPROFILE\Downloads\telegram-bot-team-live-update.zip" -DestinationPath . -Force
.\.venv\Scripts\python.exe apply_team_live_update.py
.\.venv\Scripts\python.exe bot.py --version
```

The version must be `Telegram Lead Desk 1.5.0-team-ids`.

## Switch the group while the bot is stopped

```powershell
$liveGroupId = Read-Host "Paste the negative ID returned in your real Telegram group"
.\.venv\Scripts\python.exe bot.py --set-group $liveGroupId
```

This checks that the destination is a group, that the bot is its admin, and that at least one configured bot admin is also a group admin/owner. It needs an internet connection even though the polling bot is stopped. A failed check keeps the previous group binding. On success it prints the actual group title and ID.

Unsent notifications addressed to the old test group are marked inactive and retained in the database; they are **not forwarded into the real group**. Previously sent messages stay where they are. All existing lead records and reservations are retained. Repeating the switch to the same destination does not deactivate new live-group notifications.

Only after the switch reports the correct group, restart:

```powershell
.\.venv\Scripts\python.exe bot.py
```

## Approve the real callers

Have callers join the real group and send `/start` privately to the bot. Approve their requests as needed. Existing approved accounts retain their approval, but must also belong to the new main group. Former test users who are not in the real group cannot access leads. You can revoke unwanted accounts using their new IDs.

Check `/users`, then import/distribute only when the intended callers are approved. `/distribute` excludes configured bot admins, real-group admins/owners and bot accounts. Test leads that already have owners stay with them; remaining unassigned test leads still belong to the available pool until distributed. This update does not delete test data or take assigned leads away from anyone.

Verify the live setup using a fictional test lead: send a note from an approved caller and check it appears only in the real main group with the new TEAM-0xx label. Callers can use `/current` to refresh their existing cards. Admin counts remain in `/queues`; caller allocation counts remain hidden.

## Validation

82 automated tests passed with simulated Telegram responses. They cover the 21-ID range, concurrent registration, stable numbering, legacy-user migration without changing owners, public commands and internal approval buttons, group permission failures, old-log archival, repeat switches, and the existing distribution, duplication, note, timer and mobile workflows.

Installer checks also verify upgrading from 1.4.3 with a customized welcome, repeat installation, and rejecting incompatible code without partially editing files. The real group change must be performed with your actual group ID using the commands above; it has not been performed by the build tests.

Keep the PC awake and connected while the Python bot runs. Server hosting is deferred. The separate resumable 1,000-lead export script for `leadtobot` is the next task after this group/ID update; it is not part of this archive.
