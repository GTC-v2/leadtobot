"""Apply the 1.4.3 note relay fix while preserving local welcome text."""
from datetime import datetime
from pathlib import Path
import ast
import os
import tempfile

PATCHES = {'bot.py': [('BOT_VERSION = "Telegram Lead Desk 1.4.2-mobile-welcome"\n', 'BOT_VERSION = "Telegram Lead Desk 1.4.3-group-notes"\n'), ('Group activity is a short status with your agent name, team ID and lead number. Full contact details and notes stay private. /lead shows your own records; configured admins can inspect any lead. You can add notes during or after a call.\n', 'Group activity is a short status with your agent name, team ID and lead number. Notes are shared in full with the main group. Full contact details stay private. /lead shows your own records; configured admins can inspect any lead. You can add notes during or after a call.\n')], 'store.py': [('            self.send(db, int(group), f"{emoji} {agent_label(user)} {label}{extra} · #{lead[\'id\']}")\n', '            message = f"{emoji} {agent_label(user)} {label}{extra} · #{lead[\'id\']}"\n            if kind == "note":\n                message += "\\n\\n" + detail\n            self.send(db, int(group), message)\n'), ('        self.send(db, user["telegram_id"], f"Note saved privately for lead #{lead[\'id\']}. The group receives a short note-added status. Details: /lead {lead[\'id\']}",\n', '        self.send(db, user["telegram_id"], f"Note saved for lead #{lead[\'id\']} and queued for the main group. Details: /lead {lead[\'id\']}",\n')]}


def main():
    root = Path(__file__).resolve().parent
    changes = {}
    for name, replacements in PATCHES.items():
        path = root / name
        original = path.read_bytes()
        text = original.decode('utf-8-sig').replace('\r\n', '\n')
        updated = text
        for old, new in replacements:
            if updated.count(old) == 1:
                updated = updated.replace(old, new, 1)
            elif updated.count(new) == 1:
                continue
            else:
                raise SystemExit(f'Cannot safely patch {name}: expected code not found. No files changed. This update is for version 1.4.2-mobile-welcome.')
        ast.parse(updated, filename=name)
        if updated != text:
            changes[path] = (original, updated)
    if not changes:
        print('Group notes update is already installed.')
        return
    backup = root / 'backups' / ('group-notes-code-' + datetime.now().strftime('%Y%m%d-%H%M%S-%f'))
    backup.mkdir(parents=True, exist_ok=False)
    for path, (original, _) in changes.items():
        (backup / path.name).write_bytes(original)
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
    print('Installed Telegram Lead Desk 1.4.3-group-notes.')
    print('New notes will include their full text in the main group. Custom welcome text preserved.')
    print(f'Original code backed up in: {backup}')


if __name__ == '__main__':
    main()
