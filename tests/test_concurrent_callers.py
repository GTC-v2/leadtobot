import json
import threading
import time
import unittest
from unittest.mock import patch

from bot import ApiError, Bot
from store import Store
import test_bot as workflow


class ConcurrentCallerTests(unittest.TestCase):
    setUp = workflow.WorkflowTests.setUp
    tearDown = workflow.WorkflowTests.tearDown
    message = workflow.WorkflowTests.message

    def start_workers(self):
        stop = threading.Event()
        thread = threading.Thread(target=self.bot.request_loop, args=(stop,))
        thread.start()
        def cleanup():
            stop.set(); self.bot.request_wakeup.set(); thread.join(5)
            self.assertFalse(thread.is_alive())
        self.addCleanup(cleanup)
        return stop, thread

    def wait_empty(self, seconds=4):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            with self.s.read() as db:
                if db.execute('SELECT COUNT(*) FROM inbox').fetchone()[0] == 0:
                    return
            time.sleep(0.02)
        self.fail('Requests did not drain')

    def add_callers(self, total):
        with self.s.tx() as db:
            users = [self.a, self.b] + [self.s.register(db, {'id':i,'first_name':'Caller'},True)[0] for i in range(103,103+total-2)]
            self.s.rebalance(db,[u['id'] for u in users],self.admin['id'])
        return users

    def test_five_callers_enter_network_check_simultaneously_and_get_unique_leads(self):
        users = self.add_callers(5)
        gate = threading.Barrier(5, timeout=3)
        original = self.api.call
        def api(method, **kw):
            if method == 'getChatMember':
                gate.wait()
            return original(method, **kw)
        self.bot.receive_updates([self.message(i,'/next',uid=u['telegram_id']) for i,u in enumerate(users,1)])
        with patch.object(self.api,'call',side_effect=api):
            stop, thread = self.start_workers()
            try:self.wait_empty()
            finally:stop.set();self.bot.request_wakeup.set();thread.join(5)
        with self.s.read() as db:
            leads=[dict(self.s.current(db,u)) for u in users]
            self.assertEqual(len({l['id'] for l in leads}),5)
            self.assertEqual({l['owner'] for l in leads},{u['id'] for u in users})

    def test_one_stalled_caller_does_not_block_four_others(self):
        users = self.add_callers(5)
        entered, release = threading.Event(), threading.Event()
        original = self.api.call
        def api(method, **kw):
            if method=='getChatMember' and kw['user_id']==101:
                entered.set();release.wait(5)
            return original(method, **kw)
        self.bot.receive_updates([self.message(i,'/next',uid=u['telegram_id']) for i,u in enumerate(users,1)])
        with patch.object(self.api,'call',side_effect=api):
            stop,thread=self.start_workers()
            try:
                self.assertTrue(entered.wait(2))
                deadline=time.monotonic()+2
                while time.monotonic()<deadline:
                    with self.s.read() as db:
                        count=db.execute("SELECT COUNT(*) FROM leads WHERE status='active'").fetchone()[0]
                    if count==4:break
                    time.sleep(0.02)
                self.assertEqual(count,4)
                self.assertFalse(release.is_set())
            finally:release.set();stop.set();self.bot.request_wakeup.set();thread.join(5)

    def test_same_callers_no_answer_then_next_are_ordered(self):
        users=self.add_callers(5)
        first={}
        with self.s.tx() as db:
            for u in users:first[u['id']]=self.s.next(db,u)
        updates=[]
        for i,u in enumerate(users):
            lead=first[u['id']]
            updates.append(self.message(i*2+1,uid=u['telegram_id'],callback=f"no_answer:{lead['id']}:{lead['version']}"))
            updates.append(self.message(i*2+2,'/next',uid=u['telegram_id']))
        self.bot.receive_updates(updates)
        self.start_workers();self.wait_empty()
        with self.s.read() as db:
            for u in users:
                old=first[u['id']]
                self.assertEqual(db.execute('SELECT status FROM leads WHERE id=?',(old['id'],)).fetchone()[0],'no_answer')
                self.assertNotEqual(self.s.current(db,u)['id'],old['id'])
                events=[r[0] for r in db.execute('SELECT kind FROM events WHERE user_id=? ORDER BY id',(u['id'],))]
                self.assertEqual(events[-2:],['no_answer','assigned'])

    def test_ten_callers_are_served_with_no_duplicate_leads(self):
        users=self.add_callers(10)
        self.bot.receive_updates([self.message(i,'/next',uid=u['telegram_id']) for i,u in enumerate(users,1)])
        self.start_workers();self.wait_empty()
        with self.s.read() as db:
            self.assertEqual(len({self.s.current(db,u)['id'] for u in users}),10)

    def test_five_callers_receive_next_and_outcome_while_group_send_is_stalled(self):
        users=self.add_callers(5)
        group_started,release,all_next,all_ended=[threading.Event() for _ in range(4)]
        next_chats,end_chats=set(),set()
        lock=threading.Lock()
        original=self.api.call
        def api(method,**kw):
            if method=='sendMessage':
                if kw['chat_id']<0:
                    group_started.set();release.wait(8)
                else:
                    with lock:
                        if 'CURRENT LEAD' in kw['text']:
                            next_chats.add(kw['chat_id'])
                            if len(next_chats)==5:all_next.set()
                        if 'Saved: no answer' in kw['text']:
                            end_chats.add(kw['chat_id'])
                            if len(end_chats)==5:all_ended.set()
            return original(method,**kw)
        with self.s.tx() as db:self.s.send(db,-100123,'Simulated slow group notification')
        with patch.object(self.api,'call',side_effect=api):
            stop,callers=self.start_workers()
            sender=threading.Thread(target=self.bot.delivery_loop,args=(stop,));sender.start()
            try:
                self.assertTrue(group_started.wait(2))
                self.bot.receive_updates([self.message(i,'/next',uid=u['telegram_id']) for i,u in enumerate(users,1)])
                self.assertTrue(all_next.wait(3),'Five private lead replies stalled')
                with self.s.read() as db:leads=[dict(self.s.current(db,u)) for u in users]
                self.bot.receive_updates([self.message(i+10,uid=u['telegram_id'],callback=f"no_answer:{lead['id']}:{lead['version']}") for i,(u,lead) in enumerate(zip(users,leads))])
                self.assertTrue(all_ended.wait(3),'Five private outcome replies stalled')
                self.assertFalse(release.is_set())
                self.wait_empty()
            finally:
                release.set();stop.set();self.bot.request_wakeup.set();self.bot.delivery_wakeup.set()
                callers.join(5);sender.join(5)
                self.assertFalse(sender.is_alive())

    def test_restart_recovers_saved_requests_after_receive_offset_advanced(self):
        batch=[self.message(10,'/next',uid=101),self.message(11,'/next',uid=102)]
        self.bot.receive_updates(batch)
        self.s=Store(self.path);self.bot=Bot(self.s,self.api,{100})
        with self.s.read() as db:
            self.assertEqual(self.s.setting(db,'receive_offset'),'12')
            self.assertEqual(db.execute('SELECT COUNT(*) FROM updates').fetchone()[0],0)
        self.start_workers();self.wait_empty()
        with self.s.read() as db:
            self.assertIsNotNone(self.s.current(db,self.a))
            self.assertIsNotNone(self.s.current(db,self.b))

    def test_failure_blocks_only_same_actor_and_keeps_request_for_retry(self):
        batch=[self.message(1,'/next',uid=101),self.message(2,'/current',uid=101),self.message(3,'/next',uid=102)]
        self.bot.receive_updates(batch)
        original=self.api.call
        def api(method,**kw):
            if method=='getChatMember' and kw['user_id']==101:raise ApiError(503)
            return original(method,**kw)
        with patch.object(self.api,'call',side_effect=api):
            stop,thread=self.start_workers()
            try:
                deadline=time.monotonic()+2
                while time.monotonic()<deadline:
                    with self.s.read() as db:
                        failed=db.execute('SELECT attempts FROM inbox WHERE id=1').fetchone()
                        other=self.s.current(db,self.b)
                        other_pending=db.execute('SELECT 1 FROM inbox WHERE id=3').fetchone()
                    if failed and failed[0] and other and not other_pending:break
                    time.sleep(0.02)
                with self.s.read() as db:
                    self.assertEqual([r[0] for r in db.execute('SELECT id FROM inbox ORDER BY id')],[1,2])
                    self.assertIsNotNone(self.s.current(db,self.b))
                    self.assertIsNone(self.s.current(db,self.a))
            finally:stop.set();self.bot.request_wakeup.set();thread.join(5)
        with self.s.tx() as db:db.execute('UPDATE inbox SET next_try=0')
        self.start_workers();self.wait_empty()

    def test_duplicate_batch_and_crash_after_commit_do_not_repeat_outcome(self):
        with self.s.tx() as db:lead=self.s.next(db,self.a)
        update=self.message(5,callback=f"no_answer:{lead['id']}:{lead['version']}")
        self.bot.receive_updates([update,update])
        self.bot.process(update)  # Simulate crash after commit, before inbox deletion.
        with self.s.read() as db:self.assertEqual(db.execute('SELECT COUNT(*) FROM inbox').fetchone()[0],1)
        self.start_workers();self.wait_empty()
        self.bot.receive_updates([update])
        with self.s.read() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM inbox').fetchone()[0],0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM events WHERE kind='no_answer'").fetchone()[0],1)

    def test_receive_batch_failure_rolls_back_offset_and_all_rows(self):
        good=self.message(1,'/next')
        bad=self.message(2,'/next');bad['bad_value']=object()
        with self.assertRaises(TypeError):self.bot.receive_updates([good,bad])
        with self.s.read() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM inbox').fetchone()[0],0)
            self.assertIsNone(self.s.setting(db,'receive_offset'))

    def test_out_of_order_completions_do_not_advance_receive_offset(self):
        self.bot.receive_updates([self.message(20,'/next',uid=101),self.message(21,'/next',uid=102)])
        with self.s.read() as db:rows=[dict(r) for r in db.execute('SELECT * FROM inbox ORDER BY id DESC')]
        self.bot.handle_request(rows[0])
        with self.s.read() as db:
            self.assertEqual(self.s.setting(db,'receive_offset'),'22')
            self.assertEqual(db.execute('SELECT id FROM inbox').fetchone()[0],20)
        self.bot.handle_request(rows[1])
        with self.s.read() as db:
            self.assertEqual(self.s.setting(db,'offset'),'22')
            self.assertEqual(db.execute('SELECT COUNT(*) FROM inbox').fetchone()[0],0)
