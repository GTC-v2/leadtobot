"""Create an isolated, empty configuration for the new leadgenerationalbot."""
from datetime import datetime, timezone
from getpass import getpass
from pathlib import Path
import re
import uuid


def create_config(root, token, admin_ids='', name='leadgenerationalbot'):
    root = Path(root)
    token = token.strip()
    if not re.fullmatch(r'[0-9]+:[A-Za-z0-9_-]+', token):
        raise ValueError('Invalid BotFather token format.')
    ids = [part.strip() for part in admin_ids.split(',') if part.strip()]
    if any(not value.isascii() or not value.isdecimal() or int(value) <= 0 for value in ids):
        raise ValueError('Admin IDs must be positive numeric IDs, separated by commas.')
    name = name.strip().lstrip('@')
    if not re.fullmatch(r'[A-Za-z0-9_]{5,32}', name) or not name.lower().endswith('bot'):
        raise ValueError('Use the actual bot username ending in bot.')
    stamp = datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')
    database = f'data/leadgenerational-{stamp}-{uuid.uuid4().hex[:12]}.sqlite3'
    config = root / '.env.leadbot'
    with config.open('x', encoding='utf-8', newline='\n') as handle:
        handle.write(f'BOT_TOKEN={token}\nBOT_USERNAME={name}\nBOT_DISPLAY_NAME={name}\n')
        handle.write(f'ADMIN_IDS={",".join(ids)}\nDATABASE_PATH={database}\n')
        handle.write('TEAM_TIMEZONE=Europe/London\nDEFAULT_COUNTRY_CODE=44\n')
    return config, database


def main():
    root = Path(__file__).resolve().parent
    if (root / '.env.leadbot').exists():
        raise SystemExit('.env.leadbot already exists. Nothing overwritten. Edit it to continue.')
    print('New bot setup: starts with no leads, members or group binding.')
    try:
        token = getpass('New BotFather token (hidden): ')
        admins = input('New admin Telegram ID(s), or Enter to obtain /id after startup: ')
        config, database = create_config(root, token, admins)
    except (ValueError, OSError, EOFError, KeyboardInterrupt) as error:
        raise SystemExit(f'Setup stopped: {type(error).__name__}. Check your input; no existing configuration overwritten.') from None
    print(f'Created {config.name}. Fresh database path: {database}')
    print(r'Start: .\.venv\Scripts\python.exe bot.py --env-file .env.leadbot')
    print('If ADMIN_IDS is blank: send /id privately, stop, add the ID to .env.leadbot and restart.')
    print('Add the bot to the new group as administrator, then /bindgroup@leadgenerationalbot.')


if __name__ == '__main__':
    main()
