"""Read-only checks. Never polls updates, sends messages or edits lead data."""
import argparse
import os
from pathlib import Path
import sqlite3
import time
from datetime import datetime, timezone
import bot


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--env-file',required=True)
    args=parser.parse_args()
    if not Path(args.env_file).is_file():
        raise SystemExit('Configuration file not found. No changes made.')
    bot.load_env(args.env_file,override=True)
    print('Version:',bot.BOT_VERSION,flush=True)
    api=bot.Telegram(os.getenv('BOT_TOKEN',''))
    identity=None
    for method in ('getMe','getWebhookInfo'):
        start=time.monotonic()
        try:
            result=api.call(method)
            if method=='getMe':
                identity=result
                print('Connected bot: @'+result.get('username','?'),flush=True)
            else:
                print('Webhook configured:',bool(result.get('url')),flush=True)
                print('Telegram pending updates:',result.get('pending_update_count',0),flush=True)
            print(method,'OK:',round(time.monotonic()-start,2),'seconds',flush=True)
        except Exception as error:
            print(method,'FAILED:',type(error).__name__,'code',getattr(error,'code','unknown'),flush=True)
    path=Path(os.getenv('DATABASE_PATH','data/leads.sqlite3')).resolve()
    group=None
    try:
        with sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=3) as db:
            print('Database file:',path.name,flush=True)
            print('Lead status totals:',dict(db.execute('SELECT status,COUNT(*) FROM leads GROUP BY status')),flush=True)
            row=db.execute("SELECT value FROM settings WHERE key='group'").fetchone()
            group=row[0] if row else None
            print('Main group configured:',bool(group),flush=True)
            for key,label in [('telegram_contact_pause_until','Contact cooldown UTC'),('telegram_send_pause_until','All-delivery cooldown UTC'),('receive_short_until','Immediate receive fallback until UTC')]:
                pause=db.execute('SELECT value FROM settings WHERE key=?',(key,)).fetchone()
                until=float(pause[0]) if pause else 0
                print(label,datetime.fromtimestamp(until,timezone.utc).isoformat() if until>time.time() else 'none',flush=True)
            print('Pending outgoing:',db.execute('SELECT COUNT(*) FROM outbox WHERE sent IS NULL AND dead=0').fetchone()[0],flush=True)
            print('Failed outgoing:',db.execute('SELECT COUNT(*) FROM outbox WHERE sent IS NULL AND dead=1').fetchone()[0],flush=True)
            print('Outgoing waiting for retry:',db.execute('SELECT COUNT(*) FROM outbox WHERE sent IS NULL AND dead=0 AND next_try>?',(time.time(),)).fetchone()[0],flush=True)
            tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if 'inbox' in tables:
                print('Pending incoming:',db.execute('SELECT COUNT(*) FROM inbox').fetchone()[0],flush=True)
                print('Incoming waiting for retry:',db.execute('SELECT COUNT(*) FROM inbox WHERE next_try>?',(time.time(),)).fetchone()[0],flush=True)
            latest=db.execute('SELECT MAX(created) FROM updates').fetchone()[0]
            print('Seconds since last saved action:',round(time.time()-latest) if latest else 'none',flush=True)
    except Exception as error:
        print('Database check FAILED:',type(error).__name__,flush=True)
    if group and identity:
        try:
            result=api.call('getChatMember',chat_id=int(group),user_id=identity['id'])
            print('Bot main-group status:',result.get('status','unknown'),flush=True)
        except Exception as error:
            print('Group check FAILED:',type(error).__name__,'code',getattr(error,'code','unknown'),flush=True)
    print('No messages sent, updates consumed or lead data changed.',flush=True)

if __name__=='__main__':
    main()
