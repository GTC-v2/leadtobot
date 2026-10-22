import contextlib
import io
from pathlib import Path
import sqlite3
import tempfile
import unittest

from bot import InstanceLock
from store import Store
from clear_unassigned_leads import CleanupError, clear_unassigned


class CleanupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "leads.sqlite3"
        self.store = Store(self.path)
        with self.store.tx() as db:
            self.user, _ = self.store.register(db, {"id": 101, "first_name": "Caller"}, True)
            self.store.put(db, "group", -5483659295)
            self.store.import_rows(db, [(i, f"Example {i}", [f"+1202555{i:04d}"], "") for i in range(1, 1030)])
            self.kept_ids = []
            next_id = 1001
            for status, count in (("answered", 5), ("callback", 1), ("dnc", 3),
                                  ("invalid", 3), ("no_answer", 3), ("queued", 13), ("active", 1)):
                for _ in range(count):
                    db.execute("UPDATE leads SET status=?,owner=?,due=12345 WHERE id=?",
                               (status, self.user["id"], next_id))
                    self.kept_ids.append(next_id)
                    next_id += 1
            db.execute("INSERT INTO events(lead_id,user_id,kind,detail,created) VALUES(1001,?,'note','Keep this note',1)", (self.user["id"],))
            db.execute("UPDATE users SET note_lead=1029,note_version=0")
            db.execute("INSERT INTO outbox(chat_id,payload,guard_lead) VALUES(-5483659295,'{}',1006)")
            db.execute("INSERT INTO updates VALUES(99,1)")

    def snapshot(self):
        with self.store.read() as db:
            result = {t: [tuple(r) for r in db.execute(f"SELECT * FROM {t} ORDER BY 1")]
                      for t in ("users", "settings", "events", "outbox", "updates", "sqlite_sequence")}
            result["leads"] = [tuple(r) for r in db.execute("SELECT * FROM leads WHERE id>=1001 ORDER BY id")]
            result["phones"] = [tuple(r) for r in db.execute("SELECT * FROM phone_index WHERE lead_id>=1001 ORDER BY phone")]
            return result

    def run_cleanup(self, **kwargs):
        with contextlib.redirect_stdout(io.StringIO()):
            return clear_unassigned(self.path, **kwargs)

    def test_remove_only_unassigned_and_full_backup(self):
        before = self.snapshot()
        count, backup = self.run_cleanup(apply=True, expected=1000)
        self.assertEqual(count, 1000)
        self.assertEqual(before, self.snapshot())
        with self.store.read() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM leads").fetchone()[0], 29)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM phone_index").fetchone()[0], 29)
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
        with contextlib.closing(sqlite3.connect(backup)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM leads").fetchone()[0], 1029)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM phone_index").fetchone()[0], 1029)
        with self.assertRaises(CleanupError):
            self.run_cleanup(apply=True, expected=1000)

    def test_replacement_phone_allowed_worked_phone_still_duplicate(self):
        self.run_cleanup(apply=True, expected=1000)
        with self.store.tx() as db:
            self.store.import_rows(db, [(1, "Replacement", ["+12025550001"], ""),
                                       (2, "Duplicate worked", ["+12025551001"], "")])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM leads WHERE status='available'").fetchone()[0], 1)
            self.assertGreater(db.execute("SELECT id FROM leads WHERE business='Replacement'").fetchone()[0], 1029)

    def test_preview_and_wrong_count_preserve_everything(self):
        before = self.snapshot()
        self.assertEqual(self.run_cleanup(), (1000, None))
        for expected in (None, 0, 999):
            with self.assertRaises(CleanupError):
                self.run_cleanup(apply=True, expected=expected)
        self.assertEqual(before, self.snapshot())
        self.assertFalse((self.path.parent / "backups").exists())
        with self.store.read() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM leads").fetchone()[0], 1029)

    def test_linked_records_block_deletion(self):
        for statement in (
            "INSERT INTO events(lead_id,kind,detail,created) VALUES(1,'note','Keep',1)",
            "UPDATE users SET note_lead=1",
            "INSERT INTO outbox(chat_id,payload,guard_lead) VALUES(1,'{}',1)"):
            with self.subTest(statement=statement):
                with self.store.read() as db:
                    db.execute("BEGIN")
                    db.execute(statement)
                    from clear_unassigned_leads import inspect
                    with self.assertRaises(CleanupError):
                        inspect(db, 1000)
                    db.rollback()

    def test_delete_failure_rolls_back_phone_index(self):
        with self.store.tx() as db:
            db.execute("CREATE TRIGGER block_delete BEFORE DELETE ON leads BEGIN SELECT RAISE(ABORT,'test failure'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.run_cleanup(apply=True, expected=1000)
        with self.store.read() as db:
            for table in ("leads", "phone_index"):
                self.assertEqual(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 1029)

    def test_running_bot_lock_blocks_cleanup(self):
        with InstanceLock(self.path):
            with self.assertRaises(SystemExit):
                self.run_cleanup(apply=True, expected=1000)

    def test_missing_database_not_created(self):
        missing = self.path.parent / "missing.sqlite3"
        with self.assertRaises(CleanupError):
            clear_unassigned(missing, apply=True, expected=1000)
        self.assertFalse(missing.exists())


if __name__ == "__main__":
    unittest.main()
