# Lead bot stress test — 10 December 2026

Tested Telegram Lead Desk **1.14.2-contact-layout**, code commit `ef0dc31`.
All records and credentials were synthetic, in temporary SQLite databases. No
live bot token, actual Telegram requests, Canada records or production database
were used. Runtime code and settings were not changed.

## Method and scope

Production request, delivery and button-acknowledgement workers ran with their
normal 16 caller/16 delivery configuration, SQLite WAL and actual password
hashing/login during setup. Each scenario contained 5,000 synthetic leads.
Callers repeatedly requested their next lead, waited for its simulated delivery,
recorded no answer, waited for confirmation and repeated. Every phase submitted
all callers simultaneously. Per-chat and global delivery spacing remained enabled.

Reply times run from injecting the update into the local durable receiver until
the simulated sendMessage completes. They include the chosen API delay, worker
queues, database work and delivery spacing. They exclude real Telegram polling,
network variation, message rendering and the user's Windows hardware. This is a
short stress run, not a multi-day soak or production uptime certification.

## Results

| Callers | API delay per request | Actions | Median private reply | 95th percentile | Maximum |
|---:|---:|---:|---:|---:|---:|
| 10 | 0.1 s | 600 | 0.951 s | 1.233 s | 1.338 s |
| 25 | 0.1 s | 600 | 0.792 s | 1.380 s | 1.502 s |
| 50 | 0.1 s | 600 | 1.454 s | 2.644 s | 2.786 s |
| 10 | 0.5 s | 200 | 1.410 s | 1.992 s | 2.144 s |

The normal 10/25/50-caller scenarios each completed 600 actions. There were no
cross-caller duplicate lead assignments, failed outcomes, SQLite integrity errors
or remaining private/incoming queue items at their endpoints. Retrying group
notifications stayed queued separately; all notifications were not drained.

## Fault and recovery checks

- All **208 regression tests passed** in 8.883 seconds. Coverage includes CSV
  import, permissions/passwords, pause/resume, list selection, automatic
  rebalancing, call timers/transfers, notes, callbacks, undo, stale buttons and
  notification retries.
- Ten callers completed another 100 actions while every group send returned
  simulated HTTP 503. Private reply p95 was 1.237 seconds; 50 group logs remained
  waiting for retry, as expected.
- A 24-hour simulated sendContact 429 cooldown left text replies working for
  ten callers: 30 private replies, p95 1.168 seconds. Contact sends remained held.
- One caller's membership API request took two seconds; the other nine received
  their cards within 0.643 seconds. The slow caller received theirs in 2.109 seconds.
- A queued 1,000-request batch was recovered after recreating the runtime in
  1.36 seconds (delivery disabled). Replaying the same batch produced no repeated
  assignments or reply records; ten callers retained ten unique active leads.
- A separate Python worker process was forcibly killed with **967 requests
  pending**. Restart processed all 1,000 saved requests and recorded each of the
  ten outcomes once; recovery took 1.33 seconds, with delivery disabled.
  This verifies saved-action recovery, not exactly-once Telegram delivery:
  a process crash after Telegram accepts a send but before its local receipt is
  stored can still result in a repeated notification.
- With 100,000 sent-message history records and 10,000 pending group logs,
  selecting messages for delivery took at most 0.006 seconds in ten samples;
  all ten private chats remained selectable.

## Operational limits

Telegram's documented limits include about one message per second in one chat,
20 bot messages per minute in a group and about 30 broadcast messages per second.
Source: https://core.telegram.org/bots/faq#my-bot-is-hitting-limits-how-do-i-avoid-this

Group activity logs accumulated during the deliberately rapid tests: 277, 292
and 294 logs respectively after the normal 10/25/50-caller runs. A group log for
every action cannot remain instantaneous when the team exceeds the group limit.
The private reply timings above include this backlog. A Telegram-wide 429 is
still respected and can delay all sends; a network outage delays polling too.

The current Python process is hosted on the user's PC. Sleep, shutdown, loss of
internet/power and closing the process stop service. This test does not install
an external process supervisor or failover host. Automated restart on an
always-on host and monitoring would reduce downtime; zero downtime cannot be
promised from these results. Existing legacy TEAM-number allocation still caps
registration at 51 approved identities including admins; the 50-caller test used
one admin. It does not establish support for unlimited members.

## Repeat safely

From the repository root, with the two test tools installed:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe tools/stress_test.py --output stress-results.report.json
.\.venv\Scripts\python.exe tools/stress_faults.py --output stress-faults.report.json
```

These tools need no `.env`, token or production database. They create and remove
their own temporary records. Run timed tests away from a busy live bot process
so the test's CPU/disk work does not contend with callers.

To check the actual running Windows installation without sending messages,
consuming updates or changing lead data, use a separate terminal:

```powershell
cd "$env:USERPROFILE\Downloads\leadgenerationalbot"
.\.venv\Scripts\python.exe check_bot_health.py --env-file .env.leadbot
```

A live 10-caller check on an isolated test bot remains necessary to measure
end-to-end Telegram/iPhone/Windows behavior. Never run another polling process
with the production token for a load test.
