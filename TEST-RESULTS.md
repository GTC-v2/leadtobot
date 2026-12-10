# Version 1.14.5 validation

Result: **228 tests passed** on 10 December 2026 in the local Linux test
environment. Python compilation and `git diff --check` also passed.

Run `python -m unittest discover -s tests -v` from the repository root.

Coverage includes:

- Startup retries for transport/server failures, bounded backoff and Telegram
  retry_after; invalid tokens, webhooks and wrong bot identity still stop startup;
  Ctrl+C during startup exits cleanly before any worker starts.

- Waiting-request timeout fallback with the same update offset, persistence across
  restart, expiry back to waiting mode, no offset advance after failed requests,
  empty/full-batch pacing, full server retry_after and clean Ctrl+C during sleeps.

- Ten callers finishing old-list leads concurrently and receiving unique new-list
  leads; running timer, transfer and notes preserved; inactive callback reminders
  retired and regenerated on reselect; empty-list isolation; inactive Undo blocked;
  switching during a reminder membership check prevents its delivery.

- Full-name and phone-number CSV aliases, full-name card ordering, optional blanks,
  missing-phone rejection and business-only name fallback.

- Five-to-six caller automatic balancing: 600 untouched leads become six queues
  of 100 without changing five active leads; simultaneous approvals; retry after
  membership failure; stale membership/list snapshots discarded; paused jobs;
  durable jobs resumed after restart; a next-lead request racing a rebalance.
- Named uploads and append behavior, active-list isolation, global phone dedupe,
  admin-only selection, keeping current leads and pausing old-list callbacks on a switch,
  and migration of existing records into Main with unchanged progress.

- Ten callers entering membership checks simultaneously and receiving unique
  leads; ordered outcome/next actions; stalled callers/group deliveries not
  blocking other callers; durable work surviving restart.
- Required approval and password login, admin lead inspection, logout, expiry,
  resets, revoke, shared/individual mode, daily/persistent sessions, attempt
  lockout, signed proof tampering and stale login rejection.
- Password redaction before inbox insertion (including accidental group messages),
  and username changes retaining permanent account ownership.
- Pause/resume surviving restart, unchanged leads while paused, and pausing during
  membership lookup blocking subsequent private lead delivery.
- Empty fresh setup, refusal to overwrite configuration, explicit old-database
  preview/deletion and refusal to delete a running or new bot database.
- Existing imports, reservations, rebalance, notes, callbacks, undo/history,
  senior transfer, compact group logs and contact-card cooldowns.

Existing workflow fixtures pre-authenticate callers when testing lead operations.
Access-control tests use actual scrypt and do not bypass the password gate.
All tests use temporary databases and synthetic records.

These are automated local checks, not a live Telegram load test. Network issues,
Telegram rate limits and host sleep still affect responsiveness. The Windows
installation and iPhone contact dialing must be checked after configuration.

## Concurrency and recovery stress run

On 10 December 2026, the 208 tests passed again. Separate synthetic load and
fault runs covered 10, 25 and 50 callers, slower API responses, rate limits,
large notification history and abrupt process termination. See
[STRESS-RESULTS.md](STRESS-RESULTS.md) for timings, backlog and test limits.
