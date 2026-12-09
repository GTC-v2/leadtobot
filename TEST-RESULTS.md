# Version 1.13.0 validation

Result: **187 tests passed** on 9 December 2026 in the local Linux test
environment. Python compilation and `git diff --check` also passed.

Run `python -m unittest discover -s tests -v` from the repository root.

Coverage includes:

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
