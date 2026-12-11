import importlib.util
import json
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch


def load(name):
    spec=importlib.util.spec_from_file_location(name,Path(__file__).with_name(name+".py"))
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module


release=load("release")
health=load("health_check")
sandbox=load("media_sandbox")
visual_sandbox=load("visual_sandbox")


class DeploymentTests(unittest.TestCase):
    def fixture(self,root,linux=False):
        for name,data in {"Cargo.toml":b"workspace","Cargo.lock":b"locked",
                          "server/src/main.rs":b"fn main() {}",
                          "server/pg_migrations/0005_operations.sql":b"migration",
                          "web/dist/index.html":b"gallery","scripts/build-linux.sh":b"build"}.items():
            path=root/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(data)
        if linux:
            binary=root/"bin/photos";binary.parent.mkdir()
            header=bytearray(64);header[:6]=b"\x7fELF\x02\x01";header[18:20]=(62).to_bytes(2,"little")
            binary.write_bytes(header)
        (root/"release.json").write_text(json.dumps(release.manifest(root)))

    def test_source_bundle_excludes_data_credentials_host_binary_and_is_deterministic(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp).resolve()/"source";root.mkdir();self.fixture(root,True)
            (root/".env").write_text("PRIVATE");(root/"data").mkdir();(root/"data/secret").write_text("PRIVATE")
            (root/"deploy").mkdir();(root/"deploy/local-passwords.env").write_text("PRIVATE")
            first=root.parent/"one.tar.gz";second=root.parent/"two.tar.gz"
            info=release.package(root,first);release.package(root,second)
            self.assertEqual(info["target"],"source");self.assertEqual(first.read_bytes(),second.read_bytes())
            with tarfile.open(first) as archive:
                names=archive.getnames()
                self.assertFalse(any("secret" in n or ".env" in n or "bin/photos" in n for n in names))
            (root/"web/dist/index.html").write_text("tampered")
            with self.assertRaises(ValueError):release.verify(root)

    def test_release_staging_and_schema_rollback_guard(self):
        with tempfile.TemporaryDirectory() as temp:
            base=Path(temp).resolve();root=base/"build";root.mkdir();self.fixture(root,True)
            prefix=base/"install"
            destination=release.stage(root,prefix)
            info=release.verify(destination,linux=True)
            state=base/"state";state.mkdir();(state/"process.lock").touch()
            with patch.object(release.platform,"system",return_value="Linux"),patch.object(release.platform,"machine",return_value="x86_64"),patch.object(release,"current_schema",return_value=("photos",6)):
                with self.assertRaisesRegex(ValueError,"Rollback blocked"):
                    release.activate(prefix,info["id"],state,base/"unused-backup")
            self.assertFalse((prefix/"current").exists())

    def test_health_snapshot_age_is_not_independent_protection(self):
        self.assertFalse(health.problems({"ok":True,"last_full_snapshot_at":995},10,now=1000))
        self.assertTrue(health.problems({"ok":True,"last_full_snapshot_at":900},10,now=1000))
        self.assertTrue(health.problems({"ok":False,"last_full_snapshot_at":995},10,now=1000))

    def test_sandbox_exposes_one_input_and_only_the_cache_output_directory(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp).resolve();originals=root/"originals";cache=root/"cache"
            originals.mkdir();cache.mkdir()
            image=originals/"photo.jpg";image.write_bytes(b"not parsed by this unit test")
            environment={"PHOTOS_ORIGINALS":str(originals),"PHOTOS_CACHE":str(cache),"PHOTOS_DATABASE_URL":"PRIVATE"}
            args=sandbox.command("ffmpeg",["-nostdin","-i",str(image),str(cache/"output.mp4")],environment)
            self.assertIn("--unshare-all",args);self.assertIn("--clearenv",args)
            self.assertIn("/input/media",args);self.assertIn("/output/output.mp4",args)
            self.assertNotIn("PRIVATE"," ".join(args))
            with self.assertRaises(ValueError):
                sandbox.command("ffmpeg",["-i",str(image),str(originals/"overwrite.mp4")],environment)
            image.unlink();image.symlink_to(root/"secret")
            (root/"secret").write_bytes(b"PRIVATE")
            with self.assertRaises(ValueError):
                sandbox.command("ffprobe",["-v","quiet",str(image)],environment)

    def test_visual_sandbox_has_no_state_originals_network_or_inherited_credentials(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp).resolve();venv=root/"venv";(venv/"bin").mkdir(parents=True)
            python=venv/"bin/python";python.write_text("fixture")
            (venv/"pyvenv.cfg").write_text("fixture")
            model=root/"model";model.mkdir();(model/"visual-model.json").write_text("{}")
            cache=root/"cache";cache.mkdir()
            worker=root/"visual-worker.py";worker.write_text("fixture")
            args=visual_sandbox.command(["-u",str(worker),"--model",str(model),"--threads","2","--max-rss-mib","2048"],
                                        {"python":str(python),"cache":str(cache)})
            self.assertIn("--unshare-all",args);self.assertIn("--clearenv",args)
            self.assertIn("/app/visual-worker.py",args)
            self.assertNotIn("--bind",args,"Inference mounts must all be read-only")
            self.assertNotIn("PHOTOS_DATABASE_URL"," ".join(args))


if __name__=="__main__":unittest.main()
