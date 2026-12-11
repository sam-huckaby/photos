import importlib.util
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

spec = importlib.util.spec_from_file_location("restore", Path(__file__).with_name("restore.py"))
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

class RestoreTests(unittest.TestCase):
    def fixture(self, root):
        backup = root / "backup"
        (backup / "originals/lib/asset").mkdir(parents=True)
        (backup / "originals/lib/asset/file").write_bytes(b"precious")
        (backup / "COMPLETE").write_text("full")
        (backup / "originals-manifest.json").write_text(json.dumps([{
            "resource_id": "r", "relative_path": "lib/asset/file", "size": 8,
            "sha256": hashlib.sha256(b"precious").hexdigest()
        }]))
        with sqlite3.connect(backup / "photos.sqlite") as db:
            db.executescript("CREATE TABLE resources(id TEXT,path TEXT); INSERT INTO resources VALUES('r','old');"
                "CREATE TABLE previews(id TEXT); CREATE TABLE jobs(status TEXT,error TEXT,asset_id TEXT,version INTEGER); CREATE TABLE media_tickets(id TEXT);"
                "CREATE TABLE assets(id TEXT,deleted_at INTEGER); CREATE TABLE renditions(asset_id TEXT,version INTEGER,state TEXT);")
        return backup
    def test_restore_verifies_and_rewrites_paths(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); backup = self.fixture(root)
            result = module.restore(backup, root / "state", root / "media", 0)
            self.assertEqual(result["verified_resources"], 1)
            with sqlite3.connect(root / "state/photos.sqlite") as db:
                self.assertEqual(db.execute("SELECT path FROM resources").fetchone()[0], str((root / "media/lib/asset/file").resolve()))
    def test_corruption_is_rejected_before_restore(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); backup = self.fixture(root)
            (backup / "originals/lib/asset/file").write_bytes(b"corrupt!")
            with self.assertRaises(ValueError):
                module.restore(backup, root / "state", root / "media", 0)
            self.assertFalse((root / "state").exists())
    def test_nonempty_destination_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); backup = self.fixture(root)
            state = root / "state"; state.mkdir(); (state / "user-work").write_text("keep")
            with self.assertRaises(ValueError):
                module.restore(backup, state, root / "media", 0)
            self.assertEqual((state / "user-work").read_text(), "keep")

if __name__ == "__main__":
    unittest.main()
