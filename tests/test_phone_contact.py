import json
import unittest
from unittest.mock import patch

from bot import ApiError
from store import RuleError
import test_bot as workflow


class PhoneContactTests(unittest.TestCase):
    setUp = workflow.WorkflowTests.setUp
    tearDown = workflow.WorkflowTests.tearDown
    get = workflow.WorkflowTests.get
    message = workflow.WorkflowTests.message

    def contact_rows(self):
        with self.s.read() as db:
            return [dict(r) for r in db.execute('SELECT * FROM outbox')
                    if json.loads(r['payload']).get('_method') == 'sendContact']

    def test_full_width_contact_button_preserves_actions(self):
        lead = self.get()
        with self.s.tx() as db:
            self.s.card(db, self.a, lead)
            row = db.execute('SELECT payload FROM outbox ORDER BY id DESC LIMIT 1').fetchone()
        payload = json.loads(row[0])
        rows = payload['reply_markup']['inline_keyboard']
        self.assertEqual(rows[0], [{'text':'📞 Phone contact','callback_data':f"phone:{lead['id']}:{lead['version']}:0"}])
        self.assertIn('✅ Answered', [b['text'] for r in rows for b in r])
        self.assertIn('📵 No answer', [b['text'] for r in rows for b in r])

    def test_australian_digits_names_and_owner_are_preserved(self):
        lead = self.get()
        with self.s.tx() as db:
            db.execute('UPDATE leads SET phones=?,first_name=?,last_name=? WHERE id=?',
                       (json.dumps(['+61412345678','+61298765432']), 'Test', 'Person',lead['id']))
            lead = self.s.current(db, self.a)
            before = dict(lead)
            self.s.phone_contact(db, self.a, lead, 1)
            self.assertEqual(dict(self.s.current(db, self.a)), before)
        row, = self.contact_rows()
        payload = json.loads(row['payload'])
        self.assertEqual(payload, {'_method':'sendContact','phone_number':'+61298765432','first_name':'Test','last_name':'Person'})
        self.assertEqual(row['chat_id'],101)
        self.assertEqual(row['guard_lead'],lead['id'])
        self.assertEqual(row['guard_version'],lead['version'])

    def test_phone_command_and_button_use_owned_current_lead(self):
        lead = self.get()
        self.bot.process(self.message(1, '/phone'))
        self.bot.process(self.message(2, callback=f"phone:{lead['id']}:{lead['version']}:0"))
        self.assertEqual(len(self.contact_rows()),1)
        self.bot.process(self.message(3, callback=f"phone:{lead['id']}:{lead['version']}:0",uid=102))
        self.assertEqual(len(self.contact_rows()),1)

    def test_missing_lead_revocation_and_bad_index_send_no_contact(self):
        self.bot.process(self.message(1,'/phone'))
        lead = self.get()
        with self.s.tx() as db:
            for index in (-1,99):
                with self.assertRaises(RuleError):
                    self.s.phone_contact(db,self.a,lead,index)
            db.execute('UPDATE users SET approved=0 WHERE id=?',(self.a['id'],))
        self.bot.process(self.message(2,'/phone'))
        self.assertEqual(self.contact_rows(),[])

    def test_flush_dispatches_contact_without_internal_metadata(self):
        lead = self.get()
        with self.s.tx() as db:
            self.s.phone_contact(db,self.a,lead)
        with patch.object(self.api,'call',return_value={'status':'member'}) as call:
            self.bot.flush()
        calls = [c for c in call.call_args_list if c.args[0]=='sendContact']
        self.assertEqual(len(calls),1)
        self.assertNotIn('_method',calls[0].kwargs)
        self.assertNotIn('text',calls[0].kwargs)
        self.assertEqual(calls[0].kwargs['chat_id'],101)
        with self.s.read() as db:
            self.assertIsNotNone(db.execute('SELECT sent FROM outbox').fetchone()[0])

    def test_stale_contact_is_not_delivered_after_outcome(self):
        lead = self.get()
        with self.s.tx() as db:
            self.s.phone_contact(db,self.a,lead)
            self.s.finish(db,self.a,lead['id'],lead['version'],'no_answer')
        with patch.object(self.api,'call',return_value={'status':'member'}) as call:
            self.bot.flush()
            self.bot.last_send.clear()
            self.bot.flush()
        self.assertFalse(any(c.args[0]=='sendContact' for c in call.call_args_list))
        self.assertEqual(self.contact_rows()[0]['dead'],2)

    def test_failed_contact_remains_pending_for_retry(self):
        lead = self.get()
        with self.s.tx() as db:
            self.s.phone_contact(db,self.a,lead)
        def api(method,**kw):
            if method=='getChatMember':return {'status':'member'}
            raise ApiError(503)
        with patch.object(self.api,'call',side_effect=api):self.bot.flush()
        row, = self.contact_rows()
        self.assertIsNone(row['sent'])
        self.assertEqual(row['attempts'],1)
        self.assertEqual(row['dead'],0)

    def test_duplicate_update_queues_contact_once(self):
        self.get()
        update=self.message(1,'/phone')
        self.bot.process(update);self.bot.process(update)
        self.assertEqual(len(self.contact_rows()),1)
