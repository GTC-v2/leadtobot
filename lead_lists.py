"""Durable automatic rebalancing; Telegram checks never hold a SQL write lock."""
import concurrent.futures
import logging
import time

LOG = logging.getLogger('leadbot')


class AutoRebalance:
    def __init__(self, bot):
        self.bot, self.s = bot, bot.s

    @staticmethod
    def candidates(db):
        return db.execute('SELECT * FROM users WHERE approved=1 ORDER BY id').fetchall()

    @staticmethod
    def fingerprint(users):
        return [(u['id'], u['telegram_id']) for u in users]

    def once(self):
        with self.s.read() as db:
            requested = int(self.s.setting(db, 'rebalance_requested', '0'))
            completed = int(self.s.setting(db, 'rebalance_completed', '0'))
            group = self.s.setting(db, 'group')
            if (requested <= completed or not group or self.s.setting(db, 'bot_paused', '0') == '1'
                    or float(self.s.setting(db, 'rebalance_retry_at', '0')) > time.time()):
                return False
            lead_list = dict(self.s.active_list(db))
            users = self.candidates(db)
            admin_id = int(self.s.setting(db, 'rebalance_admin', '0'))
        # Each network request is timeout-bounded by Telegram.call. This work
        # has its own coordinator; a failed membership check cannot stall callers.
        with concurrent.futures.ThreadPoolExecutor(max_workers=16, thread_name_prefix='lead-membership') as pool:
            checks = {u['id']: pool.submit(self.bot.distribution_exclusion, group, u['telegram_id']) for u in users}
            eligible = [uid for uid, result in checks.items() if result.result() is None]
        with self.s.tx() as db:
            if (int(self.s.setting(db, 'rebalance_requested', '0')) != requested
                    or self.s.setting(db, 'group') != group
                    or self.s.active_list(db)['id'] != lead_list['id']
                    or self.s.setting(db, 'bot_paused', '0') == '1'
                    or self.fingerprint(self.candidates(db)) != self.fingerprint(users)):
                return False  # Membership/selection changed during network IO; retry fresh.
            admin = db.execute('SELECT * FROM users WHERE id=?', (admin_id,)).fetchone()
            if not admin or admin['telegram_id'] not in self.bot.admins:
                self.s.put(db, 'rebalance_completed', requested)
                return True
            allocations, changed = self.s.rebalance(db, eligible, admin_id) if eligible else ([], 0)
            self.s.put(db, 'rebalance_completed', requested)
            self.s.put(db, 'rebalance_retry_at', 0)
            total = sum(count for _, count in allocations)
            self.s.send(db, admin['telegram_id'],
                        f"Automatic balance complete · {lead_list['name']}\n"
                        f"{total:,} untouched leads across {len(eligible)} eligible callers. {changed:,} reservations changed.\n"
                        "Current leads, calls, callbacks, notes and worked leads kept their owners. Use /queues.")
        self.bot.delivery_wakeup.set()
        return True

    def loop(self, stop):
        while not stop.is_set():
            try:
                self.once()
            except Exception as error:
                delay = max(5, getattr(error, 'retry_after', 0))
                with self.s.tx() as db:
                    self.s.put(db, 'rebalance_retry_at', time.time() + delay)
                LOG.warning('Automatic balance delayed (%s); queues unchanged, retry scheduled', type(error).__name__)
            stop.wait(1)
