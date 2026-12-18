import importlib.util
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path


SOURCE = Path(__file__).with_name("panel-backup.py")
SPEC = importlib.util.spec_from_file_location("panel_backup", SOURCE)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class PanelBackupTests(unittest.TestCase):
    def test_hot_snapshot_is_consistent_and_private(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "panel.sqlite3"
            with closing(sqlite3.connect(db)) as connection:
                connection.execute("PRAGMA journal_mode=WAL")
                connection.execute("CREATE TABLE users (username TEXT PRIMARY KEY, active INTEGER)")
                connection.execute("INSERT INTO users VALUES ('editor', 1)")
                connection.commit()

            snapshot = MODULE.backup(db, root / "backups")
            self.assertTrue(snapshot.is_file())
            if os.name == 'posix':
                self.assertEqual(snapshot.stat().st_mode & 0o777, 0o600)
            with closing(sqlite3.connect(snapshot)) as connection:
                self.assertEqual(connection.execute("SELECT COUNT(*) FROM users").fetchone()[0], 1)

    def test_absent_database_fails_without_creating_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaises(FileNotFoundError):
                MODULE.backup(root / "missing.sqlite3", root / "backups")
            self.assertFalse((root / "backups").exists())


if __name__ == "__main__":
    unittest.main()
