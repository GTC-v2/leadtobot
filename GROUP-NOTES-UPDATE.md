# Full notes in the main group

Version: `Telegram Lead Desk 1.4.3-group-notes`

The change is in `store.py`, inside `Store.event()`: note events now append the complete saved note below the caller's name, team ID and lead reference. The private acknowledgement in `Store.note()` says the note is saved and queued for the group. `bot.py` has updated help text and a new version marker.

Example group notification:

```text
📝 Alex (@alex) · TEAM-0002 added a note · #17

Spoke to the owner. Please call tomorrow afternoon.
```

Notes are still saved in the database. Outcomes keep their compact format. Contact fields are not automatically added to the notification, but any contact information a caller types into their note is shared as part of that note. Notes use plain text, so punctuation and HTML-like text are not interpreted as formatting. Long Unicode notes are split into messages without dropping text. Existing note limits and access checks remain in place.

This change applies to new notes; it does not repost historical notes. Delivery uses the existing durable notification queue, so Telegram interruptions can delay messages. The acknowledgement says queued rather than claiming immediate delivery.

## Install

This targeted installer is for your current `1.4.2-mobile-welcome` code. It preserves your custom welcome wording and other unrelated edits. It validates all expected changes before writing, and backs up the original code. It does not replace your whole `bot.py` with our copy.

Download `telegram-bot-group-notes-update.zip` into Downloads. Stop the running bot with Ctrl+C, then run:

```powershell
cd "$env:USERPROFILE\Downloads\telegram-leads-bot\telegram-leads-bot"
$notesBackupStamp = Get-Date -Format "yyyyMMdd-HHmmss"
.\.venv\Scripts\python.exe bot.py --backup ".\backups\before-group-notes-$notesBackupStamp.sqlite3"
```

After the backup succeeds:

```powershell
Expand-Archive -LiteralPath "$env:USERPROFILE\Downloads\telegram-bot-group-notes-update.zip" -DestinationPath . -Force
.\.venv\Scripts\python.exe apply_group_notes_update.py
.\.venv\Scripts\python.exe bot.py --version
```

Confirm `Telegram Lead Desk 1.4.3-group-notes`, then restart:

```powershell
.\.venv\Scripts\python.exe bot.py
```

## Test in Telegram

From an approved caller account, use an existing fictional test lead. Tap Add notes and send a test note, or send one after recording an outcome. Check that the main group shows the full note, caller identity and lead reference. The caller should receive a saved-and-queued acknowledgement. No need to reimport the test CSV.

75 automated tests passed with simulated Telegram responses, including full-note sharing, duplicate update suppression, preservation of multiline/plain text, maximum-length emoji notes, and all previous ownership, timer, distribution, permission and UI workflows. The installer is also checked against version 1.4.2 with a changed welcome, repeat installation, and incompatible source rejection. Live Telegram delivery is checked using the steps above.
