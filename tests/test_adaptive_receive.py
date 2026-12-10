import time
import unittest
from unittest.mock import patch

from bot import ApiError, Bot
from store import Store
import test_bot as workflow


class AdaptiveReceiveTests(unittest.TestCase):
    setUp = workflow.WorkflowTests.setUp
    tearDown = workflow.WorkflowTests.tearDown
    message = workflow.WorkflowTests.message

    def test_timeout_retries_same_offset_and_saves_batch_before_advancing(self):
        batch=[self.message(20,'/next')]
        error=ApiError(reason='getUpdates/TimeoutError')
        with patch.object(self.api,'call',side_effect=[error,batch]) as call:
            updates,immediate=self.bot.receive_batch(20)
            self.assertTrue(immediate)
            self.assertEqual([c.kwargs['timeout'] for c in call.call_args_list],[2,0])
            self.assertEqual([c.kwargs['offset'] for c in call.call_args_list],[20,20])
        with self.s.read() as db:
            self.assertIsNone(self.s.setting(db,'receive_offset'))
        self.bot.receive_updates(updates)
        with self.s.read() as db:
            self.assertEqual(self.s.setting(db,'receive_offset'),'21')
            self.assertEqual(db.execute('SELECT id FROM inbox').fetchone()[0],20)

    def test_fallback_survives_restart_and_expires_back_to_waiting(self):
        with self.s.tx() as db:self.s.put(db,'receive_short_until',time.time()+300)
        restored=Bot(Store(self.path),self.api,{100})
        with patch.object(self.api,'call',return_value=[]) as call:
            self.assertEqual(restored.receive_batch(42),([],True))
            self.assertEqual(call.call_args.kwargs['timeout'],0)
            with self.s.tx() as db:self.s.put(db,'receive_short_until',time.time()-1)
            self.assertEqual(restored.receive_batch(42),([],False))
            self.assertEqual(call.call_args.kwargs['timeout'],2)

    def test_immediate_failure_has_no_tight_retry_loop_or_offset_change(self):
        with self.s.tx() as db:self.s.put(db,'receive_short_until',time.time()+300)
        with patch.object(self.api,'call',side_effect=ApiError(reason='getUpdates/TimeoutError')) as call:
            with self.assertRaises(ApiError):self.bot.receive_batch(17)
            self.assertEqual(call.call_count,1)
        with self.s.read() as db:self.assertIsNone(self.s.setting(db,'receive_offset'))

    def test_non_timeout_failure_does_not_enable_fallback(self):
        for error in [ApiError(409),ApiError(429,120),ApiError(reason='getUpdates/SSLCertVerificationError')]:
            with patch.object(self.api,'call',side_effect=error) as call:
                with self.assertRaises(ApiError):self.bot.receive_batch(19)
                self.assertEqual(call.call_count,1)
            with self.s.read() as db:self.assertIsNone(self.s.setting(db,'receive_short_until'))

    def test_both_modes_fail_without_advancing_saved_offset(self):
        with self.s.tx() as db:self.s.put(db,'receive_offset',55)
        with patch.object(self.api,'call',side_effect=[ApiError(reason='getUpdates/TimeoutError'),ApiError(503)]):
            with self.assertRaises(ApiError):self.bot.receive_batch(55)
        with self.s.read() as db:
            self.assertEqual(self.s.setting(db,'receive_offset'),'55')
            self.assertEqual(db.execute('SELECT count(*) FROM inbox').fetchone()[0],0)

    def test_empty_immediate_poll_is_paced_and_ctrl_c_exits_cleanly(self):
        with patch.object(self.bot,'receive_batch',return_value=([],True)), patch('bot.time.sleep',side_effect=KeyboardInterrupt) as sleep:
            self.bot.poll_updates()
            sleep.assert_called_once_with(1)

    def test_full_immediate_batch_is_also_paced_after_durable_save(self):
        batch=[self.message(i,'/current') for i in range(1,51)]
        with patch.object(self.bot,'receive_batch',return_value=(batch,True)), patch('bot.time.sleep',side_effect=KeyboardInterrupt) as sleep:
            self.bot.poll_updates()
            sleep.assert_called_once_with(1)
        with self.s.read() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM inbox').fetchone()[0],50)
            self.assertEqual(self.s.setting(db,'receive_offset'),'51')

    def test_server_retry_after_not_capped_and_ctrl_c_stops_retry_sleep(self):
        with patch.object(self.bot,'receive_batch',side_effect=ApiError(429,120)), patch('bot.time.sleep',side_effect=KeyboardInterrupt) as sleep:
            self.bot.poll_updates()
            sleep.assert_called_once_with(120)
