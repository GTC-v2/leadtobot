import concurrent.futures
import json
import unittest
from unittest.mock import patch

from bot import Bot
from store import Store, RuleError
import test_bot as workflow_tests


class SeniorTransferTests(unittest.TestCase):
    setUp = workflow_tests.WorkflowTests.setUp
    tearDown = workflow_tests.WorkflowTests.tearDown
    get = workflow_tests.WorkflowTests.get
    message = workflow_tests.WorkflowTests.message

    def running(self):
        lead = self.get()
        with self.s.tx() as db:
            return self.s.start_call(db, self.a, lead['id'], lead['version'], now=1000)

    def test_mobile_actions_each_have_full_row_only_after_answered(self):
        lead = self.get()
        with self.s.tx() as db:
            self.s.card(db, self.a, lead)
            before = json.loads(db.execute('SELECT payload FROM outbox ORDER BY id DESC LIMIT 1').fetchone()[0])
            self.assertNotIn('Transfer to senior', json.dumps(before))
            running = self.s.start_call(db, self.a, lead['id'], lead['version'], now=1000)
            self.s.card(db, self.a, running)
            payload = json.loads(db.execute('SELECT payload FROM outbox ORDER BY id DESC LIMIT 1').fetchone()[0])
        rows = payload['reply_markup']['inline_keyboard']
        self.assertEqual([row[0]['text'] for row in rows],
                         ['📞 Phone contact', '✅ End call', '🤝 Transfer to senior', '📝 Add notes', '⏰ End & callback', '🚫 End & do not contact'])
        self.assertTrue(all(len(row) == 1 for row in rows))

    def test_transfer_timer_survives_restart_group_log_and_notes_then_next(self):
        running = self.running()
        self.s = Store(self.path)
        with self.s.tx() as db:
            self.s.finish(db, self.a, running['id'], running['version'], 'transferred', now=1135)
            self.s.note(db, self.a, 'Senior is handling the follow-up.')
            lead = db.execute('SELECT * FROM leads WHERE id=?', (running['id'],)).fetchone()
            event = db.execute("SELECT * FROM events WHERE kind='transferred'").fetchone()
            self.assertEqual((lead['status'], lead['owner'], lead['last_call_seconds'], lead['call_started']), ('transferred', self.a['id'], 135, None))
            self.assertEqual(event['duration_seconds'], 135)
            group = '\n'.join(json.loads(r[0])['text'] for r in db.execute('SELECT payload FROM outbox WHERE chat_id=-100123'))
            self.assertIn('Alice (USER-2) transferred to a senior · 2 minutes 15 seconds before transfer', group)
            self.assertIn('Senior is handling the follow-up.', group)
            self.assertNotIn('Example 1', group)
            next_lead = self.s.next(db, self.a)
            self.assertNotEqual(next_lead['id'], lead['id'])
            self.assertEqual(next_lead['owner'], self.a['id'])

    def test_transfer_requires_started_timer_owner_and_approval(self):
        lead = self.get()
        with self.s.tx() as db:
            with self.assertRaisesRegex(RuleError, 'Tap Answered'):
                self.s.finish(db, self.a, lead['id'], lead['version'], 'transferred')
        running = self.running()
        with self.s.tx() as db:
            with self.assertRaises(RuleError):
                self.s.finish(db, self.b, running['id'], running['version'], 'transferred')
            db.execute('UPDATE users SET approved=0 WHERE id=?', (self.a['id'],))
            with self.assertRaises(RuleError):
                self.s.finish(db, self.a, running['id'], running['version'], 'transferred')
            self.assertEqual(self.s.current(db, self.a)['call_started'], 1000)

    def test_transfer_button_duplicate_update_and_stale_end_do_not_double_log(self):
        running = self.running()
        update = self.message(50, callback=f"transfer:{running['id']}:{running['version']}")
        with patch('store.time.time', return_value=1030):
            self.bot.process(update)
            self.bot.process(update)
            self.bot.process(self.message(51, callback=f"end:{running['id']}:{running['version']}"))
        with self.s.read() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM events WHERE kind='transferred'").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM events WHERE kind='answered'").fetchone()[0], 0)
            self.assertEqual(db.execute('SELECT last_call_seconds FROM leads WHERE id=?', (running['id'],)).fetchone()[0], 30)

    def test_end_and_transfer_race_produces_one_outcome(self):
        running = self.running()
        def finish(status):
            try:
                with self.s.tx() as db:
                    self.s.finish(db, self.a, running['id'], running['version'], status, now=1020)
                return True
            except RuleError:
                return False
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(finish, ['answered', 'transferred']))
        self.assertEqual(sum(results), 1)
        with self.s.read() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM events WHERE kind IN ('answered','transferred')").fetchone()[0], 1)

    def test_undo_transfer_preserves_notes_and_duration_history(self):
        running = self.running()
        with self.s.tx() as db:
            self.s.finish(db, self.a, running['id'], running['version'], 'transferred', now=1060)
            self.s.note(db, self.a, 'Transfer note retained')
            reopened = self.s.undo(db, self.a)
            self.assertEqual(reopened['status'], 'active')
            self.assertIsNone(reopened['call_started'])
            self.assertIsNone(reopened['last_call_seconds'])
            self.assertEqual(db.execute("SELECT duration_seconds FROM events WHERE kind='transferred'").fetchone()[0], 60)
            self.assertEqual(db.execute("SELECT detail FROM events WHERE kind='note'").fetchone()[0], 'Transfer note retained')
            with self.assertRaises(RuleError):
                self.s.finish(db, self.a, running['id'], running['version'], 'transferred')


if __name__ == '__main__':
    unittest.main()
