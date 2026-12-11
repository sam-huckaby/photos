"""Artifact-validation tests need no torch, network or personal model files."""
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

spec = importlib.util.spec_from_file_location("visual_worker", Path(__file__).with_name("visual-worker.py"))
worker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(worker)


class VisualArtifactTests(unittest.TestCase):
    def artifact(self, directory):
        files = []
        for name in worker.FILES:
            content = ("fixture:" + name).encode()
            (directory / name).write_bytes(content)
            files.append({"name": name, "bytes": len(content),
                          "sha256": hashlib.sha256(content).hexdigest()})
        (directory / "visual-model.json").write_text(json.dumps({
            "model_key": worker.MODEL_KEY, "revision": worker.REVISION, "files": files,
        }))

    def test_requires_complete_pinned_inventory_and_exact_hashes(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            self.artifact(directory)
            worker.verify_model(directory)
            (directory / "vocab.json").write_text("tampered")
            with self.assertRaisesRegex(ValueError, "checksum"):
                worker.verify_model(directory)

    def test_rejects_symlinks_and_wrong_pipeline_revision(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            self.artifact(directory)
            target = directory / "outside"
            (directory / "vocab.json").rename(target)
            (directory / "vocab.json").symlink_to(target)
            with self.assertRaisesRegex(ValueError, "unsafe"):
                worker.verify_model(directory)
            manifest = json.loads((directory / "visual-model.json").read_text())
            manifest["model_key"] = "unapproved-model"
            (directory / "visual-model.json").write_text(json.dumps(manifest))
            with self.assertRaisesRegex(ValueError, "Unsupported"):
                worker.verify_model(directory)


if __name__ == "__main__":
    unittest.main()
