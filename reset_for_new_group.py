"""Back up and clear the old membership/group for a new team. Preview by default."""
import argparse
from contextlib import closing
from datetime import datetime, timezone
import os
from pathlib import Path
import sqlite3
import sys
import uuid

from bot import InstanceLock, load_env


def reset(path, *, apply=False, lead_policy=None):
    path = Path(path).resolve()
    if not path.is_file():
        raise ValueError(f"Database does not exist: {path}")
    if apply and lead_policy not in {"empty", "keep-unused"}:
        raise ValueError("Choose --leads empty or --leads keep-unused before applying.")
    with InstanceLock(path), closing(sqlite3.connect(
            path.as_uri() + "?mode=rw", uri=True, isolation_level=None, timeout=30)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        summary = dict(db.execute("SELECT status,COUNT(*) FROM leads GROUP BY status"))
        members = db.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        print(f"Registered accounts: {members}. Leads by status: {summary}")
        if not apply:
            print("Preview only. No records changed.")
            return None
        # Repeating a reset must not remove a newly imported pool accidentally.
        if db.execute("SELECT 1 FROM settings WHERE key='new_group_reset'").fetchone():
            raise ValueError("A new-group reset was already completed. No records changed.")
        folder = path.parent / "backups"
        folder.mkdir(exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
        backup = folder / f"before-new-group-{stamp}-{uuid.uuid4().hex[:8]}.sqlite3"
        with backup.open("xb"):
            pass
        try:
            with closing(sqlite3.connect(backup)) as target:
                db.backup(target)
                if target.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise ValueError("Backup validation failed. No records changed.")
        except BaseException:
            backup.unlink(missing_ok=True)
            raise
        print(f"Complete old database backup: {backup}", flush=True)
        db.execute("BEGIN IMMEDIATE")
        try:
            db.execute("DELETE FROM outbox")
            db.execute("DELETE FROM events")
            if lead_policy == "empty":
                db.execute("DELETE FROM phone_index")
                db.execute("DELETE FROM leads")
            else:
                # Only untouched available/queued rows may be distributed again.
                # Retain worked numbers as archived records for deduplication.
                db.execute("""UPDATE leads SET owner=NULL,
                    status=CASE WHEN status IN ('available','queued') THEN 'available' ELSE 'archived' END,
                    version=version+1,due=NULL,notified=0,call_started=NULL""")
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='access_credentials'").fetchone():
                db.execute("DELETE FROM access_credentials")
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='inbox'").fetchone():
                db.execute("DELETE FROM inbox")
            db.execute("DELETE FROM users")
            # Keep update offset and processed-update IDs; never replay old actions.
            db.execute("DELETE FROM settings WHERE key NOT IN ('offset','receive_offset','access_proof_key','access_mode','access_session_hours')")
            db.execute("INSERT INTO settings(key,value) VALUES('new_group_reset',?)", (stamp,))
            # Do not reset AUTOINCREMENT: old approval buttons and lead buttons
            # must never resolve to new people or new leads.
            if db.execute("PRAGMA foreign_key_check").fetchone():
                raise ValueError("Database relationship check failed. Reset rolled back.")
            db.commit()
        except BaseException:
            db.rollback()
            raise
        print("Old members, group binding and pending messages cleared.")
        print("Update ADMIN_IDS in .env to contain only the new team's administrators.")
        print("Restart bot.py and bind the new group before approving callers.")
        return backup


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--leads", choices=("empty", "keep-unused"))
    args = parser.parse_args()
    root = Path(__file__).resolve().parent
    load_env(root / ".env")
    path = Path(os.getenv("DATABASE_PATH", "data/leads.sqlite3"))
    if not path.is_absolute():
        path = root / path
    print(f"Database: {path.resolve()}")
    try:
        reset(path, apply=args.apply, lead_policy=args.leads)
    except (ValueError, sqlite3.Error, OSError) as exc:
        print(f"Reset stopped: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
