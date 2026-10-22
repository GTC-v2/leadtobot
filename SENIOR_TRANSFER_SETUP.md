# Senior transfer update — version 1.7.0

After Answered, callers see each of these buttons on its own full-width row:

- End call
- Transfer to senior
- Add notes
- End & callback
- End & do not contact

End call keeps its existing behavior. Transfer to senior stops the timer and saves
the lead as `transferred`, keeping it reserved to its current owner. It reports
the time between tapping Answered and tapping Transfer to senior, excluding any
time spent subsequently speaking with the senior. This is a manual call log;
the button does not perform a telephone transfer or allocate the lead to another
bot user. Perform the actual handoff through your calling system.

Example main-group message:

> 🤝 Alex · TEAM-089 transferred to a senior · 2 minutes 15 seconds before transfer · #123

Callers can then type notes, get the next lead, Undo, Go back or view callbacks as
before. Notes still go to the main group. Undo reopens the same lead and retains
the transfer event, its duration and notes in history. `/stats` includes a
`transferred` count. Double taps and old buttons cannot save duplicate outcomes.

## Install

This patch is for your installed version 1.6.0-random-team-ids. It preserves your
locally edited welcome text, team IDs, approvals, leads, queues, notes, token and
group connection. It backs up the original code and database automatically.
It performs no group or data reset.

1. Download telegram-senior-transfer-update.zip into Downloads.
2. Stop the running bot using Ctrl+C in VS Code.
3. Run in the Telegram bot project terminal:

```powershell
cd "$env:USERPROFILE\Downloads\telegram-leads-bot\telegram-leads-bot"
Expand-Archive -LiteralPath "$env:USERPROFILE\Downloads\telegram-senior-transfer-update.zip" -DestinationPath . -Force
.\.venv\Scripts\python.exe apply_senior_transfer_update.py
.\.venv\Scripts\python.exe bot.py --version
```

Expected: `Telegram Lead Desk 1.7.0-senior-transfer`.
If installation reports an error, stop and share that error before continuing.

4. Restart the bot:

```powershell
.\.venv\Scripts\python.exe bot.py
```

5. A caller with an active lead can send /current, tap Answered, then use either
End call or Transfer to senior. If the timer was already running at restart,
/current refreshes the card with the new buttons and retains the original start
time. Previously sent cards do not change automatically.

Check that the main group shows the transfer with duration. Send a note afterward
and check it appears in the group too. Use a designated test lead if testing would
otherwise change the outcome of a real call.

## Validation

103 automated tests passed on synthetic databases with simulated Telegram calls.
Six transfer-specific tests cover full-width action rows, persistent timing,
group notifications, notes, next lead, ownership/approval restrictions, duplicate
callbacks, racing End/Transfer actions and Undo history. Existing End call,
callbacks, distribution and other workflow tests also passed.

Installer checks passed for the customized `Welcome to corp hitters.` text,
backups, exact patched code and safe repeated installation. Tests ran on Linux,
not on your live bot or physical mobile devices. Single-column button rows avoid
sharing horizontal space with adjacent actions.

Optional focused tests, from the bot project:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_senior_transfer.py -q
```
