# Mobile and welcome update

Version: `Telegram Lead Desk 1.4.2-mobile-welcome`

## Caller messages

Approved callers using `/start` see the first line in bold:

```text
🎯 Shift started — time to run it up!

Welcome to hold wallet hitters.
Your ID: TEAM-xxxx
Approved.
You must also be a member of the main group to access leads.
Use /help for commands.
```

The actual assigned team ID replaces TEAM-xxxx. Pending users see the new welcome and their ID with “Awaiting admin approval,” without shift buttons or a shift heading. Approval and main-group membership checks still apply. Admins see the new welcome and their admin commands.

New distribution notifications to callers say:

```text
🎯 Shift started — time to run it up!

Tap Get next lead to begin. Good luck! 💪
```

The heading is a Telegram bold entity, including the correct emoji length. No fake targets, daily totals or call statistics are shown. This is welcome text; it does not add shift tracking or reset call records.

Caller messages no longer show allocation or total-ownership counts. `/queue` now returns the lead menu without counts. Admin-only `/queues` and distribution reports retain the counts. Approval messages still explain `/next` and `/help`.

## Mobile buttons

Short buttons remain paired. **Invalid number**, **Do not contact**, **End & callback**, and **End & do not contact** each have a row to themselves. Callback actions and permissions are unchanged. The extra width reduces crowding, but exact rendering still depends on the Telegram app, device and font settings; inspect the live card on a phone after installing.

Previously sent messages keep their old text and keyboards. Use `/start` for the new welcome and `/current` for a fresh current-lead card. An old notification already awaiting delivery before the update may still have its previous wording; historical notifications are not rewritten by this patch.

## Install

Download `telegram-bot-mobile-update.zip` into Downloads. Stop the bot with Ctrl+C, then run:

```powershell
cd "$env:USERPROFILE\Downloads\telegram-leads-bot\telegram-leads-bot"
$mobileBackupStamp = Get-Date -Format "yyyyMMdd-HHmmss"
.\.venv\Scripts\python.exe bot.py --backup ".\backups\before-mobile-$mobileBackupStamp.sqlite3"
```

After the backup succeeds:

```powershell
Expand-Archive -LiteralPath "$env:USERPROFILE\Downloads\telegram-bot-mobile-update.zip" -DestinationPath . -Force
.\.venv\Scripts\python.exe bot.py --version
```

Confirm `Telegram Lead Desk 1.4.2-mobile-welcome`, then start:

```powershell
.\.venv\Scripts\python.exe bot.py
```

No new dependencies are needed. Existing database records, IDs, access approvals, personal reservations, callbacks, notes and timers are retained. The patch also includes the previous contact fields, compact activity feed and caller-only distribution changes.

## Check in the test group

1. From an approved caller's private chat, send `/start`. Check the bold heading, welcome, ID, approval and help text.
2. Send `/queue`: it should show the menu without quantities. As admin, `/queues` should still show counts.
3. Send `/current`, or `/next` if no lead is active. Check the full-width Invalid number and Do not contact buttons on a phone.
4. Using a fictional test lead, tap Answered. Check the full-width End & callback and End & do not contact buttons, then tap End call.
5. After a future import and `/distribute`, check the caller receives the shift message without an allocation quantity. Existing reserved test leads do not need reimporting or redistribution for the UI checks above.

73 automated tests passed, including the full previous workflow and new checks for welcome formatting, pending-user access, hidden caller counts, retained admin counts, and mobile button actions. Tests use simulated Telegram responses; the device checks above are the live verification steps.
