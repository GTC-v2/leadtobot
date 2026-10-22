"""Remove the unassigned lead pool, with an exact-count gate and full backup."""
import argparse
from contextlib import closing
from datetime import datetime, timezone
import os
from pathlib import Path
import sqlite3
import sys
import uuid

from bot import InstanceLock, load_env


class CleanupError(Exception):
    pass


SCOPE = "SELECT id FROM leads WHERE status='available' AND owner IS NULL"


def inspect(db, expected=None):
    count = db.execute(f"SELECT COUNT(*) FROM ({SCOPE})").fetchone()[0]
    if expected is not None and count != expected:
        raise CleanupError(f"Expected {expected} unassigned leads, found {count}. Nothing removed.")
    for table, column in (("events", "lead_id"), ("users", "note_lead"),
                          ("outbox", "guard_lead")):
        if db.execute(f"SELECT 1 FROM {table} WHERE {column} IN ({SCOPE}) LIMIT 1").fetchone():
            raise CleanupError(f"Unassigned leads have linked records in {table}; nothing removed. Review required.")
    return count


def clear_unassigned(path, *, apply=False, expected=None):
    path = Path(path).resolve()
    if not path.is_file():
        raise CleanupError(f"Database does not exist: {path}")
    if apply and (expected is None or expected <= 0):
        raise CleanupError("Apply requires --expected with a positive lead count.")
    with InstanceLock(path), closing(sqlite3.connect(
            path.as_uri() + "?mode=rw", uri=True, timeout=30, isolation_level=None)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        count = inspect(db, expected)
        if not apply:
            return count, None
        backup_dir = path.parent / "backups"
        backup_dir.mkdir(exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
        backup = backup_dir / f"before-clear-unassigned-{stamp}-{uuid.uuid4().hex[:8]}.sqlite3"
        # Backup outside a write transaction: SQLite backup can stall otherwise.
        with backup.open("xb"):
            pass
        try:
            with closing(sqlite3.connect(backup)) as target:
                db.backup(target)
                if target.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise CleanupError("Backup verification failed. Nothing removed.")
        except BaseException:
            backup.unlink(missing_ok=True)
            raise
        print(f"Backup saved: {backup}", flush=True)
        db.execute("BEGIN IMMEDIATE")
        try:
            inspect(db, expected)
            db.execute(f"DELETE FROM phone_index WHERE lead_id IN ({SCOPE})")
            removed = db.execute("DELETE FROM leads WHERE status='available' AND owner IS NULL").rowcount
            if removed != expected:
                raise CleanupError("Lead count changed; cleanup rolled back.")
            db.commit()
        except BaseException:
            db.rollback()
            raise
        return removed, backup


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Perform removal; otherwise preview only")
    parser.add_argument("--expected", type=int, help="Exact number of unassigned leads to remove")
    args = parser.parse_args()
    project = Path(__file__).resolve().parent
    load_env(project / ".env")
    path = Path(os.environ.get("DATABASE_PATH", "data/leads.sqlite3"))
    if not path.is_absolute():
        path = project / path
    print(f"Database: {path.resolve()}")
    try:
        count, backup = clear_unassigned(path, apply=args.apply, expected=args.expected)
    except (CleanupError, sqlite3.Error, OSError) as exc:
        print(f"Cleanup stopped: {exc}", file=sys.stderr)
        return 1
    if backup:
        print(f"Removed: {count} unassigned leads. Remaining unassigned leads: 0.")
        print("Existing queues, users, outcomes, notes and callbacks retained.")
        print("Restart bot.py, then upload your replacement CSV.")
    else:
        print(f"Preview: {count} unassigned leads. Nothing removed.")
        print("Use --apply --expected COUNT to remove this pool with an automatic backup.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
