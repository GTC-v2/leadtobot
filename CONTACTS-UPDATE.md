# Telegram Lead Desk 1.2.0 — contact fields and Undo label

This update adds personal-contact fields to the existing bot. It is designed to install over the original project, including installations that did not apply the earlier CSV-header patch.

## What changes

- The button is now labelled **Undo**. Its callback action and behaviour remain the same, so older buttons still work.
- **Go back** displays the previous lead and recent history without changing its outcome or your active assignment.
- **Undo** reopens your latest eligible outcome as the active lead. It cancels a callback on that outcome, retains existing notes, and logs the correction to the main group. Finish any current active lead first; Undo cannot displace it.
- The bot imports and stores business name, first name, last name, email, phone numbers and full/partial address from the standard CSV.
- Business name is optional. Personal and business leads can appear in the same file. Missing name/email/address values are stored as blank and omitted from the card rather than invented.
- Email values are stored exactly as supplied, with no format validation or correction.
- The fields appear on private lead cards, group assignment/outcome/note logs, callback reminders and previous-lead history. Callback lists use a business name or contact name, falling back to the lead ID if both are absent.
- Long messages are split instead of silently truncating contact details.
- On startup, the database receives three new text columns. Existing user/team IDs, approvals, group binding, lead IDs, assignments, outcomes, notes and callbacks are retained. The migration is safe to run again.

The standard CSV header is:

```csv
business_name,first_name,last_name,email,phone,address
```

Only a phone column/value is required for import. Use the existing LeadToBot US-only converter before uploading: country filtering belongs to that preprocessing step. The bot still deduplicates every supplied normalized phone, checks ownership and requires approved group membership.

This update does not enrich or overwrite duplicate existing records. If the phone is already in the database, the incoming row is skipped, preserving any existing assignment and recorded work. Previously imported business-only records acquire blank new fields; the migration cannot invent contact names or emails.

## Install in your existing bot project

1. Download `telegram-bot-contacts-update.zip` into Downloads.
2. Stop the running bot with Ctrl+C in its original terminal.
3. In PowerShell, go to the existing bot project:

   ```powershell
   cd "$env:USERPROFILE\Downloads\telegram-leads-bot\telegram-leads-bot"
   ```

4. Before extracting the update, make a database backup using the existing bot:

   ```powershell
   $contactBackupStamp = Get-Date -Format "yyyyMMdd-HHmmss"
   .\.venv\Scripts\python.exe bot.py --backup ".\backups\before-contacts-$contactBackupStamp.sqlite3"
   ```

5. Extract the update directly into the current project:

   ```powershell
   Expand-Archive -LiteralPath "$env:USERPROFILE\Downloads\telegram-bot-contacts-update.zip" -DestinationPath . -Force
   ```

6. Verify the installed version:

   ```powershell
   .\.venv\Scripts\python.exe bot.py --version
   ```

   Expected: `Telegram Lead Desk 1.2.0-contacts`.

7. Restart:

   ```powershell
   .\.venv\Scripts\python.exe bot.py
   ```

No token, .env, administrator ID, group setup or dependency change is required. The archive contains only program files, updated tests, a synthetic contact test file and this guide. Keep the existing data folder and .env in place.

## First Telegram check

1. Privately send `/start` to the bot. The newly generated menu should say **Undo**. Existing chat messages keep their original button text; this update does not edit old Telegram messages retroactively.
2. Send `/import` and attach the included `contact-test.csv` as a file. It has three synthetic test records: one personal contact with an email, one business-only lead, and one personal contact with a blank email and partial address.
3. Expect 3 added, 0 duplicates and 0 invalid rows if these sample phone numbers are not already present. Do not call the example numbers.
4. Request the next lead and check the contact fields. If you already have an active lead, the bot correctly returns that existing lead until you finish it. Other queued leads can also come before the new samples.
5. Save an outcome and a note; check the matching group log includes the contact details and team ID.
6. Before requesting another lead, press **Go back** and confirm it only shows history. Then press **Undo** and confirm the latest outcome reopens.

The Telegram upload limit remains 5 MB / 20,000 rows. Your million-row output needs a separate bulk-import path or suitably sized batches; use the small included file to verify this update first. This update does not attempt to send that full dataset through Telegram.

## Validation

37 automated tests passed, including the existing assignment, approval, duplicate, callback and undo tests; migration from the old database schema; preservation of contact fields across restart; personal/business/blank-field imports; contact details in group logs and reminders; and lossless splitting of long messages. Telegram responses were simulated; a live check on your bot is still required.

Run tests locally with:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

This guide supersedes the business-name-required and long Undo-label descriptions in the original README for this update.
