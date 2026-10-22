# Telegram Lead Desk 1.3.0 — compact group feed and manual call timer

## Group feed

Routine lead assignment is now private. The shared group receives short activity messages, for example:

```text
📵 Alex (@alex) · TEAM-0001 called — no answer · #12
📞 Alex (@alex) · TEAM-0001 is on a call · #13
✅ Alex (@alex) · TEAM-0001 call ended · 2 minutes 15 seconds · #13
📝 Alex (@alex) · TEAM-0001 added a note · #13
```

There are also brief messages for callbacks (including due time), invalid numbers, do-not-contact, Undo, imports and approval changes. The group sees the agent's Telegram display name and username, when available, together with their team ID. These are the agent's details, not the lead/contact's name.

Contact/business names, phone numbers, emails, addresses and full note text are no longer repeated in the shared group. The small `#13` is a lead reference that can be inspected privately. This update changes the group disclosure policy to match the requested screenshot; the original admin-only identity-directory command still remains private, but agent display names/usernames now appear on public activity lines.

## Timing workflow

1. Request a lead privately. No assignment card appears in the group.
2. If nobody answers, select **No answer**. One short group status is sent.
3. When someone answers, tap **Answered**. This now starts a manual timer and posts “is on a call.” It does not immediately complete the lead.
4. The private card shows **End call**, **Add notes**, **End & callback** and **End & do not contact**.
5. Tap **End call** when finished. The bot records an answered outcome and posts “call ended” with the tracked duration. You can then add notes or request another lead.
6. To schedule a callback after an answered call, use **End & callback** and choose the time. That final selection ends the timer and records the callback in one operation. Selecting the time is included in the tracked duration.

This is a manual activity timer. It uses server processing timestamps for Answered and the final outcome selection. It is not connected to a phone provider, does not detect pickup/hang-up, does not record ring time, and cannot verify actual connected talk time. Delayed processing or forgotten button taps affect the duration. If the bot restarts, a running timer survives and includes the elapsed downtime until the agent ends it. Use `/current` to recover the current card after restarting.

Repeated or stale buttons cannot restart a timer or finish the same outcome twice. Get next lead keeps returning the same active lead while the timer runs. An agent cannot record No answer or Invalid number while a timer is running; end the call through the current card. After an erroneous completion, Undo reopens the lead with no running timer, while the original timing event remains in history.

There is no timer value added to No answer or Invalid number because no connected-call timer was started. End & do not contact and End & callback include the timer duration when one was running. Historical answered outcomes created before this update do not acquire invented durations.

## Private details and notes

Full lead data and notes remain in the database. In a private bot chat, use:

```text
/lead 13
```

This shows the contact record and five recent events with full note text. To see older events:

```text
/lead 13 2
```

Configured admins can inspect any lead privately. Approved agents who still belong to the main group can inspect only leads assigned to them. Cross-owner requests are rejected. Long notes/details are split into private messages without truncating the stored text. Go back remains a read-only previous-lead view and links to the full private record.

Notes can be added during the timer or after the outcome. The group sees only “added a note”; admins use the lead reference to inspect the full note privately. No automatic direct-message broadcast of every note is added.

## Install

1. Save `telegram-bot-compact-update.zip` in Downloads.
2. Stop the existing bot using Ctrl+C in its original terminal.
3. In PowerShell, open the existing bot project and back up its database:

   ```powershell
   cd "$env:USERPROFILE\Downloads\telegram-leads-bot\telegram-leads-bot"
   $compactBackupStamp = Get-Date -Format "yyyyMMdd-HHmmss"
   .\.venv\Scripts\python.exe bot.py --backup ".\backups\before-compact-$compactBackupStamp.sqlite3"
   ```

4. Extract the patch into that project:

   ```powershell
   Expand-Archive -LiteralPath "$env:USERPROFILE\Downloads\telegram-bot-compact-update.zip" -DestinationPath . -Force
   ```

5. Verify the new version, then restart:

   ```powershell
   .\.venv\Scripts\python.exe bot.py --version
   .\.venv\Scripts\python.exe bot.py
   ```

   The version must be `Telegram Lead Desk 1.3.0-compact-calls`.

The patch preserves .env, group binding, permissions, IDs, contact records, notes and callbacks. Startup adds nullable timer columns to leads and a duration column to the event history. Existing historical rows retain their original information. No new dependencies are needed.

The new message style applies to newly created notifications. Old Telegram messages are not edited or deleted. Notifications that were already queued before installing the update may still arrive in the old style; this patch does not discard existing audit messages.

Send `/current` privately after restarting to refresh an active lead card, or `/start` for the main menu. Older messages still display their existing button labels. Older valid Answered buttons follow the new start-timer behaviour.

## Quick live check

Use a synthetic test lead; no actual calls are needed:

1. Request a lead and confirm no full lead card is posted to the main group.
2. Tap Answered. Confirm one short “is on a call” message.
3. Wait about 15 seconds and tap End call. Confirm a short ended message with approximately 15 seconds of duration.
4. Add a note. Confirm the group shows “added a note” without contact details or note content.
5. As admin, privately send `/lead NUMBER` using the number in the group status and confirm the full note is present.
6. Tap an old Answered/End call button and confirm it cannot change the saved outcome. Then Undo from the current menu to reopen the latest outcome if desired.

48 automated tests passed, covering the existing workflow, compact notifications, private note access, timer persistence, duplicate starts/ends, callback timing and Undo. Tests used simulated Telegram responses; real Telegram testing remains the next step.

This guide supersedes the previous full-group-log and immediate-Answered-completion descriptions. Other bot behaviour, including the existing Telegram upload size/row limits, remains as previously configured.
