import contextlib
import io
from pathlib import Path
import tempfile
import unittest

from bot import InstanceLock
from setup_leadbot import create_config
from remove_old_database import remove_database
from store import Store


class FreshSetupTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);(self.root/'data').mkdir()

    def test_fresh_configuration_has_no_reused_database_or_admin(self):
        (self.root/'.env.crypto').write_text('ADMIN_IDS=999\nDATABASE_PATH=data/old.sqlite3\n')
        config,database=create_config(self.root,'123456:example_token')
        content=config.read_text()
        self.assertIn('BOT_USERNAME=leadgenerationalbot',content)
        self.assertIn('ADMIN_IDS=\n',content);self.assertNotIn('old.sqlite3',content)
        store=Store(self.root/database)
        with store.read() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM users').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM leads').fetchone()[0],0)
            self.assertIsNone(store.setting(db,'group'))
        with self.assertRaises(FileExistsError):create_config(self.root,'456789:different_token')

    def seed(self):
        path=self.root/'data'/'old.sqlite3';Store(path)
        (self.root/'.env.crypto').write_text('DATABASE_PATH=data/old.sqlite3\n')
        return path

    def test_preview_preserves_database_then_apply_removes_only_selected_file(self):
        path=self.seed();backup=self.root/'data'/'saved.sqlite3';backup.write_bytes(b'backup')
        with contextlib.redirect_stdout(io.StringIO()):
            remove_database(self.root,'.env.crypto','old.sqlite3')
            self.assertTrue(path.exists())
            remove_database(self.root,'.env.crypto','old.sqlite3',True)
        self.assertFalse(path.exists());self.assertEqual(backup.read_bytes(),b'backup')

    def test_wrong_name_and_running_bot_refused(self):
        path=self.seed()
        with self.assertRaises(ValueError):remove_database(self.root,'.env.crypto','wrong.sqlite3',True)
        with InstanceLock(path), self.assertRaises(SystemExit):remove_database(self.root,'.env.crypto','old.sqlite3',True)
        self.assertTrue(path.exists())

    def test_new_bot_database_refused(self):
        path=self.seed();(self.root/'.env.leadbot').write_text('DATABASE_PATH=data/old.sqlite3\n')
        with self.assertRaises(ValueError):remove_database(self.root,'.env.leadbot','old.sqlite3',True)
        self.assertTrue(path.exists())


if __name__=='__main__':unittest.main()
