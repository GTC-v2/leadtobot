from auth_fixture import authenticated_registrations
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from bot import Bot
from store import HOME, Store, parse_csv


class ContactTests(unittest.TestCase):
    def setUp(self):
        authenticated_registrations(self)
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / 'leads.sqlite3'
        self.s = Store(self.path)
        with self.s.tx() as db:
            self.user, _ = self.s.register(db, {'id': 101, 'first_name': 'Agent'}, True)
            self.s.put(db, 'group', -1001)

    def tearDown(self):
        self.temp.cleanup()

    def import_contact(self, text=None):
        data = text or 'business_name,first_name,last_name,email,phone,address\n,Alex,Example, typo@gmailo.com ,+12025550161,"10 Example St, Apt 1, Example City, MA 02108"\n'
        rows, errors = parse_csv(data.encode())
        self.assertEqual(errors, [])
        with self.s.tx() as db:
            self.s.import_rows(db, rows)
            self.s.distribute(db, [self.user['id']])
            return self.s.next(db, self.user)

    def test_personal_contact_roundtrip_and_group_reporting(self):
        lead = self.import_contact()
        self.assertEqual(lead['business'], '')
        self.assertEqual(lead['first_name'], 'Alex')
        self.assertEqual(lead['last_name'], 'Example')
        self.assertEqual(lead['email'], ' typo@gmailo.com ')
        self.assertIn('02108', lead['address'])
        with self.s.tx() as db:
            self.s.card(db, self.user, lead)
            self.s.finish(db, self.user, lead['id'], lead['version'], 'answered')
            self.s.note(db, self.user, 'Test call note')
        with self.s.read() as db:
            logs = '\n'.join(json.loads(r[0])['text'] for r in db.execute('SELECT payload FROM outbox WHERE chat_id=-1001'))
            private = '\n'.join(json.loads(r[0]).get('text', '') for r in db.execute('SELECT payload FROM outbox WHERE chat_id=101'))
        for value in ('Full name: Alex Example', 'Email:  typo@gmailo.com ', '02108'):
            self.assertNotIn(value, logs)
            self.assertIn(value, private)
        self.assertNotIn('Business:', self.s.describe(lead))
        restored = Store(self.path)
        with restored.read() as db:
            record = db.execute('SELECT * FROM leads WHERE id=?', (lead['id'],)).fetchone()
        self.assertEqual(record['email'], lead['email'])

    def test_full_name_columns_and_display_order(self):
        lead = self.import_contact('full_name,phone,email,address\nAlex de Example,+14165550161,alex@example.test,"10 Sample St, ON"\n')
        description = self.s.describe(lead)
        self.assertEqual(description.splitlines()[1:], [
            'Full name: Alex de Example', 'Phone: +14165550161',
            'Email: alex@example.test', 'Address: 10 Sample St, ON'])
        with self.s.tx() as db:
            self.s.card(db, self.user, lead)
        with self.s.read() as db:
            texts = [json.loads(r[0]).get('text', '') for r in db.execute('SELECT payload FROM outbox')]
        self.assertTrue(any(description in text and 'CURRENT LEAD' in text for text in texts))

    def test_six_column_export_aliases(self):
        data = b'Name,Email,Address,Phone Number,Order Number,Hardware\nAlex Example,alex@example.test,"10 Sample St, ON",+14165550161,.,.\n'
        rows, errors = parse_csv(data, country='44')
        self.assertEqual(errors, [])
        self.assertEqual(rows[0][2:], (['+14165550161'], '10 Sample St, ON', 'Alex Example', '', 'alex@example.test'))

    def test_full_name_optional_fields_and_missing_phone(self):
        data = b'full_name,phone,email,address\nAlex,+14165550161,,\nNo Phone,,x@example.test,Somewhere\n'
        rows, errors = parse_csv(data)
        self.assertEqual(len(rows), 1)
        self.assertEqual(len(errors), 1)
        self.assertIn('Missing phone', errors[0])
        lead = self.import_contact(data.decode()) if not errors else self.import_contact('full_name,phone,email,address\nAlex,+14165550161,,\n')
        self.assertEqual(self.s.describe(lead).splitlines()[1:], ['Full name: Alex', 'Phone: +14165550161'])

    def test_business_only_card_name_fallback(self):
        lead = self.import_contact('business_name,phone\nExample LLC,+14165550161\n')
        self.assertEqual(self.s.describe(lead).splitlines()[1:], ['Business: Example LLC', 'Phone: +14165550161'])

    def test_empty_optional_fields_are_allowed_and_not_invented(self):
        lead = self.import_contact('phone\n+12025550161\n')
        for field in ('business', 'first_name', 'last_name', 'email', 'address'):
            self.assertEqual(lead[field], '')
        self.assertEqual(self.s.display_name(lead), f"Lead #{lead['id']}")

    def test_business_and_person_fields_can_coexist(self):
        lead = self.import_contact('business_name,first_name,last_name,email,phone,address\nExample LLC,Alex,Example,,+12025550161,Somewhere\n')
        description = self.s.describe(lead)
        self.assertIn('Business: Example LLC', description)
        self.assertIn('Full name: Alex Example', description)
        self.assertNotIn('Email:', description)

    def test_callback_list_and_due_reminder_use_contact_name(self):
        lead = self.import_contact()
        with self.s.tx() as db:
            self.s.finish(db, self.user, lead['id'], lead['version'], 'callback', '1', now=10)
            Bot(self.s, None, {101}).callbacks(db, self.user)
            self.s.due_callbacks(db, now=4000)
        with self.s.read() as db:
            messages = [json.loads(r[0])['text'] for r in db.execute('SELECT payload FROM outbox WHERE chat_id=101')]
        self.assertTrue(any('Alex Example' in m and 'Your callbacks' in m for m in messages))
        self.assertTrue(any('CALLBACK DUE' in m and 'Email:' in m and 'Full name: Alex Example' in m for m in messages))

    def test_duplicate_contact_import_does_not_overwrite_worked_data(self):
        lead = self.import_contact()
        rows, errors = parse_csv(b'business_name,first_name,last_name,email,phone,address\nOther LLC,Other,Name,new@example.test,+12025550161,New address\n')
        with self.s.tx() as db:
            added, duplicates = self.s.import_rows(db, rows)
            stored = db.execute('SELECT * FROM leads WHERE id=?', (lead['id'],)).fetchone()
        self.assertEqual((added, len(duplicates)), (0, 1))
        self.assertEqual(stored['first_name'], 'Alex')
        self.assertEqual(stored['owner'], self.user['id'])

    def test_long_contact_details_are_not_truncated(self):
        original = 'Email: ' + 'x' * 4200 + '\nAddress: ' + '\U0001f600' * 2000
        with self.s.tx() as db:
            self.s.send(db, 101, original, HOME, guard_user=self.user['id'])
        with self.s.read() as db:
            payloads = [json.loads(r[0]) for r in db.execute('SELECT payload FROM outbox ORDER BY id')]
        self.assertEqual(''.join(p['text'] for p in payloads), original)
        self.assertTrue(all(len(p['text'].encode('utf-16-le')) // 2 <= 3500 for p in payloads))
        self.assertTrue(all('reply_markup' not in p for p in payloads[:-1]))
        self.assertIn('reply_markup', payloads[-1])

    def test_go_back_does_not_change_active_lead_and_undo_reopens_outcome(self):
        first = self.import_contact()
        with self.s.tx() as db:
            self.s.finish(db, self.user, first['id'], first['version'], 'answered')
            Bot(self.s, None, {101}).history(db, self.user)
            self.assertIsNone(self.s.current(db, self.user))
            reopened = self.s.undo(db, self.user)
            self.assertEqual(reopened['id'], first['id'])
            self.assertEqual(reopened['status'], 'active')

    def test_v1_database_migration_preserves_existing_work(self):
        old = Path(self.temp.name) / 'old.sqlite3'
        with sqlite3.connect(old) as db:
            db.executescript('''
                CREATE TABLE settings(key TEXT PRIMARY KEY,value TEXT NOT NULL);
                INSERT INTO settings VALUES('group','-100123');
                CREATE TABLE users(id INTEGER PRIMARY KEY AUTOINCREMENT,telegram_id INTEGER UNIQUE NOT NULL,name TEXT NOT NULL,username TEXT NOT NULL,approved INTEGER NOT NULL DEFAULT 0,note_lead INTEGER,note_version INTEGER,created REAL NOT NULL);
                INSERT INTO users VALUES(52,123456,'Existing Agent','existing',1,7,3,100);
                CREATE TABLE leads(id INTEGER PRIMARY KEY AUTOINCREMENT,business TEXT NOT NULL,address TEXT NOT NULL,phones TEXT NOT NULL,owner INTEGER REFERENCES users(id),status TEXT NOT NULL DEFAULT 'available',version INTEGER NOT NULL DEFAULT 0,due REAL,notified INTEGER NOT NULL DEFAULT 0,created REAL NOT NULL);
                INSERT INTO leads VALUES(7,'Existing Business','Old address','["+12025550161"]',52,'callback',3,9999999999,0,100);
                CREATE TABLE events(id INTEGER PRIMARY KEY AUTOINCREMENT,lead_id INTEGER REFERENCES leads(id),user_id INTEGER REFERENCES users(id),kind TEXT NOT NULL,detail TEXT NOT NULL,created REAL NOT NULL);
                INSERT INTO events VALUES(4,7,52,'note','Existing note',100);
            ''')
        migrated = Store(old)
        with migrated.tx() as db:
            lead = db.execute('SELECT * FROM leads WHERE id=7').fetchone()
            self.assertEqual((lead['owner'], lead['status'], lead['version'], lead['due']), (52, 'callback', 3, 9999999999))
            self.assertEqual(lead['first_name'], '')
            self.assertEqual(db.execute('SELECT detail FROM events WHERE id=4').fetchone()[0], 'Existing note')
            self.assertEqual(db.execute('SELECT telegram_id FROM users WHERE id=52').fetchone()[0], 123456)
            self.assertEqual(migrated.setting(db, 'group'), '-100123')
            db.execute("UPDATE leads SET first_name='Preserved' WHERE id=7")
        again = Store(old)
        with again.read() as db:
            self.assertEqual(db.execute('SELECT first_name FROM leads WHERE id=7').fetchone()[0], 'Preserved')
            self.assertEqual(db.execute('SELECT COUNT(*) FROM leads').fetchone()[0], 1)


if __name__ == '__main__':
    unittest.main()
