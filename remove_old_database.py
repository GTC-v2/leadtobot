"""Explicit offline deletion of a selected old database, never automatic at startup."""
import argparse
from contextlib import closing
from pathlib import Path
import sqlite3

from bot import InstanceLock


def remove_database(root, env_file, expected_name, apply=False):
    root = Path(root).resolve()
    config = root / env_file
    values = {}
    for line in config.read_text(encoding='utf-8-sig').splitlines():
        if '=' in line and not line.lstrip().startswith('#'):
            key, value = line.split('=', 1)
            values[key.strip()] = value.strip().strip('"').strip("'")
    if not values.get('DATABASE_PATH'):
        raise ValueError('Selected configuration must define DATABASE_PATH.')
    path = (root / values['DATABASE_PATH']).resolve()
    if path.name != expected_name or path.parent != (root/'data').resolve():
        raise ValueError('Database must be directly inside this project data folder and match --expect-name.')
    if config.name == '.env.leadbot' or path.name.startswith('leadgenerational-'):
        raise ValueError('Refusing to delete the new bot database with this old-database helper.')
    if not path.is_file():
        raise ValueError('Old database not found. Nothing deleted.')
    with InstanceLock(path):
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not {'users','leads','settings'} <= tables:
                raise ValueError('This is not a recognized lead bot database.')
            counts = (db.execute('SELECT COUNT(*) FROM users').fetchone()[0], db.execute('SELECT COUNT(*) FROM leads').fetchone()[0])
        print(f'Old database: {path}\nAccounts: {counts[0]}; leads: {counts[1]}')
        if not apply:
            print('Preview only. Add --apply to permanently delete this database and its WAL/SHM sidecars.')
            return
        for suffix in ('-wal','-shm',''):
            Path(str(path) + suffix).unlink(missing_ok=True)
        print('Old database deleted. Existing backup files and configuration files were not changed.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--env-file', required=True)
    parser.add_argument('--expect-name', required=True)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    try:
        remove_database(Path(__file__).resolve().parent, args.env_file, args.expect_name, args.apply)
    except (ValueError, OSError, sqlite3.Error) as error:
        raise SystemExit(f'Deletion stopped: {error}') from None


if __name__ == '__main__':
    main()
