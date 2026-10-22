import json
import unittest
from unittest.mock import patch

import test_bot as workflow_tests
from bot import Bot
from store import RuleError, Store, duration_text


class CompactCallTests(unittest.TestCase):
    # Reuse fixture helpers without inheriting/re-running the workflow suite.
    setUp = workflow_tests.WorkflowTests.setUp
    tearDown = workflow_tests.WorkflowTests.tearDown
    get = workflow_tests.WorkflowTests.get
    finish = workflow_tests.WorkflowTests.finish
    message = workflow_tests.WorkflowTests.message

    def group_messages(self):
        with self.s.read() as db:
            return [json.loads(r[0])['text'] for r in db.execute('SELECT payload FROM outbox WHERE chat_id=-100123 ORDER BY id')]

    def start(self, first, now=1000):
        with self.s.tx() as db:
            return self.s.start_call(db, self.a, first['id'], first['version'], now)

    def test_assignments_are_private_and_status_is_short(self):
        first = self.get()
        self.assertEqual(self.group_messages(), [])
        self.finish(first, 'no_answer')
        messages = self.group_messages()
        self.assertEqual(len(messages), 1)
        self.assertIn('Alice · TEAM-071 called — no answer', messages[0])
        self.assertNotIn('\n', messages[0])
        self.assertNotIn('Example 1', messages[0])
        self.assertNotIn('+1202555', messages[0])

    def test_call_timer_persists_and_ends_once_with_duration(self):
        running = self.start(self.get())
        self.s = Store(self.path)
        with self.s.tx() as db:
            self.assertEqual(self.s.current(db, self.a)['call_started'], 1000)
            self.s.finish(db, self.a, running['id'], running['version'], 'answered', now=1135)
        with self.s.read() as db:
            lead = db.execute('SELECT * FROM leads WHERE id=?', (running['id'],)).fetchone()
            event = db.execute("SELECT * FROM events WHERE kind='answered'").fetchone()
        self.assertEqual(lead['last_call_seconds'], 135)
        self.assertEqual(event['duration_seconds'], 135)
        self.assertIsNone(lead['call_started'])
        self.assertIn('2 minutes 15 seconds', self.group_messages()[-1])
        with self.s.tx() as db:
            with self.assertRaises(RuleError):
                self.s.finish(db, self.a, running['id'], running['version'], 'answered', now=1200)

    def test_duplicate_start_cannot_reset_timer(self):
        first = self.get()
        running = self.start(first)
        with self.s.tx() as db:
            with self.assertRaises(RuleError):
                self.s.start_call(db, self.a, first['id'], first['version'], now=1100)
            with self.assertRaises(RuleError):
                self.s.start_call(db, self.a, running['id'], running['version'], now=1100)
            self.assertEqual(self.s.current(db, self.a)['call_started'], 1000)

    def test_next_cannot_release_running_call(self):
        running = self.start(self.get())
        self.assertEqual(self.get()['id'], running['id'])
        self.assertEqual(len(self.group_messages()), 1)

    def test_callback_ends_timer_and_reserves_lead(self):
        running = self.start(self.get())
        with self.s.tx() as db:
            self.s.finish(db, self.a, running['id'], running['version'], 'callback', '1', now=1040)
            lead = db.execute('SELECT * FROM leads WHERE id=?', (running['id'],)).fetchone()
        self.assertEqual((lead['status'], lead['last_call_seconds'], lead['due']), ('callback', 40, 4640))
        self.assertIn('40 seconds', self.group_messages()[-1])
        self.assertIn('scheduled a callback', self.group_messages()[-1])

    def test_undo_clears_timer_but_retains_duration_history(self):
        running = self.start(self.get())
        with self.s.tx() as db:
            self.s.finish(db, self.a, running['id'], running['version'], 'answered', now=1015)
            restored = self.s.undo(db, self.a)
            self.assertIsNone(restored['call_started'])
            self.assertIsNone(restored['last_call_seconds'])
            self.assertEqual(db.execute("SELECT duration_seconds FROM events WHERE kind='answered'").fetchone()[0], 15)

    def test_notes_shared_in_group_and_records_readable_by_owner_and_admin(self):
        running = self.start(self.get())
        with self.s.tx() as db:
            self.s.note(db, self.a, 'Full confidential note')
            self.bot.lead_details(db, self.a, str(running['id']))
            self.bot.lead_details(db, self.admin, str(running['id']))
            with self.assertRaises(RuleError):
                self.bot.lead_details(db, self.b, str(running['id']))
        self.assertIn('Full confidential note', '\n'.join(self.group_messages()))
        with self.s.read() as db:
            for uid in (self.a['telegram_id'], self.admin['telegram_id']):
                texts='\n'.join(json.loads(r[0])['text'] for r in db.execute('SELECT payload FROM outbox WHERE chat_id=?', (uid,)))
                self.assertIn('Full confidential note', texts)

    def test_revoked_user_cannot_end_running_call_or_read_details(self):
        running = self.start(self.get())
        with self.s.tx() as db:
            db.execute('UPDATE users SET approved=0 WHERE id=?', (self.a['id'],))
            with self.assertRaises(RuleError):
                self.s.finish(db, self.a, running['id'], running['version'], 'answered')
            with self.assertRaises(RuleError):
                self.bot.lead_details(db, self.a, str(running['id']))

    def test_ui_answered_and_end_flow_uses_manual_timing(self):
        lead = self.get()
        with patch('store.time.time', return_value=1000):
            self.bot.process(self.message(1, callback=f"answered:{lead['id']}:{lead['version']}"))
        with self.s.read() as db:
            active = self.s.current(db, self.a)
            self.assertEqual(active['status'], 'active')
            self.assertEqual(active['call_started'], 1000)
        with patch('store.time.time', return_value=1015):
            self.bot.process(self.message(2, callback=f"end:{active['id']}:{active['version']}"))
        self.assertIn('call ended · 15 seconds', self.group_messages()[-1])

    def test_admin_review_command_private_and_not_available_to_other_user(self):
        lead = self.get()
        self.bot.process(self.message(1, f"/lead {lead['id']}", uid=100))
        self.bot.process(self.message(2, f"/lead {lead['id']}", uid=102))
        with self.s.read() as db:
            admin='\n'.join(json.loads(r[0])['text'] for r in db.execute('SELECT payload FROM outbox WHERE chat_id=100'))
            other='\n'.join(json.loads(r[0])['text'] for r in db.execute('SELECT payload FROM outbox WHERE chat_id=102'))
        self.assertIn('PRIVATE LEAD RECORD', admin)
        self.assertNotIn('PRIVATE LEAD RECORD', other)

    def test_duration_format_and_negative_clock_clamp(self):
        self.assertEqual(duration_text(0), '0 seconds')
        self.assertEqual(duration_text(60), '1 minute')
        self.assertEqual(duration_text(3601), '1 hour 1 second')
        running = self.start(self.get())
        with self.s.tx() as db:
            self.s.finish(db, self.a, running['id'], running['version'], 'answered', now=900)
            self.assertEqual(db.execute('SELECT last_call_seconds FROM leads WHERE id=?', (running['id'],)).fetchone()[0], 0)
