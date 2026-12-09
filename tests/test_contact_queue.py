import json
import time
import unittest
from unittest.mock import patch
from bot import ApiError, Bot
from store import Store, RuleError
import test_bot as workflow


class ContactQueueTests(unittest.TestCase):
    setUp = workflow.WorkflowTests.setUp
    tearDown = workflow.WorkflowTests.tearDown
    get = workflow.WorkflowTests.get
    message = workflow.WorkflowTests.message

    def held_contacts(self):
        deadline = time.time() + 83107
        with self.s.tx() as db:
            for user in (self.a, self.b):
                lead = self.s.next(db, user)
                self.s.phone_contact(db, user, lead)
                db.execute('UPDATE outbox SET attempts=1,next_try=? WHERE id=last_insert_rowid()', (deadline,))
                self.s.card(db, user, lead)
        return deadline

    def test_real_23_hour_contact_backlog_allows_text_keeps_deadlines(self):
        deadline = self.held_contacts()
        # Exercise actual upgrade from a 1.12 database with no method column.
        with self.s.read() as db:
            before_leads = [dict(r) for r in db.execute('SELECT * FROM leads ORDER BY id')]
            db.execute('ALTER TABLE outbox DROP COLUMN delivery_method')
        self.s = Store(self.path)
        self.bot = Bot(self.s, self.api, {100})
        rows, group = self.bot.outbox_rows()
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(r['delivery_method'] == 'sendMessage' for r in rows))
        self.bot.flush()
        self.assertEqual(len(self.api.sent), 2)
        self.assertTrue(all('CURRENT LEAD' in p['text'] for p in self.api.sent))
        with self.s.read() as db:
            self.assertEqual(float(self.s.setting(db, 'telegram_contact_pause_until')), deadline)
            held = db.execute("SELECT * FROM outbox WHERE delivery_method='sendContact'").fetchall()
            self.assertTrue(all(r['next_try'] == deadline and r['attempts'] == 1 and r['sent'] is None for r in held))
            self.assertEqual([dict(r) for r in db.execute('SELECT * FROM leads ORDER BY id')], before_leads)

    def test_contact_429_allows_text_but_defers_every_contact_across_restart(self):
        lead = self.get()
        with self.s.tx() as db:
            self.s.phone_contact(db, self.a, lead)
        def api(method, **kw):
            if method == 'getChatMember':
                return {'status': 'member'}
            if method == 'sendContact':
                raise ApiError(429, retry_after=86400)
            return {'message_id': 1}
        with patch.object(self.api, 'call', side_effect=api):
            self.bot.flush()
        self.bot = Bot(Store(self.path), self.api, {100})
        with self.s.tx() as db:
            self.s.send(db, 101, 'Normal reply')
            other = self.s.next(db, self.b)
            with self.assertRaisesRegex(RuleError, 'paused until'):
                self.s.phone_contact(db, self.b, other)
        rows, _ = self.bot.outbox_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(json.loads(rows[0]['payload'])['text'], 'Normal reply')
        self.bot.flush()
        self.assertEqual(self.api.sent[-1]['text'], 'Normal reply')

    def test_if_text_is_also_rate_limited_all_delivery_waits_after_restart(self):
        self.held_contacts()
        self.s = Store(self.path)
        self.bot = Bot(self.s, self.api, {100})
        def api(method, **kw):
            if method == 'getChatMember':
                return {'status': 'member'}
            raise ApiError(429, retry_after=86400)
        with patch.object(self.api, 'call', side_effect=api) as mocked:
            self.bot.flush()
        sends = [c for c in mocked.call_args_list if c.args[0] == 'sendMessage']
        self.assertEqual(len(sends), 1)
        self.bot = Bot(Store(self.path), self.api, {100})
        self.assertEqual(self.bot.outbox_rows()[0], [])

    def test_membership_rate_limit_is_not_misclassified_as_contact_limit(self):
        lead = self.get()
        with self.s.tx() as db:
            self.s.phone_contact(db, self.a, lead)
        with patch.object(self.api, 'call', side_effect=ApiError(429, retry_after=30)):
            self.bot.flush()
        with self.s.read() as db:
            self.assertGreater(float(self.s.setting(db, 'telegram_send_pause_until')), time.time())
            self.assertIsNone(self.s.setting(db, 'telegram_contact_pause_until'))

    def test_contact_cooldown_command_explains_without_more_contacts(self):
        deadline = self.held_contacts()
        self.s = Store(self.path)
        self.bot = Bot(self.s, self.api, {100})
        self.bot.process(self.message(1, '/phone'))
        with self.s.read() as db:
            row = db.execute('SELECT payload FROM outbox ORDER BY id DESC LIMIT 1').fetchone()
            self.assertIn('paused until', json.loads(row[0])['text'])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM outbox WHERE delivery_method='sendContact'").fetchone()[0], 2)
            self.assertEqual(float(self.s.setting(db, 'telegram_contact_pause_until')), deadline)

    def test_duplicate_contact_requests_are_coalesced(self):
        lead = self.get()
        with self.s.tx() as db:
            self.s.phone_contact(db, self.a, lead)
            with self.assertRaisesRegex(RuleError, 'already queued'):
                self.s.phone_contact(db, self.a, lead)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM outbox WHERE delivery_method='sendContact'").fetchone()[0], 1)

    def test_text_message_order_is_preserved_behind_held_contact(self):
        lead = self.get()
        with self.s.tx() as db:
            self.s.phone_contact(db, self.a, lead)
            db.execute('UPDATE outbox SET next_try=?,attempts=1', (time.time()+83107,))
            self.s.send(db, 101, 'First')
            self.s.send(db, 101, 'Second')
        self.s = Store(self.path)
        self.bot = Bot(self.s, self.api, {100})
        self.bot.flush()
        self.bot.last_send.clear()
        self.bot.flush()
        self.assertEqual([p['text'] for p in self.api.sent], ['First', 'Second'])

    def test_after_cooldown_only_still_current_contact_can_be_delivered(self):
        lead = self.get()
        with self.s.tx() as db:
            self.s.phone_contact(db, self.a, lead)
            self.s.finish(db, self.a, lead['id'], lead['version'], 'no_answer')
            self.s.put(db, 'telegram_contact_pause_until', time.time()-1)
        with patch.object(self.api, 'call', wraps=self.api.call) as mocked:
            self.bot.flush()
            self.bot.last_send.clear()
            self.bot.flush()
        self.assertFalse(any(c.args[0] == 'sendContact' for c in mocked.call_args_list))
