import json
import threading
import time
import unittest
from unittest.mock import patch
from bot import ApiError
from store import Store
import test_bot as workflow


class ReliabilityTests(unittest.TestCase):
    setUp = workflow.WorkflowTests.setUp
    tearDown = workflow.WorkflowTests.tearDown
    message = workflow.WorkflowTests.message
    get = workflow.WorkflowTests.get

    def test_next_and_current_keep_contacts_on_request(self):
        self.bot.process(self.message(1, '/next'))
        with self.s.read() as db:
            before = dict(self.s.current(db, self.a))
            payloads = [json.loads(r[0]) for r in db.execute('SELECT payload FROM outbox WHERE chat_id=101 ORDER BY id')]
        self.assertEqual(len(payloads), 1)
        self.assertNotIn('_method', payloads[0])
        self.assertIn('CURRENT LEAD', payloads[0]['text'])
        self.assertIn(json.loads(before['phones'])[0], payloads[0]['text'])
        self.bot.process(self.message(2, '/current'))
        with self.s.read() as db:
            self.assertEqual(dict(self.s.current(db, self.a)), before)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM outbox WHERE chat_id<0 AND payload LIKE '%sendContact%'").fetchone()[0], 0)

    def test_membership_hold_does_not_block_welcome_and_rejoin_releases_it(self):
        lead = self.get()
        with self.s.tx() as db:
            self.s.phone_contact(db, self.a, lead)
        self.api.member = False
        self.bot.flush()
        self.bot.process(self.message(1, '/start'))
        rows, _ = self.bot.outbox_rows()
        self.assertEqual(len(rows), 1)
        self.assertIn('Welcome', json.loads(rows[0]['payload'])['text'])
        self.api.member = True
        self.bot.membership_cache.clear()
        self.bot.process(self.message(2, '/current'))
        with self.s.read() as db:
            row = db.execute('SELECT * FROM outbox ORDER BY id LIMIT 1').fetchone()
            self.assertEqual(row['membership_hold'], 0)
            self.assertEqual(row['next_try'], 0)
            self.assertEqual(self.s.current(db, self.a)['id'], lead['id'])

    def test_rejoin_clears_legacy_hold_but_not_network_retry(self):
        lead = self.get()
        future = time.time() + 300
        with self.s.tx() as db:
            for attempts in (0, 2):
                self.s.send(db, self.a['telegram_id'], 'Example guarded message', guard_user=self.a['id'])
                db.execute('UPDATE outbox SET next_try=?,attempts=? WHERE id=last_insert_rowid()', (future, attempts))
        self.bot.process(self.message(1, '/current'))
        with self.s.read() as db:
            rows = db.execute('SELECT * FROM outbox ORDER BY id LIMIT 2').fetchall()
        self.assertEqual(rows[0]['next_try'], 0)
        self.assertEqual(rows[1]['next_try'], future)

    def test_slow_acknowledgement_cannot_block_saved_outcome(self):
        lead = self.get()
        entered, release, stop = threading.Event(), threading.Event(), threading.Event()
        original = self.api.call
        def call(method, **kw):
            if method == 'answerCallbackQuery':
                entered.set()
                release.wait(4)
            return original(method, **kw)
        update = self.message(1, callback=f"no_answer:{lead['id']}:{lead['version']}")
        with patch.object(self.api, 'call', side_effect=call):
            ack = threading.Thread(target=self.bot.acknowledge_loop, args=(stop,))
            callers = threading.Thread(target=self.bot.request_loop, args=(stop,))
            ack.start()
            callers.start()
            try:
                self.bot.receive_updates([update])
                self.assertTrue(entered.wait(2))
                deadline = time.monotonic() + 2
                while time.monotonic() < deadline:
                    with self.s.read() as db:
                        status = db.execute('SELECT status FROM leads WHERE id=?', (lead['id'],)).fetchone()[0]
                    if status == 'no_answer':
                        break
                    time.sleep(.02)
                self.assertEqual(status, 'no_answer')
                self.assertFalse(release.is_set())
            finally:
                release.set()
                stop.set()
                self.bot.request_wakeup.set()
                ack.join(5)
                callers.join(5)
                self.assertFalse(ack.is_alive())
                self.assertFalse(callers.is_alive())

    def test_full_ack_queue_never_discards_actions(self):
        for i in range(256):
            self.bot.ack_queue.put_nowait(str(i))
        self.bot.receive_updates([self.message(1, callback='next')])
        with self.s.read() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM inbox').fetchone()[0], 1)

    def test_supervisor_recovers_without_logging_exception_secrets(self):
        stop, calls = threading.Event(), []
        def service(event):
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError('https://api.telegram.org/botSECRET')
            event.set()
        with self.assertLogs('leadbot', level='ERROR') as logs:
            self.bot.supervise(stop, service)
        self.assertEqual(len(calls), 2)
        self.assertNotIn('SECRET', ' '.join(logs.output))
        self.assertIn('restarting', ' '.join(logs.output))

    def test_polling_unexpected_error_recovers_and_conflict_stops_cleanly(self):
        with patch.object(self.api, 'call', side_effect=[RuntimeError('SECRET'), ApiError(409)]), patch('bot.time.sleep'), self.assertLogs('leadbot', level='ERROR') as logs:
            self.bot.poll_updates()
        self.assertNotIn('SECRET', ' '.join(logs.output))
        self.assertIn('Polling conflict', ' '.join(logs.output))

    def test_additive_migration_preserves_all_business_and_pending_state(self):
        lead = self.get()
        with self.s.tx() as db:
            self.s.phone_contact(db, self.a, lead)
            self.s.finish(db, self.a, lead['id'], lead['version'], 'callback', '1')
            self.s.note(db, self.a, 'Keep these existing call notes')
            other = self.s.next(db, self.b)
            db.execute('UPDATE leads SET call_started=? WHERE id=?', (time.time(), other['id']))
        self.bot.receive_updates([self.message(20, '/current')])
        tables = ['users', 'leads', 'events', 'settings', 'updates', 'inbox', 'outbox', 'phone_index']
        with self.s.read() as db:
            before = {t: [dict(r) for r in db.execute('SELECT * FROM ' + t)] for t in tables}
            db.execute('ALTER TABLE outbox DROP COLUMN membership_hold')
        Store(self.path)
        with self.s.read() as db:
            after = {t: [dict(r) for r in db.execute('SELECT * FROM ' + t)] for t in tables}
        self.assertEqual(before, after)

    def test_run_starts_and_stops_all_background_services(self):
        entered = set()
        def service(stop):
            entered.add(threading.current_thread().name)
            stop.wait(2)
        def poll():
            deadline = time.monotonic() + 2
            while len(entered) < 4 and time.monotonic() < deadline:
                time.sleep(.01)
        def api(method, **kwargs):
            return {'username': 'test_bot'} if method == 'getMe' else {}
        with patch.object(self.api, 'call', side_effect=api), patch.object(self.bot, 'delivery_loop', side_effect=service), patch.object(self.bot, 'request_loop', side_effect=service), patch.object(self.bot, 'acknowledge_loop', side_effect=service), patch.object(self.bot, 'poll_updates', side_effect=poll):
            self.bot.run()
        self.assertEqual(len(entered), 4)
        self.assertFalse(any(t.name in entered for t in threading.enumerate()))
