import concurrent.futures
import json
import unittest
from unittest.mock import patch

from bot import ApiError
from store import RuleError
import test_bot as workflow


class RebalanceTests(unittest.TestCase):
    setUp = workflow.WorkflowTests.setUp
    tearDown = workflow.WorkflowTests.tearDown
    message = workflow.WorkflowTests.message

    def records(self):
        with self.s.read() as db:
            return [dict(r) for r in db.execute('SELECT * FROM leads ORDER BY id')]

    def rebalance(self, users=None):
        with self.s.tx() as db:
            return self.s.rebalance(db, [u['id'] for u in (users or [self.a, self.b])], self.admin['id'])

    def texts(self, uid=100):
        with self.s.read() as db:
            return '\n'.join(json.loads(r[0])['text'] for r in db.execute('SELECT payload FROM outbox WHERE chat_id=?', (uid,)))

    def test_new_caller_gets_even_share_with_minimal_moves_and_repeat_noop(self):
        with self.s.tx() as db:
            new, _ = self.s.register(db, {'id': 103, 'first_name': 'New'}, True)
        before = self.records()
        allocations, changed = self.rebalance([self.a, self.b, new])
        self.assertEqual(sorted(n for _, n in allocations), [13, 13, 14])
        self.assertEqual(changed, 13)
        self.assertEqual(sum(a['owner'] != b['owner'] for a, b in zip(before, self.records())), 13)
        after = self.records()
        self.assertEqual(self.rebalance([self.a, self.b, new])[1], 0)
        self.assertEqual(after, self.records())
        with self.s.read() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM events WHERE kind='queue_rebalanced'").fetchone()[0], 13)

    def test_1003_leads_ten_then_twenty_two_callers(self):
        with self.s.tx() as db:
            users = [self.a, self.b] + [self.s.register(db, {'id': i, 'first_name': 'Caller'}, True)[0] for i in range(200, 220)]
            self.s.import_rows(db, [(i, 'Extra', [f'+614{i:08d}'], '') for i in range(41, 1004)])
            self.s.rebalance(db, [u['id'] for u in users[:10]], self.admin['id'])
            allocations, changed = self.s.rebalance(db, [u['id'] for u in users], self.admin['id'])
        self.assertEqual(sorted(n for _, n in allocations), [45]*9 + [46]*13)
        self.assertEqual(len(self.records()), 1003)
        self.assertEqual(len({r['owner'] for r in self.records()}), 22)

    def test_all_worked_statuses_notes_timers_and_pending_notes_protected(self):
        protected = []
        with self.s.tx() as db:
            for status in ('answered', 'no_answer', 'invalid', 'dnc', 'callback', 'transferred'):
                lead = self.s.next(db, self.a)
                lead = self.s.start_call(db, self.a, lead['id'], lead['version'], now=100) if status == 'transferred' else lead
                self.s.finish(db, self.a, lead['id'], lead['version'], status, '1' if status == 'callback' else None, now=120)
                self.s.note(db, self.a, 'Keep note')
                protected.append(lead['id'])
            lead = self.s.next(db, self.a)
            self.s.start_call(db, self.a, lead['id'], lead['version'], now=200)
            protected.append(lead['id'])
            # Defensive: even a queued lead with previous work must not move.
            old = self.s.next(db, self.b)
            db.execute("UPDATE leads SET status='queued' WHERE id=?", (old['id'],))
            protected.append(old['id'])
            pending = db.execute("SELECT id FROM leads WHERE status='queued' AND id!=? LIMIT 1", (old['id'],)).fetchone()[0]
            db.execute('UPDATE users SET note_lead=? WHERE id=?', (pending, self.b['id']))
            protected.append(pending)
            events = [tuple(r) for r in db.execute('SELECT * FROM events ORDER BY id')]
            phone_index = [tuple(r) for r in db.execute('SELECT * FROM phone_index ORDER BY phone')]
        before = {r['id']: r for r in self.records() if r['id'] in protected}
        self.rebalance([self.b])
        self.assertEqual(before, {r['id']: r for r in self.records() if r['id'] in protected})
        with self.s.read() as db:
            self.assertEqual(events, [tuple(r) for r in db.execute("SELECT * FROM events WHERE kind!='queue_rebalanced' ORDER BY id")])
            self.assertEqual(phone_index, [tuple(r) for r in db.execute('SELECT * FROM phone_index ORDER BY phone')])

    def test_unassigned_included_and_duplicate_recipients_ignored(self):
        with self.s.tx() as db:
            self.s.import_rows(db, [(50, 'New', ['+61412345678'], '')])
        allocations, _ = self.rebalance([self.a, self.b, self.b])
        self.assertEqual(sorted(n for _, n in allocations), [20, 21])
        self.assertTrue(all(r['owner'] and r['status'] == 'queued' for r in self.records()))

    def test_no_eligible_or_revoked_recipient_rolls_back(self):
        before = self.records()
        with self.assertRaises(RuleError):
            with self.s.tx() as db:
                self.s.rebalance(db, [], self.admin['id'])
        with self.s.tx() as db:
            db.execute('UPDATE users SET approved=0 WHERE id=?', (self.b['id'],))
        with self.assertRaises(RuleError):
            self.rebalance()
        self.assertEqual(self.records(), before)

    def test_transaction_failure_rolls_back_leads_and_audit(self):
        before = self.records()
        with self.assertRaises(RuntimeError):
            with self.s.tx() as db:
                self.s.rebalance(db, [self.b['id']], self.admin['id'])
                raise RuntimeError('Simulated failure')
        self.assertEqual(self.records(), before)
        with self.s.read() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM events').fetchone()[0], 0)

    def test_concurrent_next_and_rebalance_keep_active_owner(self):
        def take():
            with self.s.tx() as db:
                return dict(self.s.next(db, self.a))
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            take_future = pool.submit(take)
            runs = [pool.submit(self.rebalance) for _ in range(2)]
            lead = take_future.result()
            for future in runs:
                future.result()
        record = next(r for r in self.records() if r['id'] == lead['id'])
        self.assertEqual(record['owner'], self.a['id'])
        self.assertEqual(record['status'], 'active')
        self.assertEqual(len({r['id'] for r in self.records()}), 40)

    def test_command_excludes_admins_bots_nonmembers_and_revoked(self):
        with self.s.tx() as db:
            for uid in range(103, 108):
                self.s.register(db, {'id': uid, 'first_name': 'Caller'}, True)
            db.execute('UPDATE users SET approved=0 WHERE telegram_id=107')
        def info(method, **kw):
            uid = kw['user_id']
            return {'status': {103: 'administrator', 104: 'creator', 105: 'left'}.get(uid, 'member'), 'user': {'is_bot': uid == 106}}
        with patch.object(self.api, 'call', side_effect=info):
            self.bot.process(self.message(1, '/rebalance', uid=100))
        self.assertEqual({r['owner'] for r in self.records()}, {self.a['id'], self.b['id']})
        self.assertIn('40 untouched leads across 2 callers', self.texts())
        self.assertNotIn('untouched', self.texts(101))
        self.assertEqual(self.texts(-100123), '')

    def test_untouched_reservations_of_revoked_caller_can_be_recovered(self):
        with self.s.tx() as db:
            db.execute('UPDATE users SET approved=0 WHERE id=?', (self.a['id'],))
        self.bot.process(self.message(1, '/rebalance', uid=100))
        self.assertTrue(all(r['owner'] == self.b['id'] for r in self.records()))

    def test_nonadmin_group_command_and_arguments_cannot_rebalance(self):
        before = self.records()
        self.bot.process(self.message(1, '/rebalance', uid=101))
        group = self.message(2, '/rebalance', uid=100)
        group['message']['chat'] = {'id': -100123, 'type': 'group'}
        self.bot.process(group)
        self.bot.process(self.message(3, '/rebalance TEAM-071', uid=100))
        self.assertEqual(self.records(), before)
        self.assertIn('without IDs', self.texts())

    def test_membership_failure_keeps_update_retryable_and_ownership_unchanged(self):
        before = self.records()
        with patch.object(self.api, 'call', side_effect=ApiError(503)):
            with self.assertRaises(ApiError):
                self.bot.process(self.message(1, '/rebalance', uid=100))
        self.assertEqual(self.records(), before)
        with self.s.read() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM updates').fetchone()[0], 0)

    def test_duplicate_telegram_update_does_not_repeat_rebalance(self):
        update = self.message(1, '/rebalance', uid=100)
        self.bot.process(update)
        with self.s.tx() as db:
            self.s.import_rows(db, [(50, 'New', ['+61412345678'], '')])
        self.bot.process(update)
        self.assertIsNone(self.records()[-1]['owner'])

    def test_empty_pool_and_more_callers_than_leads(self):
        with self.s.tx() as db:
            db.execute('DELETE FROM phone_index')
            db.execute('DELETE FROM leads')
            result, changed = self.s.rebalance(db, [self.a['id'], self.b['id']], self.admin['id'])
            self.assertEqual([n for _, n in result], [0, 0])
            self.assertEqual(changed, 0)
            self.s.import_rows(db, [(1, 'Only', ['+61412345678'], '')])
        result, changed = self.rebalance()
        self.assertEqual(sorted(n for _, n in result), [0, 1])
        self.assertEqual(changed, 1)
