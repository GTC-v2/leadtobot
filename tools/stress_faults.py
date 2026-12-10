"""Offline fault and history-size checks; no live bot or lead files accessed."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from stress_test import Harness, summary, Bot, Store


def contact_limit():
    with tempfile.TemporaryDirectory() as directory:
        h = Harness(directory, 10)
        h.start()
        try:
            h.phase()
            h.api.contact_fail = True
            updates = []
            with h.s.read() as db:
                for u in h.users:
                    lead = h.s.current(db, u)
                    updates.append(h.message(u['telegram_id'], callback=f"phone:{lead['id']}:{lead['version']}:0"))
            h.bot.receive_updates(updates)
            def cooled():
                with h.s.read() as db:
                    return float(h.s.setting(db, 'telegram_contact_pause_until', '0')) > time.time()
            h.wait(cooled)
            h.wait(h.inbox_empty)
            h.phase(outcome=True); h.phase()
            h.integrity(10)
            with h.s.read() as db:
                assert float(h.s.setting(db, 'telegram_send_pause_until', '0')) < time.time()
            return {'result':'pass', 'private_replies':summary(h.api.latencies),
                    'contact_cooldown_does_not_block_text':True}
        finally:
            h.close()


def slow_caller():
    with tempfile.TemporaryDirectory() as directory:
        h = Harness(directory, 10)
        h.api.slow_user = 101
        h.start()
        try:
            h.phase()
            values = sorted(h.api.latencies)
            assert len(values) == 10 and values[-2] < 2, values
            h.integrity()
            return {'result':'pass', 'nine_other_replies_max_s':round(values[-2],3),
                    'slowest_reply_s':round(values[-1],3), 'membership_delay_s':2}
        finally:
            h.close()


def hard_crash():
    with tempfile.TemporaryDirectory() as directory:
        h = Harness(directory, 10, delay=.01)
        updates = []
        with h.s.tx() as db:
            for u in h.users:
                lead = h.s.next(db, u)
                updates.append(h.message(u['telegram_id'], callback=f"no_answer:{lead['id']}:{lead['version']}"))
        updates += [h.message(u['telegram_id'], '/next') for _ in range(99) for u in h.users]
        h.bot.receive_updates(updates)
        code = "import sys,threading; from tools.stress_test import Bot,Store,SimulatedTelegram; Bot(Store(sys.argv[1]),SimulatedTelegram(.01),{100}).request_loop(threading.Event())"
        proc = subprocess.Popen([sys.executable, '-c', code, str(h.path)], cwd=Path(__file__).resolve().parents[1], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        def some_processed():
            with h.s.read() as db:
                return db.execute('SELECT count(*) FROM updates WHERE id>=?',(updates[0]['update_id'],)).fetchone()[0] >= 20
        try:
            h.wait(some_processed,timeout=20)
            assert proc.poll() is None
            proc.kill();proc.wait(timeout=5)
        finally:
            if proc.poll() is None:proc.kill();proc.wait(timeout=5)
        with h.s.read() as db:
            pending = db.execute('SELECT count(*) FROM inbox').fetchone()[0]
        assert 0 < pending < 1000
        h.bot = Bot(Store(h.path),h.api,{100})
        start = time.perf_counter()
        h.start(delivery=False)
        try:
            h.wait(h.inbox_empty,timeout=60)
            h.integrity(10)
            with h.s.read() as db:
                processed = db.execute('SELECT count(*) FROM updates WHERE id>=?',(updates[0]['update_id'],)).fetchone()[0]
                assigned = db.execute("SELECT count(*) FROM events WHERE kind='assigned'").fetchone()[0]
                assert processed == 1000 and assigned == 20
            return {'result':'pass', 'process_forcibly_killed':True, 'pending_at_kill':pending,
                    'total_requests_processed_once':processed, 'outcomes_recorded_once':10,
                    'resume_s':round(time.perf_counter()-start,2),
                    'scope':'request and DB recovery; delivery disabled; ambiguous network sends may repeat'}
        finally:
            h.close()


def large_history():
    with tempfile.TemporaryDirectory() as directory:
        h = Harness(directory, 10, delay=0)
        with h.s.tx() as db:
            db.executemany('INSERT INTO outbox(chat_id,payload,sent) VALUES(?,?,?)',
                           [(-100123, '{"text":"Synthetic historical log"}',time.time())]*100000)
            db.executemany('INSERT INTO outbox(chat_id,payload) VALUES(?,?)',
                           [(-100123, '{"text":"Synthetic waiting log"}')]*10000)
            for u in h.users:h.s.send(db,u['telegram_id'],'Synthetic private reply')
        times=[]
        for _ in range(10):
            start=time.perf_counter();rows,group=h.bot.outbox_rows();times.append(time.perf_counter()-start)
            assert sum(r['chat_id']>100 for r in rows)==10
        return {'result':'pass', 'historical_sent_messages':100000, 'pending_group_messages':10000,
                'outbox_selection':summary(times), 'all_ten_private_chats_selected':True}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args();report={}
    for name,fn in [('contact_rate_limit',contact_limit),('slow_caller',slow_caller),('hard_crash',hard_crash),('large_history',large_history)]:
        report[name]=fn();print(name,json.dumps(report[name]),flush=True)
        args.output.write_text(json.dumps(report,indent=2))

if __name__=='__main__':main()
