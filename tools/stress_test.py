"""Offline load test. Synthetic records, temporary DB, no token or Telegram requests.
Run: python tools/stress_test.py --output /path/to/results.json
Network delay is simulated; results exclude polling and real Telegram latency.
"""
import argparse
from collections import defaultdict, deque
import json
import logging
from pathlib import Path
import statistics
import sys
import tempfile
import threading
import time
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bot import Bot, ApiError, BOT_VERSION
from store import Store


class SimulatedTelegram:
    def __init__(self, delay=.1):
        self.delay = delay
        self.lock = threading.Lock()
        self.expected = defaultdict(deque)
        self.latencies = []
        self.methods = defaultdict(int)
        self.group_fail = False
        self.contact_fail = False
        self.slow_user = None
        self.replies = 0

    def call(self, method, **payload):
        delay = 2 if method == 'getChatMember' and payload.get('user_id') == self.slow_user else self.delay
        time.sleep(delay)
        with self.lock:
            self.methods[method] += 1
        if method == 'getChatMember':
            return {'status': 'administrator' if payload['user_id'] == 100 else 'member', 'user': {'is_bot': False}}
        if method == 'sendContact' and self.contact_fail:
            raise ApiError(429, 86400)
        if method == 'sendMessage':
            cid = payload['chat_id']
            if cid < 0 and self.group_fail:
                raise ApiError(503)
            if cid > 100:
                text = payload.get('text', '')
                kind = 'next' if 'CURRENT LEAD' in text else 'outcome' if 'Saved:' in text else 'other'
                with self.lock:
                    if self.expected[cid] and kind == self.expected[cid][0][0]:
                        _, start = self.expected[cid].popleft()
                        self.latencies.append(time.perf_counter() - start)
                        self.replies += 1
            return {'message_id': self.methods[method]}
        return True


def summary(values):
    values = sorted(values)
    return {'count': len(values), 'median_s': round(statistics.median(values), 3),
            'p95_s': round(values[min(len(values)-1, int(len(values)*.95))], 3),
            'max_s': round(max(values), 3)} if values else {}


class Harness:
    def __init__(self, directory, callers, delay=.1, leads=5000):
        self.path = Path(directory) / 'synthetic.sqlite3'
        self.s = Store(self.path)
        self.api = SimulatedTelegram(delay)
        self.bot = Bot(self.s, self.api, {100})
        self.seq = 0
        with self.s.tx() as db:
            self.s.put(db, 'group', -100123)
            self.admin, _ = self.s.register(db, self.actor(100), True)
            self.users = [self.s.register(db, self.actor(101+i), True)[0] for i in range(callers)]
            self.s.import_rows(db, [(i, f'Synthetic {i}', [f'+1202{i:07d}'], 'Test address') for i in range(leads)])
            self.s.distribute(db, [u['id'] for u in self.users])
        # Real password hashing/login path; setup replies are excluded from timing.
        self.bot.process(self.message(100, '/setpassword all synthetic-only-password'))
        for u in self.users:
            self.bot.process(self.message(u['telegram_id'], '/login synthetic-only-password'))
        with self.s.tx() as db:
            db.execute('UPDATE outbox SET sent=?', (time.time(),))
        self.stop = threading.Event()
        self.threads = []
        self.saved_latencies = []

    @staticmethod
    def actor(uid):
        return {'id': uid, 'first_name': 'Synthetic', 'username': f'synthetic_{uid}'}

    def message(self, uid, text='', callback=None):
        self.seq += 1
        msg = {'message_id': self.seq, 'chat': {'id': uid, 'type': 'private'}, 'from': self.actor(uid), 'text': text}
        if callback:
            return {'update_id': self.seq, 'callback_query': {'id': str(self.seq), 'from': self.actor(uid), 'message': msg, 'data': callback}}
        return {'update_id': self.seq, 'message': msg}

    def start(self, delivery=True):
        services = [self.bot.request_loop, self.bot.acknowledge_loop, self.bot.acknowledge_loop]
        if delivery:
            services.append(self.bot.delivery_loop)
        for service in services:
            thread = threading.Thread(target=self.bot.supervise, args=(self.stop, service), daemon=True)
            thread.start()
            self.threads.append(thread)

    def close(self):
        self.stop.set(); self.bot.request_wakeup.set(); self.bot.delivery_wakeup.set()
        for thread in self.threads:
            thread.join(12)
            assert not thread.is_alive(), 'Worker failed to stop'

    def wait(self, condition, timeout=30):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if condition():
                return
            time.sleep(.02)
        raise AssertionError('Load phase did not complete within timeout')

    def inbox_empty(self):
        with self.s.read() as db:
            return db.execute('SELECT count(*) FROM inbox').fetchone()[0] == 0

    def phase(self, outcome=False, users=None):
        users = users or self.users
        updates = []
        with self.s.read() as db:
            for user in users:
                if outcome:
                    lead = self.s.current(db, user)
                    assert lead is not None
                    updates.append(self.message(user['telegram_id'], callback=f"no_answer:{lead['id']}:{lead['version']}"))
                else:
                    updates.append(self.message(user['telegram_id'], callback='next'))
        start_wall, start = time.time(), time.perf_counter()
        with self.api.lock:
            target = self.api.replies + len(users)
            for user in users:
                self.api.expected[user['telegram_id']].append(('outcome' if outcome else 'next', start))
        self.bot.receive_updates(updates)
        self.wait(lambda: self.api.replies >= target)
        self.wait(self.inbox_empty)
        with self.s.read() as db:
            for update in updates:
                saved = db.execute('SELECT created FROM updates WHERE id=?', (update['update_id'],)).fetchone()
                assert saved
                self.saved_latencies.append(saved[0] - start_wall)
            if not outcome:
                ids = [self.s.current(db, u)['id'] for u in users]
                assert len(ids) == len(set(ids)), 'Duplicate current lead'

    def integrity(self, expected_outcomes=None):
        with self.s.read() as db:
            assert db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
            assert not db.execute('PRAGMA foreign_key_check').fetchall()
            assert not db.execute("SELECT owner FROM leads WHERE status='active' GROUP BY owner HAVING count(*)>1").fetchall()
            assert not db.execute("SELECT lead_id FROM events WHERE kind='assigned' GROUP BY lead_id HAVING count(DISTINCT user_id)>1").fetchall()
            if expected_outcomes is not None:
                assert db.execute("SELECT count(*) FROM events WHERE kind='no_answer'").fetchone()[0] == expected_outcomes
            return {'pending_incoming': db.execute('SELECT count(*) FROM inbox').fetchone()[0],
                    'pending_private': db.execute('SELECT count(*) FROM outbox WHERE chat_id>0 AND sent IS NULL AND dead=0').fetchone()[0],
                    'pending_group': db.execute('SELECT count(*) FROM outbox WHERE chat_id<0 AND sent IS NULL AND dead=0').fetchone()[0]}


