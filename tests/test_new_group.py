import concurrent.futures
import contextlib
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from bot import Bot, InstanceLock
from store import Store, RuleError
from reset_for_new_group import reset
import test_bot


class NewGroupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'db.sqlite3'
        self.s = Store(self.path)

    def test_pending_registration_does_not_consume_numbers(self):
        with self.s.tx() as db:
            for i in range(100):
                user, _ = self.s.register(db, {'id': 1000+i, 'first_name': 'Pending'})
                self.assertIsNone(user['team_number'])
                self.assertFalse(user['approved'])
        self.s = Store(self.path)
        with self.s.read() as db:
            self.assertEqual(db.execute('SELECT COUNT(team_number) FROM users').fetchone()[0], 0)

    def test_concurrent_approvals_use_all_51_numbers_without_duplicates(self):
        with self.s.tx() as db:
            ids = [self.s.register(db, {'id': i, 'first_name': 'Member'})[0]['id'] for i in range(1000, 1052)]
        def approve(uid):
            with self.s.tx() as db:
                number = self.s.assign_team_number(db, uid)
                db.execute('UPDATE users SET approved=1 WHERE id=?', (uid,))
                return number
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            numbers = list(pool.map(approve, ids[:51]))
        self.assertEqual(sorted(numbers), list(range(70, 121)))
        with self.assertRaisesRegex(RuleError, 'All 51'):
            approve(ids[-1])
        with self.s.read() as db:
            self.assertEqual(tuple(db.execute('SELECT approved,team_number FROM users WHERE id=?', (ids[-1],)).fetchone()), (0, None))

    def test_random_choice_happens_at_approval_and_id_stays_on_reapproval(self):
        bot = Bot(self.s, test_bot.FakeTelegram(), {1})
        with self.s.tx() as db:
            admin, _ = self.s.register(db, {'id': 1, 'first_name': 'Admin'}, True)
            pending, _ = self.s.register(db, {'id': 2, 'first_name': 'Caller'})
            with patch('secrets.choice', side_effect=lambda values: values[-1]) as choose:
                bot.change_access(db, admin, f"USER-{pending['id']}", True)
                choose.assert_called_once()
                assigned = db.execute('SELECT team_number FROM users WHERE id=?', (pending['id'],)).fetchone()[0]
                bot.change_access(db, admin, f'TEAM-{assigned}', False)
                bot.change_access(db, admin, str(pending['id']), True, internal=True)
                choose.assert_called_once()
            messages = '\n'.join(json.loads(r[0])['text'] for r in db.execute('SELECT payload FROM outbox WHERE chat_id=2'))
            self.assertIn(f"Your account: Caller (USER-{pending['id']})", messages)
        self.s = Store(self.path)
        with self.s.read() as db:
            self.assertEqual(db.execute('SELECT team_number FROM users WHERE id=?', (pending['id'],)).fetchone()[0], assigned)

    def seed_old_team(self):
        with self.s.tx() as db:
            user, _ = self.s.register(db, {'id': 123, 'first_name': 'Old member'}, True)
            self.s.put(db, 'group', -111)
            self.s.put(db, 'offset', 80)
            db.execute('INSERT INTO updates VALUES(79,0)')
            self.s.import_rows(db, [(i, f'Example{i}', [f'+120255501{i:02d}'], '') for i in range(1, 5)])
            db.execute("UPDATE leads SET status='queued',owner=? WHERE id=2", (user['id'],))
            db.execute("UPDATE leads SET status='callback',due=1,owner=? WHERE id=3", (user['id'],))
            db.execute("UPDATE leads SET status='dnc',owner=? WHERE id=4", (user['id'],))
            db.execute("INSERT INTO events(lead_id,user_id,kind,detail,created) VALUES(4,?,'note','Old note',0)", (user['id'],))
            self.s.send(db, -111, 'Old group notification')
            self.s.send(db, 123, 'Old DM')
        return user

    def do_reset(self, **kw):
        with contextlib.redirect_stdout(io.StringIO()):
            return reset(self.path, **kw)

    def test_empty_reset_backup_clear_and_old_buttons_cannot_match_new_ids(self):
        old = self.seed_old_team()
        backup = self.do_reset(apply=True, lead_policy='empty')
        with contextlib.closing(sqlite3.connect(backup)) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM users').fetchone()[0], 1)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM leads').fetchone()[0], 4)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM events').fetchone()[0], 1)
        with self.s.tx() as db:
            for table in ('users', 'leads', 'phone_index', 'events', 'outbox'):
                self.assertEqual(db.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0], 0)
            self.assertIsNone(self.s.setting(db, 'group'))
            self.assertEqual(self.s.setting(db, 'offset'), '80')
            new, _ = self.s.register(db, {'id': 456, 'first_name': 'New'})
            self.assertGreater(new['id'], old['id'])
            self.assertFalse(new['approved'])
            bot = Bot(self.s, test_bot.FakeTelegram(), {1})
            with self.assertRaises(RuleError):
                bot.find_user(db, str(old['id']), internal=True)
            self.s.import_rows(db, [(1, 'New', ['+12025550101'], '')])
            self.assertGreater(db.execute('SELECT id FROM leads').fetchone()[0], 4)
        with self.assertRaisesRegex(ValueError, 'already completed'):
            self.do_reset(apply=True, lead_policy='empty')

    def test_keep_unused_releases_queues_and_retains_worked_phone_deduplication(self):
        self.seed_old_team()
        self.do_reset(apply=True, lead_policy='keep-unused')
        with self.s.tx() as db:
            self.assertEqual([tuple(r) for r in db.execute('SELECT status,owner,due FROM leads ORDER BY id')],
                             [('available', None, None)]*2 + [('archived', None, None)]*2)
            self.s.import_rows(db, [(1, 'Duplicate DNC', ['+12025550104'], '')])
            self.assertEqual(db.execute('SELECT COUNT(*) FROM leads').fetchone()[0], 4)
            self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(), [])

    def test_reset_preview_requires_lead_choice_and_running_bot_blocks(self):
        self.seed_old_team()
        self.assertIsNone(self.do_reset())
        with self.assertRaises(ValueError):
            self.do_reset(apply=True)
        with InstanceLock(self.path):
            with self.assertRaises(SystemExit):
                self.do_reset(apply=True, lead_policy='empty')
        with self.s.read() as db:
            self.assertEqual(self.s.setting(db, 'group'), '-111')
            self.assertEqual(db.execute('SELECT COUNT(*) FROM users').fetchone()[0], 1)

    def test_reset_failure_rolls_back_all_tables(self):
        self.seed_old_team()
        with self.s.tx() as db:
            db.execute("CREATE TRIGGER refuse_reset BEFORE DELETE ON users BEGIN SELECT RAISE(ABORT,'test failure'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.do_reset(apply=True, lead_policy='empty')
        with self.s.read() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM leads').fetchone()[0], 4)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM outbox').fetchone()[0], 2)
            self.assertEqual(self.s.setting(db, 'group'), '-111')

    def test_old_90_limit_migrates_preserving_ownership_and_old_id_sequence(self):
        legacy = Path(self.temp.name) / 'legacy.sqlite3'
        with sqlite3.connect(legacy) as db:
            db.executescript('''
                CREATE TABLE users(id INTEGER PRIMARY KEY AUTOINCREMENT,telegram_id INTEGER UNIQUE NOT NULL,
                name TEXT NOT NULL,username TEXT NOT NULL,approved INTEGER NOT NULL DEFAULT 0,
                note_lead INTEGER,note_version INTEGER,created REAL NOT NULL,
                team_number INTEGER CHECK(team_number BETWEEN 70 AND 90));
                CREATE UNIQUE INDEX unique_team_number ON users(team_number);
                INSERT INTO users VALUES(52,123,'Existing','',1,7,3,0,90);
                INSERT INTO users VALUES(100,456,'Deleted','',0,NULL,NULL,0,NULL);
                DELETE FROM users WHERE id=100;
                CREATE TABLE leads(id INTEGER PRIMARY KEY AUTOINCREMENT,business TEXT NOT NULL,
                address TEXT NOT NULL,phones TEXT NOT NULL,owner INTEGER REFERENCES users(id),
                status TEXT NOT NULL DEFAULT 'available',version INTEGER NOT NULL DEFAULT 0,
                due REAL,notified INTEGER NOT NULL DEFAULT 0,created REAL NOT NULL);
                INSERT INTO leads VALUES(7,'Test','','["+12025550170"]',52,'callback',3,12345,0,0);
            ''')
        migrated = Store(legacy)
        with migrated.tx() as db:
            self.assertEqual(tuple(db.execute('SELECT id,team_number,note_lead FROM users').fetchone()), (52,90,7))
            self.assertEqual(db.execute('SELECT owner FROM leads').fetchone()[0], 52)
            with patch('secrets.choice', return_value=120):
                new, _ = migrated.register(db, {'id': 789, 'first_name': 'New'}, True)
            self.assertGreater(new['id'], 100)
            self.assertEqual(new['team_number'], 120)
            self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(), [])


if __name__ == '__main__':
    unittest.main()
