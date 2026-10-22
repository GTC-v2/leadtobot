"""Install 1.7.0 while retaining local welcome text. Run with the bot stopped."""
import ast
from contextlib import closing
from datetime import datetime
import json
import os
from pathlib import Path
import sqlite3
import tempfile


def main():
    root = Path(__file__).resolve().parent
    patches = json.loads((root / 'senior_transfer_changes.json').read_text(encoding='utf-8'))
    changes = {}
    for name, edits in patches.items():
        path = root / name
        original = path.read_bytes()
        text = original.decode('utf-8-sig').replace('\r\n', '\n')
        updated = text
        for old, new in edits:
            if new in updated:
                continue
            if updated.count(old) != 1:
                raise SystemExit(f'Cannot safely update {name}: code differs from version 1.6.0. No files changed. Send your bot.py and store.py for a tailored patch; do not send .env.')
            updated = updated.replace(old, new, 1)
        ast.parse(updated, filename=name)
        if updated != text:
            changes[path] = (original, updated)
    if not changes:
        print('Version 1.7.0 senior transfer is already installed. Nothing changed.')
        return
    from bot import InstanceLock, load_env
    load_env(root / '.env')
    database = Path(os.getenv('DATABASE_PATH', 'data/leads.sqlite3'))
    if not database.is_absolute():
        database = root / database
    if not database.is_file():
        raise SystemExit(f'Existing database not found: {database}. Nothing changed.')
    with InstanceLock(database):
        backup = root / 'backups' / ('before-senior-transfer-update-' + datetime.now().strftime('%Y%m%d_%H%M%S_%f'))
        backup.mkdir(parents=True, exist_ok=False)
        for path, (original, _) in changes.items():
            (backup / path.name).write_bytes(original)
        with closing(sqlite3.connect(database.resolve().as_uri() + '?mode=rw', uri=True)) as source:
            with closing(sqlite3.connect(backup / 'leads.sqlite3')) as target:
                source.backup(target)
                if target.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
                    raise SystemExit('Backup verification failed. No code changed.')
        try:
            for path, (_, updated) in changes.items():
                temporary = None
                try:
                    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', newline='\n', dir=root, delete=False) as handle:
                        temporary = Path(handle.name)
                        handle.write(updated)
                    os.replace(temporary, path)
                finally:
                    if temporary and temporary.exists():
                        temporary.unlink()
        except BaseException:
            for path, (original, _) in changes.items():
                path.write_bytes(original)
            raise
    print('Installed Telegram Lead Desk 1.7.0-senior-transfer. Custom welcome text preserved.')
    print('End call and Transfer to senior are available after Answered, with call duration saved.')
    print(f'Original code and database backup: {backup}')
    print('Members, leads, group settings, existing notes and queues retained. Restart bot.py to use the update.')


if __name__ == '__main__':
    main()
