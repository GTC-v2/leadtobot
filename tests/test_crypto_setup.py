import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from bot import Bot, load_env
from setup_crypto_bot import create_config
from store import Store
from test_bot import FakeTelegram


class CryptoSetupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_new_config_preserves_old_files_and_overrides_old_terminal_credentials(self):
        (self.root / '.env').write_text('BOT_TOKEN=111:old\nADMIN_IDS=123\n')
        (self.root / 'data').mkdir()
        old = self.root / 'data/leads.sqlite3'
        old.write_bytes(b'old database bytes')
        config, database = create_config(self.root, '222:new_fake_token', 'Crypto Team', '')
        self.assertNotEqual(database, 'data/leads.sqlite3')
        self.assertEqual(old.read_bytes(), b'old database bytes')
        self.assertEqual((self.root / '.env').read_text(), 'BOT_TOKEN=111:old\nADMIN_IDS=123\n')
        with patch.dict(os.environ, {'BOT_TOKEN': '111:old', 'ADMIN_IDS': '123', 'DATABASE_PATH': str(old)}):
            load_env(config, override=True)
            self.assertEqual(os.environ['BOT_TOKEN'], '222:new_fake_token')
            self.assertEqual(os.environ['ADMIN_IDS'], '')
            self.assertEqual(os.environ['DATABASE_PATH'], database)
            self.assertEqual(os.environ['BOT_DISPLAY_NAME'], 'Crypto Team')

    def test_existing_crypto_configuration_cannot_be_overwritten(self):
        config, _ = create_config(self.root, '222:first_fake_token')
        original = config.read_bytes()
        with self.assertRaises(FileExistsError):
            create_config(self.root, '333:second_fake_token')
        self.assertEqual(config.read_bytes(), original)

    def test_invalid_token_or_admin_creates_no_configuration(self):
        for token, admins in [('invalid', ''), ('222:fake\nADMIN_IDS=123', ''), ('222:fake', '-123'), ('222:fake', 'TEAM-070')]:
            with self.subTest(token=token, admins=admins):
                with self.assertRaises(ValueError):
                    create_config(self.root, token, admin_ids=admins)
                self.assertFalse((self.root / '.env.crypto').exists())

    def test_display_name_cannot_inject_configuration_lines(self):
        config, _ = create_config(self.root, '222:fake', 'Team\nADMIN_IDS=999', '123, 456')
        with patch.dict(os.environ, {}, clear=True):
            load_env(config, override=True)
            self.assertEqual(os.environ['ADMIN_IDS'], '123,456')
            self.assertEqual(os.environ['BOT_DISPLAY_NAME'], 'Team ADMIN_IDS=999')

    def test_new_admin_can_obtain_id_before_approval_and_no_old_members_exist(self):
        store = Store(self.root / 'fresh.sqlite3')
        bot = Bot(store, FakeTelegram(), set())
        def message(update_id, text):
            return {'update_id': update_id, 'message': {'message_id': update_id, 'from': {'id': 987, 'first_name': 'New'},
                    'chat': {'id': 987, 'type': 'private'}, 'text': text}}
        bot.process(message(1, '/id'))
        bot.process(message(2, '/next'))
        with store.read() as db:
            texts = [json.loads(r[0])['text'] for r in db.execute('SELECT payload FROM outbox ORDER BY id')]
            self.assertIn('Your Telegram user ID: 987', texts)
            self.assertIn('Setup mode', texts[-1])
            self.assertEqual(db.execute('SELECT COUNT(*) FROM users').fetchone()[0], 0)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM leads').fetchone()[0], 0)
            self.assertIsNone(store.setting(db, 'group'))
        with patch.dict(os.environ, {'BOT_DISPLAY_NAME': 'Crypto Team'}):
            admin_bot = Bot(store, FakeTelegram(), {987})
            admin_bot.process(message(3, '/start'))
        with store.read() as db:
            self.assertEqual(db.execute('SELECT approved FROM users WHERE telegram_id=987').fetchone()[0], 1)
            text = json.loads(db.execute('SELECT payload FROM outbox ORDER BY id DESC LIMIT 1').fetchone()[0])['text']
            self.assertIn('Welcome to Crypto Team.', text)

    def test_missing_explicit_config_stops_before_database_or_network(self):
        bot_path = Path(__file__).resolve().parents[1] / 'bot.py'
        result = subprocess.run([sys.executable, str(bot_path), '--env-file', 'missing.env'],
                                cwd=self.root, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('configuration file does not exist', result.stderr)
        self.assertFalse((self.root / 'data').exists())

    def test_default_env_keeps_previous_terminal_precedence(self):
        config, _ = create_config(self.root, '222:fake')
        with patch.dict(os.environ, {'BOT_TOKEN': '111:terminal'}):
            load_env(config)
            self.assertEqual(os.environ['BOT_TOKEN'], '111:terminal')


if __name__ == '__main__':
    unittest.main()
