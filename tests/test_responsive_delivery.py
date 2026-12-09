import json
import socket
import threading
import time
import unittest
import urllib.error
from unittest.mock import patch

from bot import ApiError, Telegram
import test_bot as workflow


class ResponsiveDeliveryTests(unittest.TestCase):
    setUp = workflow.WorkflowTests.setUp
    tearDown = workflow.WorkflowTests.tearDown
    message = workflow.WorkflowTests.message

    def start_sender(self):
        stop = threading.Event()
        thread = threading.Thread(target=self.bot.delivery_loop, args=(stop,))
        thread.start()
        def cleanup():
            stop.set()
            self.bot.delivery_wakeup.set()
            thread.join(5)
            self.assertFalse(thread.is_alive())
        self.addCleanup(cleanup)
        return stop, thread

    def test_membership_cache_expires_and_group_key_is_separate(self):
        now = [10]
        with patch('bot.time.monotonic', side_effect=lambda: now[0]), patch.object(self.api, 'call', return_value={'status':'member'}) as call:
            self.assertTrue(self.bot.membership(-1, 101))
            self.assertTrue(self.bot.membership(-1, 101))
            self.assertEqual(call.call_count, 1)
            self.bot.membership(-2, 101)
            self.assertEqual(call.call_count, 2)
            now[0] = 16
            call.return_value = {'status':'left'}
            self.assertFalse(self.bot.membership(-1, 101))
            self.assertEqual(call.call_count, 3)

    def test_membership_failure_is_not_cached(self):
        with patch.object(self.api, 'call', side_effect=[ApiError(), {'status':'member'}]) as call:
            with self.assertRaises(ApiError):
                self.bot.membership(-1, 101)
            self.assertTrue(self.bot.membership(-1, 101))
            self.assertEqual(call.call_count, 2)

    def test_revoked_approval_blocks_next_even_with_membership_cached(self):
        self.bot.membership(-100123, 101)
        with self.s.tx() as db:
            db.execute('UPDATE users SET approved=0 WHERE id=?', (self.a['id'],))
        self.bot.process(self.message(1, '/next'))
        with self.s.read() as db:
            self.assertIsNone(self.s.current(db, self.a))

    def test_distribution_eligibility_uses_fresh_checks(self):
        self.bot.membership(-100123, 101)
        with patch.object(self.api, 'call', return_value={'status': 'administrator'}) as call:
            self.assertEqual(self.bot.distribution_exclusion(-100123, 101), 'main-group admin/owner')
            self.assertEqual(call.call_count, 1)

    def test_stalled_group_does_not_block_next_or_no_answer_replies(self):
        blocked, release, next_reply, end_reply = [threading.Event() for _ in range(4)]
        original = self.api.call
        def api(method, **payload):
            if method == 'sendMessage':
                if payload['chat_id'] < 0:
                    blocked.set()
                    release.wait(5)
                elif 'CURRENT LEAD' in payload['text']:
                    next_reply.set()
                elif 'Saved: no answer' in payload['text']:
                    end_reply.set()
            return original(method, **payload)
        with self.s.tx() as db:
            self.s.send(db, -100123, 'Existing group log')
        with patch.object(self.api, 'call', side_effect=api):
            stop, thread = self.start_sender()
            try:
                self.assertTrue(blocked.wait(2))
                self.bot.process(self.message(1, '/next'))
                self.assertTrue(next_reply.wait(2), 'Private next reply blocked behind group')
                with self.s.read() as db:
                    lead = self.s.current(db, self.a)
                self.bot.process(self.message(2, callback=f"no_answer:{lead['id']}:{lead['version']}"))
                self.assertTrue(end_reply.wait(2), 'Private outcome reply blocked behind group')
                self.assertFalse(release.is_set())
            finally:
                release.set(); stop.set(); self.bot.delivery_wakeup.set(); thread.join(5)

    def test_slow_private_chat_does_not_block_another_caller(self):
        blocked, release, delivered = [threading.Event() for _ in range(3)]
        original = self.api.call
        def api(method, **payload):
            if method == 'sendMessage' and payload['chat_id'] == 101:
                blocked.set(); release.wait(5)
            elif method == 'sendMessage' and payload['chat_id'] == 102:
                delivered.set()
            return original(method, **payload)
        with self.s.tx() as db:
            self.s.send(db, 101, 'Slow')
        with patch.object(self.api, 'call', side_effect=api):
            stop, thread = self.start_sender()
            try:
                self.assertTrue(blocked.wait(2))
                with self.s.tx() as db:
                    self.s.send(db, 102, 'Fast')
                self.bot.delivery_wakeup.set()
                self.assertTrue(delivered.wait(2))
                self.assertFalse(release.is_set())
            finally:
                release.set(); stop.set(); self.bot.delivery_wakeup.set(); thread.join(5)

    def test_one_inflight_per_chat_preserves_order_without_duplicate_send(self):
        blocked, release, second = [threading.Event() for _ in range(3)]
        observed = []
        original = self.api.call
        def api(method, **payload):
            if method == 'sendMessage':
                observed.append(payload['text'])
                if payload['text'] == 'First':
                    blocked.set(); release.wait(5)
                else:
                    second.set()
            return original(method, **payload)
        with self.s.tx() as db:
            self.s.send(db, 101, 'First')
            self.s.send(db, 101, 'Second')
        with patch.object(self.api, 'call', side_effect=api):
            stop, thread = self.start_sender()
            try:
                self.assertTrue(blocked.wait(2))
                self.assertFalse(second.wait(0.2))
                release.set()
                self.assertTrue(second.wait(2))
                self.assertEqual(observed, ['First', 'Second'])
            finally:
                release.set(); stop.set(); self.bot.delivery_wakeup.set(); thread.join(5)

    def test_delivery_runs_while_polling_is_waiting(self):
        polling, release, delivered = [threading.Event() for _ in range(3)]
        original = self.api.call
        def api(method, **payload):
            if method == 'getWebhookInfo':
                return {}
            if method == 'getMe':
                return {'id': 999, 'username': 'test_bot', 'is_bot': True}
            if method == 'getUpdates':
                polling.set(); release.wait(5)
                raise KeyboardInterrupt()
            if method == 'sendMessage':
                delivered.set()
            return original(method, **payload)
        with patch.object(self.api, 'call', side_effect=api):
            thread = threading.Thread(target=self.bot.run)
            thread.start()
            try:
                self.assertTrue(polling.wait(2))
                with self.s.tx() as db:
                    self.s.send(db, 101, 'Reply while polling waits')
                self.bot.delivery_wakeup.set()
                self.assertTrue(delivered.wait(2))
            finally:
                release.set(); thread.join(5)
                self.assertFalse(thread.is_alive())

    def test_429_retains_message_and_sets_global_delivery_pause(self):
        with self.s.tx() as db:
            self.s.send(db, 101, 'Retry later')
        with patch.object(self.api, 'call', side_effect=ApiError(429, retry_after=10)):
            self.bot.flush()
        self.assertGreater(self.bot.delivery_pause_until, time.monotonic() + 8)
        with self.s.read() as db:
            row = db.execute('SELECT * FROM outbox').fetchone()
            self.assertIsNone(row['sent'])
            self.assertEqual(row['dead'], 0)
            self.assertGreater(row['next_try'], time.time() + 8)


class TransportDiagnosticsTests(unittest.TestCase):
    def test_short_timeouts_and_safe_connection_error_details(self):
        api = Telegram('123:never-log-this-token')
        for method, seconds in [('sendMessage', 8), ('getUpdates', 8), ('answerCallbackQuery', 3)]:
            with self.subTest(method=method), patch('urllib.request.urlopen', side_effect=urllib.error.URLError(socket.timeout('secret URL'))) as open_url:
                with self.assertRaises(ApiError) as caught:
                    api.call(method)
                self.assertEqual(open_url.call_args.kwargs['timeout'], seconds)
                self.assertEqual(caught.exception.reason, f'{method}/TimeoutError')
                self.assertNotIn('secret', str(caught.exception))
                self.assertNotIn('never-log', caught.exception.reason)

    def test_dns_error_is_identified_without_exception_message(self):
        with patch('urllib.request.urlopen', side_effect=urllib.error.URLError(socket.gaierror('private address'))):
            with self.assertRaises(ApiError) as caught:
                Telegram('123:hidden').call('getChatMember')
        self.assertEqual(caught.exception.reason, 'getChatMember/gaierror')
