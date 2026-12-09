from auth_fixture import authenticated_registrations
import concurrent.futures
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from bot import ApiError, Bot
from store import RuleError, Store
import test_bot as workflow_tests


class PersonalQueueTests(unittest.TestCase):
    def setUp(self):
        authenticated_registrations(self)
        chooser = patch('secrets.choice', side_effect=lambda values: values[0])
        chooser.start()
        self.addCleanup(chooser.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / 'queues.sqlite3'
        self.s = Store(self.path)
        self.api = workflow_tests.FakeTelegram()
        self.bot = Bot(self.s, self.api, {100})
        with self.s.tx() as db:
            self.s.put(db, 'group', -100123)
            self.users = [self.s.register(db, {'id': 100 + i, 'first_name': f'Caller {i}'}, True)[0]
                          for i in range(10)]
        self.add(1003)

    def tearDown(self):
        self.temp.cleanup()

    def add(self, count):
        with self.s.tx() as db:
            start = db.execute('SELECT COALESCE(MAX(id),0)+1 FROM leads').fetchone()[0]
            self.s.import_rows(db, [(i, f'Test {i}', [f'+1202{i:07d}'], '') for i in range(start, start + count)])

    def distribute(self, users=None):
        with self.s.tx() as db:
            return self.s.distribute(db, [u['id'] for u in (self.users if users is None else users)])

    def records(self):
        with self.s.read() as db:
            return [dict(r) for r in db.execute('SELECT * FROM leads ORDER BY id')]

    def message(self, update_id, text, uid=100):
        return {'update_id': update_id, 'message': {'message_id': update_id, 'text': text,
                'from': {'id': uid, 'first_name': 'Caller'}, 'chat': {'id': uid, 'type': 'private'}}}

    def texts(self, uid):
        with self.s.read() as db:
            return '\n'.join(json.loads(r[0])['text'] for r in db.execute('SELECT payload FROM outbox WHERE chat_id=?', (uid,)))

    def test_1003_leads_split_101_for_three_and_100_for_seven(self):
        allocations = self.distribute()
        self.assertEqual(sorted(count for _, count in allocations), [100] * 7 + [101] * 3)
        records = self.records()
        self.assertEqual(len({r['id'] for r in records}), 1003)
        self.assertTrue(all(r['status'] == 'queued' and r['owner'] is not None for r in records))
        with self.s.read() as db:
            for user, count in allocations:
                self.assertEqual(self.s.queue_counts(db, user['id'])['ready'], count)
                self.assertIsNone(self.s.current(db, user))

    def test_next_cannot_claim_unassigned_pool(self):
        with self.s.tx() as db:
            with self.assertRaisesRegex(RuleError, 'personal queue is empty'):
                self.s.next(db, self.users[0])
        self.assertTrue(all(r['owner'] is None for r in self.records()))

    def test_empty_personal_queue_never_uses_someone_elses(self):
        self.distribute([self.users[0]])
        self.add(1)
        with self.s.tx() as db:
            with self.assertRaises(RuleError):
                self.s.next(db, self.users[1])
            self.assertIsNotNone(self.s.next(db, self.users[0]))
        self.assertEqual(sum(r['owner'] is None for r in self.records()), 1)

    def test_distribution_preserves_all_existing_lead_fields_and_history(self):
        self.distribute()
        with self.s.tx() as db:
            lead = self.s.next(db, self.users[0])
            self.s.start_call(db, self.users[0], lead['id'], lead['version'], now=100)
            self.s.note(db, self.users[0], 'Keep this note')
            for user, status in zip(self.users[1:5], ('callback', 'answered', 'invalid', 'dnc')):
                lead = self.s.next(db, user)
                self.s.finish(db, user, lead['id'], lead['version'], status, '1' if status == 'callback' else None, now=100)
            events = [tuple(r) for r in db.execute('SELECT * FROM events ORDER BY id')]
        before = self.records()
        self.add(17)
        self.distribute()
        self.assertEqual(self.records()[:len(before)], before)
        self.s = Store(self.path)
        self.assertEqual(self.records()[:len(before)], before)
        with self.s.read() as db:
            self.assertEqual([tuple(r) for r in db.execute('SELECT * FROM events ORDER BY id')], events)

    def test_repeated_distribution_without_import_is_noop(self):
        self.distribute()
        before = self.records()
        self.assertEqual(sum(count for _, count in self.distribute()), 0)
        self.assertEqual(self.records(), before)

    def test_small_batches_rotate_remainders_and_can_give_zero(self):
        self.distribute()
        self.add(2)
        allocations = self.distribute()
        self.assertEqual(sum(count for _, count in allocations), 2)
        self.assertEqual([u['id'] for u, count in allocations if count], [self.users[3]['id'], self.users[4]['id']])
        self.assertEqual(sum(count == 0 for _, count in allocations), 8)

    def test_duplicate_recipient_ids_do_not_skew_split(self):
        allocations = self.distribute([self.users[0], self.users[0], self.users[1]])
        self.assertEqual(sorted(count for _, count in allocations), [501, 502])

    def test_no_approved_users_or_revoked_recipient_does_not_allocate(self):
        with self.assertRaises(RuleError):
            self.distribute([])
        with self.s.tx() as db:
            db.execute('UPDATE users SET approved=0 WHERE id=?', (self.users[-1]['id'],))
        with self.assertRaises(RuleError):
            self.distribute()
        self.assertTrue(all(r['owner'] is None for r in self.records()))

    def test_revoked_users_keep_reservations_and_new_users_cannot_take_them(self):
        self.distribute()
        before = self.records()
        with self.s.tx() as db:
            db.execute('UPDATE users SET approved=0 WHERE id=?', (self.users[0]['id'],))
            new, _ = self.s.register(db, {'id': 999, 'first_name': 'New caller'}, True)
            with self.assertRaises(RuleError):
                self.s.next(db, self.users[0])
            with self.assertRaises(RuleError):
                self.s.next(db, new)
        self.distribute([new])
        self.assertEqual(self.records(), before)

    def test_two_concurrent_distributions_reserve_each_lead_once(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.distribute(), range(2)))
        self.assertEqual(sorted(sum(count for _, count in result) for result in results), [0, 1003])
        with self.s.read() as db:
            self.assertEqual(sorted(self.s.queue_counts(db, u['id'])['ready'] for u in self.users), [100] * 7 + [101] * 3)

    def test_failed_transaction_rolls_back_entire_distribution(self):
        with self.assertRaises(RuntimeError):
            with self.s.tx() as db:
                self.s.distribute(db, [u['id'] for u in self.users])
                raise RuntimeError('Simulated interruption')
        self.assertTrue(all(r['owner'] is None for r in self.records()))
        self.assertEqual(sum(count for _, count in self.distribute()), 1003)

    def test_admin_command_defaults_to_approved_group_members(self):
        with self.s.tx() as db:
            db.execute('UPDATE users SET approved=0 WHERE id=?', (self.users[-1]['id'],))
        with patch.object(self.api, 'call', side_effect=lambda method, **kw: {'status': 'left' if kw['user_id'] == 108 else 'member'}):
            self.bot.process(self.message(1, '/distribute'))
        records = self.records()
        self.assertEqual(len({r['owner'] for r in records}), 7)
        self.assertNotIn(self.users[0]['id'], {r['owner'] for r in records})
        self.assertNotIn(self.users[-1]['id'], {r['owner'] for r in records})
        self.assertNotIn(self.users[-2]['id'], {r['owner'] for r in records})
        self.assertIn('1,003 leads across 7 callers', self.texts(100))
        self.assertIn('Caller (USER-1) (configured bot admin)', self.texts(100))
        self.assertIn('Caller 8 (USER-9) (not in main group)', self.texts(100))

    def test_explicit_selection_excludes_admin_and_updates_are_idempotent(self):
        update = self.message(1, '/distribute TEAM-071 TEAM-072')
        self.bot.process(update)
        self.assertEqual({r['owner'] for r in self.records()}, {2, 3})
        self.add(1)
        self.bot.process(update)
        self.assertEqual(sum(r['owner'] is None for r in self.records()), 1)
        self.bot.process(self.message(2, '/distribute TEAM-071 TEAM-072'))
        with self.s.read() as db:
            self.assertEqual(self.s.queue_counts(db, 2)['ready'], 502)
            self.assertEqual(self.s.queue_counts(db, 3)['ready'], 502)

    def test_non_admin_cannot_distribute_or_read_other_queue_counts(self):
        self.bot.process(self.message(1, '/distribute', uid=101))
        self.bot.process(self.message(2, '/queues', uid=101))
        self.assertTrue(all(r['owner'] is None for r in self.records()))
        self.assertNotIn('Personal queues', self.texts(101))

    def test_explicit_nonmember_or_unknown_member_aborts_entire_run(self):
        with patch.object(self.api, 'call', side_effect=lambda method, **kw: {'status': 'left' if kw['user_id'] == 102 else 'member'}):
            self.bot.process(self.message(1, '/distribute TEAM-071 TEAM-072'))
        self.bot.process(self.message(2, '/distribute TEAM-071 TEAM-9999'))
        self.assertTrue(all(r['owner'] is None for r in self.records()))
        self.assertIn('No distribution made', self.texts(100))

    def test_membership_api_failure_leaves_update_unprocessed(self):
        update = self.message(1, '/distribute')
        with patch.object(self.api, 'call', side_effect=ApiError(503)):
            with self.assertRaises(ApiError):
                self.bot.process(update)
        self.assertTrue(all(r['owner'] is None for r in self.records()))
        with self.s.read() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM updates').fetchone()[0], 0)
        self.bot.process(update)
        self.assertTrue(all(r['owner'] is not None for r in self.records()))

    def test_queue_commands_show_private_counts_without_contact_data(self):
        self.distribute()
        self.bot.process(self.message(1, '/queue', uid=101))
        self.bot.process(self.message(2, '/queues'))
        self.assertIn('Tap Get next lead', self.texts(101))
        self.assertNotIn('Ready:', self.texts(101))
        self.assertNotIn('Total owned', self.texts(101))
        self.assertIn('Unassigned: 0', self.texts(100))
        self.assertNotIn('+1202', self.texts(100))
        self.assertEqual(self.texts(-100123), '')

    def test_group_admins_owner_and_bot_accounts_excluded_automatically(self):
        def member_info(method, **payload):
            uid = payload['user_id']
            return {'status': {101: 'administrator', 102: 'creator'}.get(uid, 'member'),
                    'user': {'id': uid, 'is_bot': uid == 103}}
        with patch.object(self.api, 'call', side_effect=member_info):
            self.bot.process(self.message(1, '/distribute'))
        owners = {r['owner'] for r in self.records()}
        self.assertEqual(owners, {u['id'] for u in self.users[4:]})
        with self.s.read() as db:
            counts = [self.s.queue_counts(db, uid)['ready'] for uid in owners]
        self.assertEqual(sorted(counts), [167] * 5 + [168])
        self.assertIn('bot account', self.texts(100))
        self.assertIn('main-group admin/owner', self.texts(100))

    def test_explicit_ids_cannot_force_admin_or_bot_allocation(self):
        cases = [(100, 'member', False), (101, 'administrator', False),
                 (101, 'creator', False), (101, 'member', True)]
        for i, (uid, status, is_bot) in enumerate(cases, 1):
            with self.subTest(uid=uid, status=status, is_bot=is_bot):
                with patch.object(self.api, 'call', return_value={'status': status, 'user': {'is_bot': is_bot}}):
                    self.bot.process(self.message(i, f'/distribute TEAM-{uid - 30:03d}'))
                self.assertTrue(all(r['owner'] is None for r in self.records()))
        self.assertEqual(self.texts(100).count('No distribution made'), 4)

    def test_only_admins_approved_leaves_pool_unassigned(self):
        with self.s.tx() as db:
            db.execute('UPDATE users SET approved=0 WHERE telegram_id!=100')
        self.bot.process(self.message(1, '/distribute'))
        self.assertTrue(all(r['owner'] is None for r in self.records()))
        self.assertIn('No eligible callers', self.texts(100))

    def test_existing_admin_test_assignments_preserved(self):
        with self.s.tx() as db:
            db.execute("UPDATE leads SET owner=?,status='active' WHERE id=1", (self.users[0]['id'],))
        before = self.records()[0]
        self.bot.process(self.message(1, '/distribute'))
        self.assertEqual(self.records()[0], before)
        self.assertTrue(all(r['owner'] != self.users[0]['id'] for r in self.records()[1:]))


if __name__ == '__main__':
    unittest.main()
