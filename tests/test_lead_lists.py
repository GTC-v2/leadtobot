import concurrent.futures
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from bot import Bot, ApiError
from store import Store, RuleError
from test_bot import FakeTelegram


class LeadListTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.path=Path(self.temp.name)/'db.sqlite3';self.s=Store(self.path)
        self.api=FakeTelegram();self.bot=Bot(self.s,self.api,{100})
        with self.s.tx() as db:
            self.s.put(db,'group',-123)
            self.admin,_=self.s.register(db,{'id':100,'username':'boss'},True)
            self.users=[self.s.register(db,{'id':101+i,'username':f'caller{i}'},True)[0] for i in range(5)]
            self.pending,_=self.s.register(db,{'id':106,'username':'sixth'})
            self.a=self.s.get_or_create_list(db,'UK customers')
            self.b=self.s.get_or_create_list(db,'Australia customers')
            self.s.import_rows(db,[(i,'Sample',[f'+447700{i:06d}'],'') for i in range(605)],self.a['id'])
            self.s.import_rows(db,[(i,'Other',[f'+614000{i:05d}'],'') for i in range(60)],self.b['id'])
            self.s.select_list(db,str(self.a['id']))
            self.s.distribute(db,[u['id'] for u in self.users])

    def update(self,number,text='',uid=100,callback=None,document=None,caption=None):
        actor={'id':uid,'username':'boss' if uid==100 else 'sixth'}
        msg={'message_id':number,'chat':{'id':uid,'type':'private'},'from':actor,'text':text}
        if document:msg['document']=document
        if caption:msg['caption']=caption
        return {'update_id':number,'callback_query':{'id':str(number),'from':actor,'message':msg,'data':callback}} if callback else {'update_id':number,'message':msg}

    def counts(self,db,list_id):
        return dict(db.execute("SELECT owner,COUNT(*) FROM leads WHERE list_id=? AND status='queued' GROUP BY owner",(list_id,)))

    def test_five_to_six_preserves_active_leads_and_divides_600_ready(self):
        with self.s.tx() as db:
            active=[dict(self.s.next(db,u)) for u in self.users]
        self.bot.process(self.update(1,'/approve @sixth'))
        self.assertTrue(self.bot.auto_rebalance.once())
        with self.s.read() as db:
            self.assertEqual(sorted(self.counts(db,self.a['id']).values()),[100]*6)
            for lead in active:self.assertEqual(dict(db.execute('SELECT * FROM leads WHERE id=?',(lead['id'],)).fetchone()),lead)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM leads').fetchone()[0],665)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM phone_index').fetchone()[0],665)
        self.assertFalse(self.bot.auto_rebalance.once())

    def test_callback_notes_outcomes_and_opened_queue_lead_stay_owned(self):
        with self.s.tx() as db:
            live=[]
            for i,u in enumerate(self.users):
                lead=self.s.next(db,u)
                if i==0:self.s.start_call(db,u,lead['id'],lead['version'])
                if i==1:self.s.finish(db,u,lead['id'],lead['version'],'callback',1)
                if i==2:self.s.finish(db,u,lead['id'],lead['version'],'no_answer')
                if i==3:
                    db.execute("UPDATE leads SET status='queued' WHERE id=?",(lead['id'],))
                    db.execute('UPDATE users SET note_lead=? WHERE id=?',(lead['id'],u['id']))
                live.append(dict(db.execute('SELECT * FROM leads WHERE id=?',(lead['id'],)).fetchone()))
            events=[tuple(r) for r in db.execute("SELECT * FROM events WHERE kind!='queue_rebalanced'")]
        self.bot.process(self.update(1,'/approve @sixth'));self.bot.auto_rebalance.once()
        with self.s.read() as db:
            for lead in live:self.assertEqual(dict(db.execute('SELECT * FROM leads WHERE id=?',(lead['id'],)).fetchone()),lead)
            self.assertEqual(events,[tuple(r) for r in db.execute("SELECT * FROM events WHERE kind!='queue_rebalanced'")])

    def test_switch_preserves_current_then_pauses_old_callback_and_uses_new_list(self):
        u=self.users[0]
        with self.s.tx() as db:
            current=self.s.next(db,u)
            old_id=current['id']
        self.bot.process(self.update(1,f"/use {self.b['id']}"));self.bot.auto_rebalance.once()
        with self.s.tx() as db:
            self.assertEqual(self.s.next(db,u)['id'],old_id)
            self.s.finish(db,u,current['id'],current['version'],'callback',1)
            db.execute('UPDATE leads SET due=0 WHERE id=?',(old_id,))
            new_lead=self.s.next(db,u)
            self.assertEqual(new_lead['list_id'],self.b['id'])
            self.assertEqual(db.execute('SELECT status FROM leads WHERE id=?',(old_id,)).fetchone()[0],'callback')
            self.s.finish(db,u,new_lead['id'],new_lead['version'],'no_answer')
            self.s.select_list(db,str(self.a['id']))
            self.assertEqual(self.s.next(db,u)['id'],old_id)

    def test_switch_keeps_running_timer_transfer_and_notes(self):
        u=self.users[0]
        with self.s.tx() as db:
            lead=self.s.next(db,u)
            lead=dict(self.s.start_call(db,u,lead['id'],lead['version'],now=100))
            self.s.select_list(db,str(self.b['id']))
            self.s.distribute(db,[u['id']])
            self.assertEqual(dict(self.s.current(db,u)),lead)
            self.s.finish(db,u,lead['id'],lead['version'],'transferred',now=145)
            self.s.note(db,u,'Transfer notes after list switch')
            old=db.execute('SELECT * FROM leads WHERE id=?',(lead['id'],)).fetchone()
            self.assertEqual((old['status'],old['last_call_seconds'],old['owner']),('transferred',45,u['id']))
            self.assertEqual(self.s.next(db,u)['list_id'],self.b['id'])
            self.assertEqual(db.execute("SELECT detail FROM events WHERE lead_id=? AND kind='note'",(lead['id'],)).fetchone()[0],'Transfer notes after list switch')

    def test_queued_callback_reminder_retires_and_resumes_on_reselect(self):
        u=self.users[0]
        with self.s.tx() as db:
            lead=self.s.next(db,u)
            self.s.finish(db,u,lead['id'],lead['version'],'callback',1,now=0)
            self.s.due_callbacks(db,now=4000)
            reminder=db.execute("SELECT id FROM outbox WHERE guard_lead IS NOT NULL AND payload LIKE '%CALLBACK DUE%' ORDER BY id DESC").fetchone()[0]
            before=dict(db.execute('SELECT * FROM leads WHERE id=?',(lead['id'],)).fetchone())
            self.s.select_list(db,str(self.b['id']))
            self.assertEqual(db.execute('SELECT dead FROM outbox WHERE id=?',(reminder,)).fetchone()[0],2)
            self.s.due_callbacks(db,now=4000)
            self.assertEqual(db.execute("SELECT count(*) FROM outbox WHERE guard_lead IS NOT NULL AND payload LIKE '%CALLBACK DUE%' AND dead=0").fetchone()[0],0)
            after=dict(db.execute('SELECT * FROM leads WHERE id=?',(lead['id'],)).fetchone())
            before['notified']=0
            self.assertEqual(after,before)
            self.s.select_list(db,str(self.a['id']))
            self.s.due_callbacks(db,now=4000)
            self.assertEqual(db.execute("SELECT count(*) FROM outbox WHERE guard_lead IS NOT NULL AND payload LIKE '%CALLBACK DUE%' AND dead=0").fetchone()[0],1)
            self.assertEqual(self.s.next(db,u,now=4000)['id'],lead['id'])

    def test_empty_selected_list_never_falls_back_to_old_callback(self):
        u=self.users[0]
        with self.s.tx() as db:
            lead=self.s.next(db,u)
            self.s.finish(db,u,lead['id'],lead['version'],'callback',1,now=0)
            empty=self.s.get_or_create_list(db,'Empty')
            self.s.select_list(db,str(empty['id']))
            with self.assertRaisesRegex(RuleError,'queue is empty'):
                self.s.next(db,u,now=4000)
            with self.assertRaisesRegex(RuleError,'inactive list'):
                self.s.undo(db,u)
            self.assertEqual(db.execute('SELECT status FROM leads WHERE id=?',(lead['id'],)).fetchone()[0],'callback')
            self.bot.callbacks(db,u)
            text=json.loads(db.execute('SELECT payload FROM outbox ORDER BY id DESC LIMIT 1').fetchone()[0])['text']
            self.assertIn('Your callbacks: 0',text)
            self.assertIn('other lists are paused',text)

    def test_switch_during_callback_delivery_membership_check_blocks_reminder(self):
        u=self.users[0]
        self.bot.process(self.update(100,'/setpassword all synthetic-password'))
        self.bot.process(self.update(101,'/login synthetic-password',uid=u['telegram_id']))
        with self.s.tx() as db:
            lead=self.s.next(db,u)
            self.s.finish(db,u,lead['id'],lead['version'],'callback',1,now=0)
            self.s.due_callbacks(db,now=4000)
            row=dict(db.execute("SELECT * FROM outbox WHERE guard_lead IS NOT NULL AND payload LIKE '%CALLBACK DUE%' ORDER BY id DESC").fetchone())
        def membership(*args):
            with self.s.tx() as db:self.s.select_list(db,str(self.b['id']))
            return True
        with patch.object(self.bot,'membership',side_effect=membership):
            self.bot.deliver(row,-123)
        self.assertEqual(self.api.sent,[])

    def test_current_old_list_card_can_still_be_delivered(self):
        u=self.users[0]
        self.bot.process(self.update(100,'/setpassword all synthetic-password'))
        self.bot.process(self.update(101,'/login synthetic-password',uid=u['telegram_id']))
        with self.s.tx() as db:
            lead=self.s.next(db,u);self.s.card(db,u,lead)
            row=dict(db.execute('SELECT * FROM outbox ORDER BY id DESC LIMIT 1').fetchone())
            self.s.select_list(db,str(self.b['id']))
        self.bot.deliver(row,-123)
        self.assertEqual(len(self.api.sent),1)
        self.assertIn('CURRENT LEAD',self.api.sent[0]['text'])

    def test_ten_callers_finish_old_leads_and_get_unique_new_list_leads(self):
        with self.s.tx() as db:
            users=self.users+[self.s.register(db,{'id':200+i,'username':f'extra{i}'},True)[0] for i in range(5)]
            self.s.rebalance(db,[u['id'] for u in users],self.admin['id'])
            old=[dict(self.s.next(db,u)) for u in users]
            self.s.select_list(db,str(self.b['id']))
            self.s.rebalance(db,[u['id'] for u in users],self.admin['id'])
        gate=threading.Barrier(10,timeout=5)
        def finish_and_next(pair):
            u,lead=pair;gate.wait()
            with self.s.tx() as db:
                self.assertEqual(self.s.next(db,u)['id'],lead['id'])
                self.s.finish(db,u,lead['id'],lead['version'],'no_answer')
                next_lead=self.s.next(db,u)
                self.assertEqual(next_lead['list_id'],self.b['id'])
                return next_lead['id']
        with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
            ids=list(pool.map(finish_and_next,zip(users,old)))
        self.assertEqual(len(set(ids)),10)

    def test_rebalance_only_affects_active_list(self):
        self.bot.process(self.update(1,f"/use {self.b['id']}"));self.bot.auto_rebalance.once()
        with self.s.read() as db:other=[tuple(r) for r in db.execute('SELECT * FROM leads WHERE list_id=? ORDER BY id',(self.b['id'],))]
        self.bot.process(self.update(2,f"/use {self.a['id']}"));self.bot.process(self.update(3,'/approve @sixth'));self.bot.auto_rebalance.once()
        with self.s.read() as db:self.assertEqual(other,[tuple(r) for r in db.execute('SELECT * FROM leads WHERE list_id=? ORDER BY id',(self.b['id'],))])

    def test_global_duplicate_detection_and_named_upload(self):
        self.api.download_csv=lambda doc:b'business_name,phone\nOther,+447700000001\nNew,+447799000000\n'
        self.bot.process(self.update(1,document={'file_name':'new.csv'},caption='New customers'))
        with self.s.read() as db:
            new=db.execute("SELECT id FROM lead_lists WHERE name='New customers'").fetchone()[0]
            self.assertEqual(db.execute('SELECT COUNT(*) FROM leads WHERE list_id=?',(new,)).fetchone()[0],1)
            self.assertEqual(self.s.active_list(db)['id'],self.a['id'])
            self.assertEqual(db.execute('SELECT COUNT(*) FROM phone_index').fetchone()[0],666)
        self.api.download_csv=lambda doc:b'phone\n+447799000001\n'
        self.bot.process(self.update(2,document={'file_name':'another.csv'},caption='new customers'))
        with self.s.read() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM lead_lists WHERE name=? COLLATE NOCASE',('New customers',)).fetchone()[0],1)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM leads WHERE list_id=?',(new,)).fetchone()[0],2)

    def test_member_cannot_select_list(self):
        self.bot.process(self.update(1,f"/use {self.b['id']}",uid=106))
        with self.s.read() as db:self.assertEqual(self.s.active_list(db)['id'],self.a['id'])

    def test_approval_button_schedules_once_and_restart_recovers_job(self):
        self.bot.process(self.update(1,callback=f"approve:{self.pending['id']}"))
        with self.s.read() as db:revision=self.s.setting(db,'rebalance_requested')
        self.bot.process(self.update(2,'/approve @sixth'))
        with self.s.read() as db:self.assertEqual(self.s.setting(db,'rebalance_requested'),revision)
        self.bot=Bot(Store(self.path),self.api,{100})
        self.assertTrue(self.bot.auto_rebalance.once())
        with self.s.read() as db:self.assertEqual(len(self.counts(db,self.a['id'])),6)

    def test_membership_failure_leaves_every_queue_unchanged(self):
        self.bot.process(self.update(1,'/approve @sixth'))
        with self.s.read() as db:before=[tuple(r) for r in db.execute('SELECT * FROM leads ORDER BY id')]
        with patch.object(self.bot,'distribution_exclusion',side_effect=ApiError(503)):
            with self.assertRaises(ApiError):self.bot.auto_rebalance.once()
        with self.s.read() as db:self.assertEqual(before,[tuple(r) for r in db.execute('SELECT * FROM leads ORDER BY id')])
        self.assertTrue(self.bot.auto_rebalance.once())

    def test_retry_after_is_persisted_and_respected_after_restart(self):
        self.bot.process(self.update(1,'/approve @sixth'))
        stop=threading.Event()
        with patch.object(self.bot,'distribution_exclusion',side_effect=ApiError(429,120)), patch.object(stop,'wait',side_effect=lambda seconds:stop.set()):
            self.bot.auto_rebalance.loop(stop)
        self.bot=Bot(Store(self.path),self.api,{100})
        self.assertFalse(self.bot.auto_rebalance.once())
        with self.s.read() as db:
            self.assertGreater(float(self.s.setting(db,'rebalance_retry_at')),time.time()+100)
            self.assertEqual(len(self.counts(db,self.a['id'])),5)

    def test_approval_change_during_network_check_discards_stale_snapshot(self):
        self.bot.process(self.update(1,'/approve @sixth'))
        changed=threading.Event();lock=threading.Lock()
        def exclusion(group,uid):
            with lock:
                if not changed.is_set():
                    changed.set()
                    with self.s.tx() as db:db.execute('UPDATE users SET approved=0 WHERE id=?',(self.pending['id'],))
            return None if uid!=100 else 'admin'
        with patch.object(self.bot,'distribution_exclusion',side_effect=exclusion):self.assertFalse(self.bot.auto_rebalance.once())
        self.assertTrue(self.bot.auto_rebalance.once())
        with self.s.read() as db:self.assertNotIn(self.pending['id'],self.counts(db,self.a['id']))

    def test_paused_job_waits_and_group_admin_is_excluded(self):
        self.bot.process(self.update(1,'/pause'));self.bot.process(self.update(2,'/approve @sixth'))
        self.assertFalse(self.bot.auto_rebalance.once())
        self.bot.process(self.update(3,'/resume'))
        original=self.api.call
        def call(method,**kw):
            if method=='getChatMember' and kw['user_id']==106:return {'status':'administrator'}
            return original(method,**kw)
        with patch.object(self.api,'call',side_effect=call):self.bot.auto_rebalance.once()
        with self.s.read() as db:self.assertNotIn(self.pending['id'],self.counts(db,self.a['id']))

    def test_new_next_request_racing_rebalance_keeps_the_lead_it_opened(self):
        self.bot.process(self.update(1,'/approve @sixth'))
        gate=threading.Barrier(2)
        def next_lead():
            gate.wait()
            with self.s.tx() as db:return dict(self.s.next(db,self.users[0]))
        def rebalance():gate.wait();return self.bot.auto_rebalance.once()
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            first=pool.submit(next_lead);second=pool.submit(rebalance)
            lead=first.result();second.result()
        with self.s.read() as db:self.assertEqual(dict(db.execute('SELECT * FROM leads WHERE id=?',(lead['id'],)).fetchone()),lead)

    def test_list_switch_during_network_check_discards_old_plan(self):
        self.bot.process(self.update(1,'/approve @sixth'))
        changed=threading.Event();lock=threading.Lock()
        def exclusion(group,uid):
            with lock:
                if not changed.is_set():
                    changed.set()
                    with self.s.tx() as db:
                        self.s.select_list(db,str(self.b['id']));self.s.request_rebalance(db,self.admin['id'])
            return None if uid!=100 else 'admin'
        with patch.object(self.bot,'distribution_exclusion',side_effect=exclusion):self.assertFalse(self.bot.auto_rebalance.once())
        self.bot.auto_rebalance.once()
        with self.s.read() as db:
            self.assertEqual(sorted(self.counts(db,self.b['id']).values()),[10]*6)
            self.assertEqual(len(self.counts(db,self.a['id'])),5)

    def test_simultaneous_approvals_coalesce_and_balance_seven_callers(self):
        with self.s.tx() as db:
            self.s.register(db,{'id':107,'username':'seventh'})
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            updates=[self.update(1,'/approve @sixth'),self.update(2,'/approve @seventh')]
            list(pool.map(self.bot.process,updates))
        self.bot.auto_rebalance.once()
        with self.s.read() as db:
            counts=self.counts(db,self.a['id'])
            self.assertEqual(len(counts),7)
            self.assertEqual(sum(counts.values()),605)
            self.assertLessEqual(max(counts.values())-min(counts.values()),1)
            self.assertEqual(self.s.setting(db,'rebalance_requested'),self.s.setting(db,'rebalance_completed'))

    def test_migration_places_existing_leads_in_main_without_changing_progress(self):
        legacy=Path(self.temp.name)/'legacy.sqlite3'
        s=Store(legacy)
        with s.tx() as db:
            user,_=s.register(db,{'id':456,'username':'retained'},True)
            s.import_rows(db,[(1,'Legacy',['+447700900111'],'')]);s.distribute(db,[user['id']])
            lead=dict(s.next(db,user))
            # Reproduce the preceding release's schema, which had no list column.
            db.execute('DROP INDEX leads_by_list')
            db.execute('ALTER TABLE leads DROP COLUMN list_id')
            db.execute('DROP TABLE lead_lists')
            db.execute("DELETE FROM settings WHERE key='active_list'")
        s=Store(legacy)
        with s.read() as db:
            after=dict(s.current(db,user));self.assertEqual(after.pop('list_id'),1)
            lead.pop('list_id');self.assertEqual(after,lead)
            self.assertEqual(s.active_list(db)['name'],'Main')
            self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(),[])


if __name__=='__main__':unittest.main()