def sustained(callers, rounds, group_fail=False, delay=.1):
    with tempfile.TemporaryDirectory() as directory:
        h = Harness(directory, callers, delay=delay)
        h.api.group_fail = group_fail
        h.start()
        start = time.perf_counter()
        try:
            for i in range(rounds):
                h.phase(); h.phase(outcome=True)
                if (i+1) % 5 == 0:
                    print(f'{callers} callers: {i+1}/{rounds} rounds', flush=True)
            queues = h.integrity(callers*rounds)
            assert queues['pending_private'] == queues['pending_incoming'] == 0
            return {'callers': callers, 'rounds': rounds, 'actions': callers*rounds*2,
                    'network_delay_s': delay, 'elapsed_s': round(time.perf_counter()-start, 2),
                    'group_failures': group_fail, 'saved_action': summary(h.saved_latencies),
                    'private_reply': summary(h.api.latencies), 'queues': queues, 'integrity': 'ok'}
        finally:
            h.close()


def burst_and_restart():
    with tempfile.TemporaryDirectory() as directory:
        h = Harness(directory, 10, delay=.01)
        # 1,000 next requests; 100 per caller. Persist first, recreate runtime.
        updates = [h.message(u['telegram_id'], '/next') for _ in range(100) for u in h.users]
        h.bot.receive_updates(updates)
        h.bot = Bot(Store(h.path), h.api, {100})
        start = time.perf_counter()
        h.start(delivery=False)
        try:
            h.wait(h.inbox_empty, timeout=60)
            with h.s.read() as db:
                assert db.execute("SELECT count(*) FROM leads WHERE status='active'").fetchone()[0] == 10
                assert db.execute("SELECT count(*) FROM events WHERE kind='assigned'").fetchone()[0] == 10
                before = db.execute('SELECT count(*) FROM outbox').fetchone()[0]
            h.bot.receive_updates(updates)  # Replay must not repeat actions/replies.
            assert h.inbox_empty()
            with h.s.read() as db:
                assert db.execute('SELECT count(*) FROM outbox').fetchone()[0] == before
            h.integrity()
            return {'actions':1000, 'elapsed_s': round(time.perf_counter()-start,2),
                    'active_unique_leads':10, 'replayed_batch_ignored':True,
                    'scope':'durable request recovery, delivery disabled; not a delivery-speed result'}
        finally:
            h.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    logging.basicConfig(level=logging.ERROR)
    report = {'version': BOT_VERSION, 'environment':sys.version, 'scope':'Offline synthetic SQLite and production workers; 100 ms simulated API calls; no real Telegram or polling latency', 'scenarios':[]}
    for callers, rounds, fail, delay in [(10,30,False,.1),(25,12,False,.1),(50,6,False,.1),(10,5,True,.1),(10,10,False,.5)]:
        result = sustained(callers,rounds,fail,delay)
        report['scenarios'].append(result)
        print(json.dumps(result),flush=True)
        args.output.parent.mkdir(parents=True,exist_ok=True)
        args.output.write_text(json.dumps(report,indent=2))
    report['burst_restart'] = burst_and_restart()
    args.output.write_text(json.dumps(report,indent=2))
    print(json.dumps(report['burst_restart']),flush=True)

if __name__ == '__main__':
    main()
