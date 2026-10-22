# Validation: 1.4.2-mobile-welcome

Command: `python -m unittest discover -s tests -q`

Result: **73 tests passed; 0 failures; 0 errors.**

The suite includes:

- Bold shift heading and branded welcome, with pending-user approval still enforced.
- Caller allocation counts hidden in distribution messages and /queue; admin counts retained.
- Long mobile buttons placed in their own rows, preserving their callback actions.

- Configured bot admins, Telegram group admins/owners and bot accounts excluded from new distribution.
- Explicit team IDs cannot override those exclusions; invalid selections do not partially allocate.
- No eligible callers leaves all available leads unassigned.
- 1,003 leads split evenly: three recipients get 101, seven get 100.
- Concurrent requests never assign a lead to two users.
- Concurrent/repeated distributions allocate each lead once.
- Empty personal queues never take from another caller or the unassigned pool.
- Database rollback, duplicate phone imports, membership/API failure retries and command permissions.
- Existing ownership, notes, callbacks, timers and previous admin test assignments preserved.
- Contact-field migration, private record access, compact group notifications, Undo and backups.

The tests use temporary databases and simulated Telegram API responses. Two simulated code-503 notification delays are intentional failure/retry checks; the suite completes successfully. No real Telegram messages or phone calls are sent by these tests. Live bot operation must be checked after installing with your own configuration.

The unchanged allocation engine previously passed a 1,000,003-record synthetic distribution check in 5.80 seconds in the build environment. This is not a claim about Telegram upload limits, production throughput or Windows performance.
