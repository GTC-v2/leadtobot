# Telegram Lead Desk

A runnable Telegram bot for a team that works leads privately and reports activity to one shared group. Built September 2026. Source and automated tests are included. Telegram credentials and hosting are not configured in this download.

## What it does

| Requirement | Implemented behaviour |
| --- | --- |
| Unique user IDs | Permanent `TEAM-0001` style IDs, tied to numeric Telegram accounts, surviving username changes and restarts. |
| Admin permission | Users press Start to request access; configured admins receive private approval buttons. Approval and main-group membership are both required for lead access. |
| Private conversations | Each member receives their own lead cards in a private bot chat. Group messages are only used for setup and activity reporting. |
| Import your data | Admin uploads CSV UTF-8 privately. Supports business name, multiple phone numbers, and optional address/location. |
| Avoid clashing leads | A database transaction assigns one active lead per member. Assigned leads stay with their owner. Repeated Next taps show the existing active lead. |
| Deduplicate data | Phone numbers are normalized; a row is skipped if any supplied number already exists, including duplicates within the same upload. |
| Outcomes | Answered, No answer, Callback, Invalid number, and Do not contact. An outcome is required before another lead can be allocated. |
| Callbacks | Four top-level options: 1 hour, 2 hours, 4–8 hours with an exact-hour submenu, or next day. Reserved for the original agent. |
| Reminders | Due callbacks are privately sent automatically while the bot is running. They do not replace a current active lead. Due callbacks take priority on Next. |
| Notes | Add notes while working a lead, or send text after recording an outcome. Each note is tied to a lead and reported separately to the group. |
| Undo | Reopens the latest outcome if the agent has no active lead; cancels its callback if applicable and retains notes. Every undo is logged. |
| Go back | Read-only view of the previous lead and recent activity; does not release or switch the current assignment. |
| Group reporting | Assignment, outcomes, callback time, notes, undo, imports and access changes. Lead events contain the agent's team ID and business details. |
| Identity directory | `/users` and `/who TEAM-0001` are available only to configured admins in private chat. |
| Recovery | Durable update tracking, queued group messages with retry, SQLite backup command, Docker restart policy. |

The shared group will see business names, phone numbers, addresses, outcomes and notes. The directory mapping team IDs to Telegram identities is sent only to admins privately.

## First setup on Windows

Use Python 3.11 or later. Open PowerShell in the extracted `telegram-leads-bot` folder.

