import unittest
from unittest.mock import patch

from bot import ApiError
import test_bot as workflow


class StartupRetryTests(unittest.TestCase):
    setUp = workflow.WorkflowTests.setUp
    tearDown = workflow.WorkflowTests.tearDown

    def test_transport_failures_recover_with_bounded_backoff(self):
        errors=[ApiError(reason='getWebhookInfo/TimeoutError') for _ in range(7)]
        with patch.object(self.api,'call',side_effect=errors+[{'url':''}]) as call, patch('bot.time.sleep') as sleep:
            self.assertEqual(self.bot.startup_check('getWebhookInfo'),{'url':''})
            self.assertEqual([c.args[0] for c in sleep.call_args_list],[2,4,8,16,30,30,30])
            self.assertEqual(call.call_count,8)
        with self.s.read() as db:self.assertIsNone(self.s.setting(db,'receive_offset'))

    def test_server_failure_and_retry_after_then_success(self):
        with patch.object(self.api,'call',side_effect=[ApiError(503),ApiError(429,120),{'username':'test_bot'}]), patch('bot.time.sleep') as sleep:
            self.assertEqual(self.bot.startup_check('getMe'),{'username':'test_bot'})
            self.assertEqual([c.args[0] for c in sleep.call_args_list],[2,120])

    def test_bad_credentials_stop_without_retries_or_token_text(self):
        with patch.object(self.api,'call',side_effect=ApiError(401,reason='SECRET')), patch('bot.time.sleep') as sleep:
            with self.assertRaises(SystemExit) as caught:self.bot.startup_check('getMe')
            self.assertIn('401',str(caught.exception))
            self.assertNotIn('SECRET',str(caught.exception))
            sleep.assert_not_called()

    def test_ctrl_c_during_retry_stops_before_workers(self):
        with patch.object(self.api,'call',side_effect=ApiError(reason='getWebhookInfo/TimeoutError')), patch('bot.time.sleep',side_effect=KeyboardInterrupt), patch('bot.threading.Thread') as thread:
            self.bot.run()
            thread.assert_not_called()
        with self.s.read() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM inbox').fetchone()[0],0)

    def test_existing_webhook_still_blocks_startup(self):
        with patch.object(self.api,'call',return_value={'url':'https://example.test/webhook'}) as call, patch('bot.threading.Thread') as thread:
            with self.assertRaisesRegex(SystemExit,'webhook configured'):self.bot.run()
            call.assert_called_once_with('getWebhookInfo')
            thread.assert_not_called()

    def test_identity_still_checked_after_temporary_startup_failure(self):
        responses=[ApiError(503),{'url':''},ApiError(reason='getMe/gaierror'),{'username':'wrong_bot'}]
        with patch.object(self.api,'call',side_effect=responses) as call, patch('bot.time.sleep'), patch.dict('os.environ',{'BOT_USERNAME':'expected_bot'}), patch('bot.threading.Thread') as thread:
            with self.assertRaisesRegex(SystemExit,'different bot'):self.bot.run()
            self.assertEqual([c.args[0] for c in call.call_args_list],['getWebhookInfo','getWebhookInfo','getMe','getMe'])
            thread.assert_not_called()
