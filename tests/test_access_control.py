import json
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from bot import Bot
from store import Store
from access_control import password_hash
from test_bot import FakeTelegram


class AccessTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)/'db.sqlite3'
        self.s = Store(self.path); self.api = FakeTelegram(); self.bot = Bot(self.s,self.api,{100})
        self.seq = 0
        with self.s.tx() as db:
            self.s.put(db,'group',-123)
            self.admin,_=self.s.register(db,{'id':100,'first_name':'Admin','username':'boss'},True)
            self.user,_=self.s.register(db,{'id':101,'first_name':'Caller','username':'caller'},True)
            self.s.import_rows(db,[(i,'Sample',[f'+447700{i:06d}'],'') for i in range(100)])
            self.s.distribute(db,[self.user['id']])

    def msg(self,text,uid=101,username=None,callback=None):
        self.seq+=1
        actor={'id':uid,'first_name':'Caller','username':username or ('boss' if uid==100 else 'caller')}
        message={'message_id':self.seq,'chat':{'id':uid,'type':'private'},'from':actor,'text':text}
        return {'update_id':self.seq,'callback_query':{'id':str(self.seq),'from':actor,'message':message,'data':callback}} if callback else {'update_id':self.seq,'message':message}

    def send(self,text,uid=101,**kwargs):self.bot.process(self.msg(text,uid,**kwargs))

    def login(self):
        self.send('/setpassword @caller example-long-password',100)
        self.send('/login example-long-password')

    def active(self):
        with self.s.read() as db:return self.s.current(db,self.user)

    def test_password_length_boundaries(self):
        for target in ('all', '@caller'):
            for length in (4, 5, 128, 129):
                with self.subTest(target=target, length=length):
                    update = self.bot.access.prepare(self.msg(f'/setpassword {target} ' + 'x' * length, 100))
                    proof = self.bot.access.proof(update)
                    if 5 <= length <= 128:
                        self.assertIn('hash', proof)
                        self.assertNotIn('error', proof)
                    else:
                        self.assertIn('5–128 characters', proof['error'])
                        self.assertNotIn('hash', proof)

    def test_five_character_shared_password_login_and_reset(self):
        self.send('/setpassword all abcde', 100)
        self.send('/login abcde')
        with self.s.read() as db:
            self.assertTrue(self.bot.access.unlocked(db, self.user))
        self.send('/setpassword all vwxyz', 100)
        with self.s.read() as db:
            self.assertFalse(self.bot.access.unlocked(db, self.user))
        self.send('/login abcde')
        with self.s.read() as db:
            self.assertFalse(self.bot.access.unlocked(db, self.user))
        self.send('/login vwxyz')
        with self.s.read() as db:
            self.assertTrue(self.bot.access.unlocked(db, self.user))

    def test_approved_users_are_locked_until_password_correct(self):
        self.send('/next'); self.assertIsNone(self.active())
        self.login();self.send('/next');self.assertIsNotNone(self.active())
        self.send('/logout');self.send('/current')
        with self.s.read() as db:self.assertFalse(self.bot.access.unlocked(db,self.user))

    def test_password_alone_does_not_grant_approval(self):
        self.login();self.send('/revoke @caller',100);self.send('/login example-long-password');self.send('/next')
        self.assertIsNone(self.active())

    def test_admin_inspection_requires_password_too(self):
        self.send('/lead 1',100)
        with self.s.read() as db:
            text=' '.join(r[0] for r in db.execute('SELECT payload FROM outbox'))
        self.assertNotIn('PRIVATE LEAD RECORD',text);self.assertIn('Password required',text)

    def test_inbox_never_persists_plaintext_password(self):
        self.bot.receive_updates([self.msg('/setpassword @caller example-long-password',100)])
        with self.s.read() as db:
            row=dict(db.execute('SELECT * FROM inbox').fetchone())
            self.assertNotIn('example-long-password',row['payload'])
        self.bot.handle_request(row)
        self.bot.receive_updates([self.msg('/login example-long-password')])
        with self.s.read() as db:
            row=dict(db.execute('SELECT * FROM inbox').fetchone())
            self.assertNotIn('example-long-password',row['payload'])
        self.bot.handle_request(row)
        with self.s.read() as db:self.assertTrue(self.bot.access.unlocked(db,self.user))

    def test_five_failures_lock_out_and_admin_can_reset(self):
        self.send('/setpassword @caller example-long-password',100)
        for _ in range(5):self.send('/login wrong-password')
        self.send('/login example-long-password')
        with self.s.read() as db:
            self.assertFalse(self.bot.access.unlocked(db,self.user))
            self.assertGreater(db.execute('SELECT blocked_until FROM access_credentials WHERE user_id=?',(self.user['id'],)).fetchone()[0],time.time())
        self.send('/lock @caller',100);self.send('/login example-long-password')
        with self.s.read() as db:self.assertTrue(self.bot.access.unlocked(db,self.user))

    def test_expiry_password_reset_and_stale_login_proof(self):
        self.login()
        with self.s.tx() as db:db.execute('UPDATE access_credentials SET expires=1')
        self.send('/next');self.assertIsNone(self.active())
        pending=self.bot.access.prepare(self.msg('/login example-long-password'))
        self.send('/lock @caller',100);self.bot.process(pending)
        with self.s.read() as db:self.assertFalse(self.bot.access.unlocked(db,self.user))
        self.send('/login example-long-password');self.send('/setpassword @caller a-new-long-password',100)
        with self.s.read() as db:self.assertFalse(self.bot.access.unlocked(db,self.user))

    def test_tampered_proof_is_rejected(self):
        self.send('/setpassword @caller example-long-password',100)
        update=self.bot.access.prepare(self.msg('/login wrong-password'))
        update['_access']['proof']['ok']=True;self.bot.process(update)
        with self.s.read() as db:self.assertFalse(self.bot.access.unlocked(db,self.user))

    def test_password_accidentally_sent_to_group_is_redacted_from_inbox(self):
        update=self.msg('/login accidental-secret-value')
        update['message']['chat']={'id':-123,'type':'group'}
        self.bot.receive_updates([update])
        with self.s.read() as db:
            self.assertNotIn('accidental-secret-value',db.execute('SELECT payload FROM inbox').fetchone()[0])

    def test_pause_persists_restart_and_keeps_ownership(self):
        self.login();self.send('/next');old=dict(self.active());self.send('/pause',100)
        self.bot=Bot(Store(self.path),self.api,{100})
        self.send('',callback=f"no_answer:{old['id']}:{old['version']}")
        self.assertEqual(dict(self.active()),old)
        self.send('/resume',100);self.send('',callback=f"no_answer:{old['id']}:{old['version']}")
        self.assertIsNone(self.active())

    def test_member_cannot_pause_or_set_password(self):
        self.login();self.send('/pause');self.send('/setpassword all evil-password-value')
        with self.s.read() as db:
            self.assertEqual(self.s.setting(db,'bot_paused','0'),'0')
            self.assertEqual(self.s.setting(db,'access_mode'),'individual')

    def test_pause_during_membership_check_blocks_delivery(self):
        self.login();self.send('/next')
        with self.s.read() as db:row=dict(db.execute('SELECT * FROM outbox WHERE guard_lead IS NOT NULL').fetchone())
        def membership(*args):self.send('/pause',100);return True
        with patch.object(self.bot,'membership',side_effect=membership):self.bot.deliver(row,-123)
        self.assertFalse(self.api.sent)

    def test_username_change_retains_lead_and_old_username_stops_resolving(self):
        self.login();self.send('/next');old=self.active()['id'];self.send('/current',username='renamed')
        with self.s.read() as db:
            self.assertEqual(self.bot.find_user(db,'@RENAMED')['id'],self.user['id'])
            with self.assertRaises(Exception):self.bot.find_user(db,'@caller')
            payload=' '.join(r[0] for r in db.execute('SELECT payload FROM outbox'))
            self.assertNotIn('TEAM-',payload)
        self.assertEqual(self.active()['id'],old)

    def test_shared_mode_and_persistent_policy(self):
        self.send('/setpassword all shared-password-value',100)
        self.send('/sessionpolicy persistent',100);self.send('/login shared-password-value')
        with self.s.read() as db:
            self.assertTrue(self.bot.access.unlocked(db,self.user))
            self.assertEqual(db.execute('SELECT expires FROM access_credentials WHERE user_id=?',(self.user['id'],)).fetchone()[0],0)

    def test_ten_callers_enter_membership_in_parallel_and_keep_unique_leads(self):
        credential=password_hash('parallel-test-password')
        with self.s.tx() as db:
            users=[self.user]+[self.s.register(db,{'id':i,'first_name':'Caller','username':f'caller{i}'},True)[0] for i in range(102,111)]
            for user in users:
                db.execute('INSERT INTO access_credentials(user_id,password_hash,session_key,expires) VALUES(?,?,?,?)',(user['id'],credential,credential,time.time()+3600))
            self.s.rebalance(db,[u['id'] for u in users],self.admin['id'])
        gate=threading.Barrier(10,timeout=5)
        def membership(*args):gate.wait();return True
        self.bot.receive_updates([self.msg('/next',uid=u['telegram_id'],username=u['username']) for u in users])
        stop=threading.Event();thread=threading.Thread(target=self.bot.request_loop,args=(stop,))
        with patch.object(self.bot,'membership',side_effect=membership):
            thread.start()
            try:
                deadline=time.monotonic()+8
                while time.monotonic()<deadline:
                    with self.s.read() as db:remaining=db.execute('SELECT COUNT(*) FROM inbox').fetchone()[0]
                    if not remaining:break
                    time.sleep(.02)
                self.assertEqual(remaining,0)
            finally:stop.set();self.bot.request_wakeup.set();thread.join(10)
        self.assertFalse(thread.is_alive())
        with self.s.read() as db:self.assertEqual(len({self.s.current(db,u)['id'] for u in users}),10)


if __name__=='__main__':unittest.main()
