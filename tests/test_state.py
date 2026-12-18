from pathlib import Path
import tempfile
import unittest

from t3po.mirror import SetupError
from t3po.state import database


class StateTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name) / "app"

    def test_exclusive_and_private(self):
        with database(self.root) as db:
            db.execute("CREATE TABLE test(n INTEGER)")
            self.assertEqual(self.root.stat().st_mode & 0o777, 0o700)
            self.assertEqual((self.root / "mirror.sqlite3").stat().st_mode & 0o777, 0o600)
            with self.assertRaises(SetupError), database(self.root):
                self.fail("Second process entered")
        with database(self.root) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM test").fetchone()[0], 0)

    def test_reject_symlinked_db_or_directory(self):
        target = self.root.parent / "existing"
        target.mkdir()
        self.root.symlink_to(target, target_is_directory=True)
        with self.assertRaises(SetupError), database(self.root):
            self.fail("Linked directory accepted")
        self.root.unlink()
        self.root.mkdir()
        (self.root / "mirror.sqlite3").symlink_to(target / "private")
        with self.assertRaises(SetupError), database(self.root):
            self.fail("Linked DB accepted")
        self.assertFalse(list(target.iterdir()))
