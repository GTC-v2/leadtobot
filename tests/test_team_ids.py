import concurrent.futures
import json
from pathlib import Path
import sqlite3
import unittest

from bot import ApiError, move_group
from store import RuleError, Store, team
import test_bot as workflow_tests


class TeamIdTests(unittest.TestCase):
    setUp = workflow_tests.WorkflowTests.setUp
    tearDown = workflow_tests.WorkflowTests.tearDown
    message = workflow_tests.WorkflowTests.message

    def test_ids_start_at_070_and_survive_restart_and_name_changes(self):
        self.assertEqual(team(self.admin['team_number']), 'TEAM-070')
        self.assertEqual(team(self.a['team_number']), 'TEAM-071')
        with self.s.tx() as db:
            before = [tuple(r) for r in db.execute('SELECT id,telegram_id,team_number FROM users ORDER BY id')]
            user, new = self.s.register(db, {'id': 101, 'first_name': 'Renamed'}, True)
            self.assertFalse(new)
            self.assertEqual(user['team_number'], 71)
        self.s = Store(self.path)
        with self.s.read() as db:
            self.assertEqual(before, [tuple(r) for r in db.execute('SELECT id,telegram_id,team_number FROM users ORDER BY id')])

    def test_51_unique_numbers_capacity_and_no_reuse_after_revocation(self):
        def register(uid):
            with self.s.tx() as db:
                return self.s.register(db, {'id': uid, 'first_name': 'Member'}, True)[0]['team_number']
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            numbers = list(pool.map(register, range(300, 348)))
        self.assertEqual(sorted(numbers), list(range(73, 121)))
        with self.s.tx() as db:
            db.execute('UPDATE users SET approved=0 WHERE id=?', (self.a['id'],))
        with self.assertRaisesRegex(RuleError, 'All 51'):
            register(999)
        with self.s.read() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM users').fetchone()[0], 51)

    def test_public_id_commands_and_internal_approval_buttons_target_same_account(self):
        with self.s.tx() as db:
            db.execute('UPDATE users SET approved=0 WHERE id=?', (self.a['id'],))
        self.bot.process(self.message(1, '/approve TEAM-071', uid=100))
        with self.s.read() as db:
            self.assertEqual(db.execute('SELECT approved FROM users WHERE id=?', (self.a['id'],)).fetchone()[0], 1)
            self.assertEqual(self.bot.find_user(db, 'TEAM-071')['telegram_id'], 101)
            with self.assertRaises(RuleError):
                self.bot.find_user(db, 'TEAM-0002')
        self.bot.process(self.message(2, callback=f"revoke:{self.a['id']}", uid=100))
        with self.s.read() as db:
            self.assertEqual(db.execute('SELECT approved FROM users WHERE id=?', (self.a['id'],)).fetchone()[0], 0)

    def test_legacy_internal_id_52_does_not_become_owner_70(self):
        path = Path(self.temp.name) / 'legacy.sqlite3'
        with sqlite3.connect(path) as db:
            db.executescript('''
                CREATE TABLE users(id INTEGER PRIMARY KEY AUTOINCREMENT,telegram_id INTEGER UNIQUE NOT NULL,name TEXT NOT NULL,username TEXT NOT NULL,approved INTEGER NOT NULL DEFAULT 0,note_lead INTEGER,note_version INTEGER,created REAL NOT NULL);
                INSERT INTO users VALUES(52,123456,'Existing','',1,7,3,0);
                CREATE TABLE leads(id INTEGER PRIMARY KEY AUTOINCREMENT,business TEXT NOT NULL,address TEXT NOT NULL,phones TEXT NOT NULL,owner INTEGER REFERENCES users(id),status TEXT NOT NULL DEFAULT 'available',version INTEGER NOT NULL DEFAULT 0,due REAL,notified INTEGER NOT NULL DEFAULT 0,created REAL NOT NULL);
                INSERT INTO leads VALUES(7,'Test','','["+12025550170"]',52,'callback',3,12345,0,0);
            ''')
        migrated = Store(path)
        with migrated.read() as db:
            row = db.execute('SELECT * FROM users').fetchone()
            self.assertEqual((row['id'], row['team_number'], row['telegram_id'], row['note_lead']), (52, 70, 123456, 7))
            lead = db.execute('SELECT * FROM leads').fetchone()
            self.assertEqual((lead['owner'], lead['status'], lead['due'], lead['version']), (52, 'callback', 12345, 3))

    def test_legacy_database_over_capacity_is_not_partially_renumbered(self):
        path = Path(self.temp.name) / 'too-many.sqlite3'
        with sqlite3.connect(path) as db:
            db.execute('CREATE TABLE users(id INTEGER PRIMARY KEY,telegram_id INTEGER UNIQUE NOT NULL,name TEXT NOT NULL,username TEXT NOT NULL,approved INTEGER NOT NULL DEFAULT 0,note_lead INTEGER,note_version INTEGER,created REAL NOT NULL)')
            db.executemany("INSERT INTO users VALUES(?,?,'Member','',1,NULL,NULL,0)", [(i, 1000+i) for i in range(1, 53)])
        with self.assertRaisesRegex(RuleError, 'All 51'):
            Store(path)
        with sqlite3.connect(path) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM users').fetchone()[0], 52)
            self.assertNotIn('team_number', [r[1] for r in db.execute('PRAGMA table_info(users)')])

    def group_api(self, bot_status='administrator', admin_status='creator', chat_type='supergroup', fail=False):
        class API:
            def call(self, method, **kw):
                if fail:
                    raise ApiError(503)
                if method == 'getChat':
                    return {'id': kw['chat_id'], 'type': chat_type, 'title': 'Real Team'}
                if method == 'getMe':
                    return {'id': 777, 'is_bot': True}
                if method == 'getChatMember':
                    return {'status': bot_status if kw['user_id'] == 777 else admin_status}
                raise AssertionError('Unexpected write API: ' + method)
        return API()

    def test_group_switch_archives_old_logs_and_preserves_records(self):
        with self.s.tx() as db:
            self.s.send(db, -100123, 'Old test note')
            self.s.send(db, -100123, 'Old failed note')
            db.execute('UPDATE outbox SET dead=1 WHERE id=2')
            self.s.send(db, 101, 'Private message', guard_user=self.a['id'])
            owners = [tuple(r) for r in db.execute('SELECT id,owner,status FROM leads ORDER BY id')]
        self.assertEqual(move_group(self.s, self.group_api(), {100}, -100999), ('Real Team', 2))
        with self.s.read() as db:
            self.assertEqual(self.s.setting(db, 'group'), '-100999')
            self.assertEqual([tuple(r) for r in db.execute('SELECT id,owner,status FROM leads ORDER BY id')], owners)
            self.assertEqual([tuple(r) for r in db.execute('SELECT chat_id,dead FROM outbox ORDER BY id')], [(-100123, 2), (-100123, 2), (101, 0)])
        with self.s.tx() as db:
            self.s.send(db, -100999, 'Live note')
        self.assertEqual(move_group(self.s, self.group_api(), {100}, -100999)[1], 0)
        with self.s.read() as db:
            self.assertEqual(db.execute('SELECT dead FROM outbox WHERE chat_id=-100999').fetchone()[0], 0)

    def test_group_switch_fails_without_permissions_or_api_and_retains_binding(self):
        for options in ({'bot_status': 'member'}, {'admin_status': 'member'}, {'chat_type': 'channel'}, {'fail': True}):
            with self.subTest(options=options):
                with self.assertRaises((RuleError, ApiError)):
                    move_group(self.s, self.group_api(**options), {100}, -100999)
                with self.s.read() as db:
                    self.assertEqual(self.s.setting(db, 'group'), '-100123')


if __name__ == '__main__':
    unittest.main()
