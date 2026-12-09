import json
import unittest

from bot import SHIFT_HEADING
import test_bot as workflow_tests


class MobileWelcomeTests(unittest.TestCase):
    setUp = workflow_tests.WorkflowTests.setUp
    tearDown = workflow_tests.WorkflowTests.tearDown
    message = workflow_tests.WorkflowTests.message
    get = workflow_tests.WorkflowTests.get

    def payloads(self, uid=101):
        with self.s.read() as db:
            return [json.loads(r[0]) for r in db.execute('SELECT payload FROM outbox WHERE chat_id=? ORDER BY id', (uid,))]

    def test_approved_welcome_has_real_bold_heading_brand_and_help(self):
        self.bot.process(self.message(1, '/start'))
        payload = self.payloads()[-1]
        self.assertTrue(payload['text'].startswith(SHIFT_HEADING))
        self.assertIn(f'Welcome to {self.bot.display_name}.', payload['text'])
        self.assertIn('Your account: Test User (USER-2)\nApproved.', payload['text'])
        self.assertIn('/help', payload['text'])
        self.assertEqual(payload['entities'], [{'type': 'bold', 'offset': 0,
            'length': len(SHIFT_HEADING.encode('utf-16-le')) // 2}])
        self.assertNotIn('parse_mode', payload)

    def test_pending_welcome_keeps_approval_gate_and_no_shift_buttons(self):
        self.bot.process(self.message(1, '/start', uid=999))
        payload = self.payloads(999)[-1]
        self.assertIn(f'Welcome to {self.bot.display_name}.', payload['text'])
        self.assertIn('Awaiting admin approval', payload['text'])
        self.assertNotIn(SHIFT_HEADING, payload['text'])
        self.assertNotIn('reply_markup', payload)
        self.bot.process(self.message(2, '/next', uid=999))
        with self.s.read() as db:
            user = db.execute('SELECT * FROM users WHERE telegram_id=999').fetchone()
            self.assertIsNone(self.s.current(db, user))

    def test_distribution_and_queue_hide_counts_but_admin_still_sees_them(self):
        with self.s.tx() as db:
            self.s.import_rows(db, [(1, 'Synthetic extra', ['+12025550195'], '')])
        self.bot.process(self.message(1, '/distribute', uid=100))
        self.bot.process(self.message(2, '/queue'))
        self.bot.process(self.message(3, '/queues', uid=100))
        caller = '\n'.join(p['text'] for p in self.payloads())
        self.assertIn(SHIFT_HEADING, caller)
        for forbidden in ('new leads reserved', 'Ready:', 'Total owned', 'ready 21', '21'):
            self.assertNotIn(forbidden, caller)
        self.assertIn('entities', self.payloads()[0])
        admin = '\n'.join(p['text'] for p in self.payloads(100))
        self.assertIn('Alice (USER-2): +1', admin)
        self.assertIn('Ready: 21', admin)

    def test_long_mobile_buttons_have_own_rows_and_keep_callback_actions(self):
        lead = self.get()
        with self.s.tx() as db:
            self.s.card(db, self.a, lead)
            running = self.s.start_call(db, self.a, lead['id'], lead['version'], now=100)
            self.s.card(db, self.a, running)
        cards = [p for p in self.payloads() if 'reply_markup' in p]
        before, during = [p['reply_markup']['inline_keyboard'] for p in cards]
        for rows, actions in ((before, {'invalid', 'dnc'}), (during, {'callback', 'dnc'})):
            for action in actions:
                matches = [row for row in rows if any(b['callback_data'].startswith(action + ':') for b in row)]
                self.assertEqual(len(matches), 1)
                self.assertEqual(len(matches[0]), 1)
        self.assertEqual({b['callback_data'].split(':')[0] for row in before for b in row},
                         {'phone', 'answered', 'no_answer', 'callback', 'invalid', 'note', 'dnc', 'back', 'callbacks'})
        self.assertEqual({b['callback_data'].split(':')[0] for row in during for b in row},
                         {'phone', 'end', 'transfer', 'note', 'callback', 'dnc'})


if __name__ == '__main__':
    unittest.main()