1. In Telegram, open the verified [@BotFather](https://t.me/BotFather), send `/newbot`, and choose a name and username. Use a new bot for these tests so an existing bot continues working.
2. Create the local configuration and install the timezone dependency:

   ```powershell
   py -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   Copy-Item .env.example .env
   notepad .env
   ```

3. Set `BOT_TOKEN` to the token from BotFather. Leave `ADMIN_IDS` blank for the first run. Save the file. Keep the token private; it belongs only in your local configuration or host's secrets.
4. Start the bot:

   ```powershell
   .\.venv\Scripts\python.exe bot.py
   ```

5. Open your new bot in Telegram, press Start and send `/id`. It returns your numeric Telegram user ID. This setup mode exposes no lead functionality.
6. Stop the bot with Ctrl+C. Put that numeric ID in `ADMIN_IDS` in `.env`, save, and run it again. For additional admins, use comma-separated numeric IDs. Each admin should press Start privately so approval requests can reach them.
7. Add the bot to your intended main group and make it an administrator. Telegram guarantees checks of other members through `getChatMember` only when the bot is an admin. You must also be an admin of the group. In that group send:

   ```text
   /bindgroup@YourActualBotUsername
   ```

   Replace `YourActualBotUsername` with the bot's real username. The bot confirms the group is connected. Only a configured admin can bind it, and the bot will refuse to silently switch an existing group.
8. Open the bot privately and send `/start`, then `/import`. Upload `sample-leads.csv` using Telegram's file attachment option. The supplied businesses and numbers are synthetic examples for checking the interface; do not call them.
9. Ask two team members to join the group and press Start in the bot privately. Approve their requests using the buttons sent to your private chat. They can then press **Get next lead**.

The PowerShell process must remain running. When the PC sleeps or shuts down, the bot and reminders stop until it starts again. Use the included deployment configuration for continuous operation.

## CSV import

The first row must contain the column names. Column names are case-insensitive. Save from Excel using **CSV UTF-8 (Comma delimited)**.

```csv
business_name,phone,phone_2,address,city,state,postcode
Example Bakery,+12025550101,,10 Example Street,Example City,DC,20001
Example Garage,+12025550102,+12025550103,20 Example Avenue,Example City,DC,20002
```

- `business_name` and `phone` headers are required. Address columns and `phone_2` are optional.
- Multiple numbers can be separated by `|` or `;` inside either phone column. Each business can have up to five distinct phone numbers.
- International `+countrycode` format is preferred. With `DEFAULT_COUNTRY_CODE=1`, US/Canada 10-digit numbers are accepted and normalized. For other countries, supply explicit international numbers; this version does not infer national dialing prefixes.
- Phone formatting is validated, but the bot does not verify that numbers are live or belong to the business.
- Any row sharing an existing normalized phone is skipped in full. Existing records are not overwritten. If a row has one duplicate and one genuinely new number, review and consolidate that business record before importing again.
- Matching is by phone number. Two rows for the same business with entirely different numbers are separate leads; consolidate these into one row if they must stay together. Shared switchboard numbers also count as duplicates.
- Maximum file size: 5 MB. Maximum rows per upload: 20,000. Invalid rows are skipped and the result reports counts and the first errors/duplicate row numbers.
- Only the documented columns are imported. Unknown extra columns are ignored. No XLSX reader is included; export to CSV first.

## Daily workflow and exact choices

1. Press **Get next lead**. The card contains the business, phone numbers, optional address, lead ID and your team ID.
2. Optionally press **Add notes** and send a text message. Repeated messages add separate notes to that selected lead until you cancel, record an outcome, or get a new lead.
3. Choose **Answered**, **No answer**, **Callback**, **Invalid number**, or **Do not contact**. The saved outcome is queued for the group immediately.
4. For Callback, choose the delay. **Next day** means the same local time on the following calendar day in `TEAM_TIMEZONE`; daylight-saving rules can change the elapsed hours. The 4–8 hour choice asks you to choose 4, 5, 6, 7 or 8 hours, so scheduling is deterministic.
5. Send optional notes after the outcome, then press **Get next lead**. Notes and outcomes appear as separate group log entries with matching lead/team IDs.

Defaults: team timezone `Europe/London`, US/Canada number normalization. Change these in `.env` before using real data. All members see the same team timezone; there is no per-member timezone or business-hours calendar in this version.

No-answer, invalid, answered and do-not-contact leads are retained with their original agent and never automatically put back into the shared pool. Repeated imports cannot reintroduce their phone numbers. Revoke prevents further bot access but also retains that agent's reservations; it does not silently send their leads to someone else. Reassignment and full history browsing are not included in this first version.

Old outcome buttons are validated against lead ownership and a state version. A stale tap cannot change a newer outcome. **Undo latest outcome** always means the latest eligible outcome, regardless of which older menu you tap it from. Undo requires no active lead; Go back remains available as a read-only view when working another lead.

## Commands

| Command | Who / where | Purpose |
| --- | --- | --- |
| `/id` | Anyone, private | Get their own Telegram numeric ID. |
| `/start`, `/help` | Anyone, private | Request access and show help. |
| `/next`, `/current` | Approved group member, private | Allocate next lead or show current lead. |
| `/back`, `/undo`, `/callbacks`, `/cancel` | Approved group member, private | Previous record, undo outcome, callback list, cancel notes. |
| `/approve TEAM-0001` | Configured admin, private | Grant access. |
| `/revoke TEAM-0001` | Configured admin, private | Revoke access. |
| `/users`, `/users 2` | Configured admin, private | Page through the identity directory. |
| `/who TEAM-0001` | Configured admin, private | See one member's identity. |
| `/stats` | Configured admin, private | Lead totals and pending/failed message counts. |
| `/import` | Configured admin, private | CSV upload instructions. |
| `/retrylogs` | Configured admin, private | Retry failed notifications to the main group after fixing permissions. |
| `/bindgroup@BotUsername` | Configured admin who is a group admin, main group | Bind the main activity group. |

Being a Telegram group admin does not automatically grant bot administrator privileges. `ADMIN_IDS` controls those privileges independently. IDs persist with the database; keep that database when upgrading.

## Continuous operation with Docker

Use a continuously running host with Docker Compose and persistent disk storage. The bot uses long polling, so it does not need an inbound HTTP port, a domain, or a webhook endpoint. It needs outbound HTTPS to Telegram.

Copy the project to the host and configure `.env` there with the same token/admin IDs. Start it using:

```bash
docker compose up -d --build
docker compose logs -f --tail=100 leadbot
```

The named `lead-data` volume retains assignments, users, notes, callbacks and notification queues across container replacement. `restart: unless-stopped` restarts the container after failures and host reboots when Docker starts.

Run exactly one instance for a bot token and database. Stop the Windows test process before starting the hosted process. The local file lock prevents two processes sharing one database; it cannot prevent another host using the same token. Multiple independent databases would break the single assignment pool. Do not deploy this as an autoscaling/serverless service or put the SQLite database on a shared network filesystem.

### Move tested data from Windows to Docker

To retain your test group binding, team IDs and imported records, stop the Windows bot and create a backup:

```powershell
.\.venv\Scripts\python.exe bot.py --backup backups\migration.sqlite3
```

Copy that backup and the project to the host. Before the first hosted startup:

```bash
docker compose build
docker compose create
docker compose cp backups/migration.sqlite3 leadbot:/app/data/leads.sqlite3
docker compose run --rm --user root leadbot chown -R leadbot:leadbot /app/data
docker compose up -d
```

This assumes a new destination volume with no existing database. Back up any existing destination first. If you intentionally start with a fresh database, users must register again, the group must be rebound, and the unique IDs will be newly allocated.

### Backups

For a local bot, this command makes a consistent database backup even while the bot is running:

```powershell
.\.venv\Scripts\python.exe bot.py --backup backups\leads-2026-09-07.sqlite3
```

Use a fresh filename each time. For Docker, make a backup inside the volume, then copy it off the host:

```bash
docker compose exec leadbot python bot.py --backup /app/data/backup-2026-09-07.sqlite3
docker compose cp leadbot:/app/data/backup-2026-09-07.sqlite3 ./backup-2026-09-07.sqlite3
```

Set up a daily backup job on your chosen host and store a copy away from that machine. This package provides the backup command; it does not configure a backup schedule automatically. To restore, stop the bot, preserve the existing data folder, and restore the backup as `leads.sqlite3` in a clean data directory. Do not leave old `-wal` or `-shm` files next to the restored database.

Restoring an older backup can repeat messages that were sent after that backup and restores the old assignment state. Coordinate a restore with the team before they resume working leads.

## Reliability and practical limits

- The automated suite covers concurrent assignment, duplicate updates, stale/cross-owner buttons, permission checks, notes, callbacks, undo, DST, backups and notification retries. Run it using `python -m unittest discover -s tests -v`.
- SQLite transactions commit the outcome, its group log entry and the processed update ID together. A Telegram outage does not erase the saved outcome. On restart, due callbacks are checked again and pending notifications resume.
- Group delivery is paced conservatively. Telegram documents a limit of 20 bot messages per minute in a group. A busy group's audit messages can queue even while members continue working privately. Assignments, outcomes and notes each generate messages; `/stats` shows the backlog.
- Notification delivery is at least once. If Telegram accepts a message but the response is lost, a retry can produce a duplicate log message. Event IDs identify the same recorded event. Workflow state changes are protected from duplicate Telegram updates.
- Telegram retains undelivered incoming updates for at most 24 hours. Keep the host running: clicks made during a longer outage may need to be repeated. Database records already committed remain persistent.
- If a user blocks the bot, private delivery can fail; they should unblock it and press Start again. If group permissions break, fix them and send `/retrylogs` privately as an admin. A callback reminder is not proof the agent read it.
- Lead access is checked on each action and before private lead-message delivery. Revocation cannot erase information already seen or saved by a member, nor restrict their reading of an activity group they still belong to.
- This version is one team, one bot, one main group and one running host. It does not include a web dashboard, automatic dialing, CRM integration, multi-host failover, or automated lead reassignment.
- The project was tested locally using simulated Telegram responses. A real Telegram acceptance test is still required with your bot, group and team accounts. The Docker deployment recipe is included but was not launched in the build environment.

## First live acceptance test

Use the synthetic sample leads and two different Telegram accounts:

1. Verify that an unapproved member can press Start but cannot receive a lead.
2. Approve both users, request leads at the same time, and confirm the lead IDs differ.
3. Tap Next repeatedly and confirm the current lead stays the same until an outcome is selected.
4. Save an outcome and note; check the group has the correct team ID, business, phone and note.
5. Schedule a callback, then Undo before getting another lead. Confirm the outcome reopens and the callback is cancelled.
6. Schedule another callback and let it become due; verify it returns to the same user. Finish an active lead first if needed.
7. Restart the bot and verify IDs, assignments, history and callbacks remain.
8. Tap an old outcome button and confirm it is rejected without changing the current lead.
9. Revoke a member and verify commands and old buttons cannot operate their leads.

## Troubleshooting

- **No response:** check that the process is running, `.env` is in its working directory, and the bot token is correct. A token already used by another process can produce Telegram conflict errors.
- **Existing webhook:** the app deliberately refuses to start with an existing webhook. Use a new bot token for this project or remove the old webhook only after intentionally retiring its previous backend.
- **Approval requests absent:** each configured admin must open the bot and press Start. Confirm `ADMIN_IDS` contains numeric Telegram user IDs, not usernames or team IDs.
- **Main group not bound:** make both yourself and the bot group admins and run the explicit `/bindgroup@BotUsername` command.
- **Membership check fails:** confirm the bot is still a group admin and the person belongs to the configured group.
- **Incorrect group needs repair:** stop the process, verify the intended negative group ID, then run `python bot.py --set-group -1001234567890` with the actual ID. This reroutes unsent group logs to that destination. Restart afterward. Ordinary conversion of the configured group into a supergroup is handled through Telegram's migration message when received.
- **No available leads:** import more rows, or check `/callbacks`. Leads with completed outcomes are not automatically recycled.
- **CSV rejected:** save as comma-delimited UTF-8 and use the sample headers. International numbers should begin with `+` and omit extensions.

## Reference documentation

- [Telegram BotFather and bot features](https://core.telegram.org/bots/features#botfather)
- [Telegram Bot API: membership, messaging, callbacks and update retention](https://core.telegram.org/bots/api)
- [Telegram FAQ: polling and message rate limits](https://core.telegram.org/bots/faq)
- [Python SQLite backup support](https://docs.python.org/3/library/sqlite3.html#sqlite3.Connection.backup)
