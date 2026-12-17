import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gphotos_backup as gb  # noqa: E402
import media_config as mc  # noqa: E402
import takeout_sync as ts  # noqa: E402
from test_takeout_sync import FAKE_RCLONE, sidecar  # noqa: E402


class ConfigTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.cfg_file = self.dir / "settings" / "config.json"
        self._old = os.environ.get("MEDIA_BACKUP_CONFIG")
        os.environ["MEDIA_BACKUP_CONFIG"] = str(self.cfg_file)

    def tearDown(self):
        if self._old is None:
            os.environ.pop("MEDIA_BACKUP_CONFIG", None)
        else:
            os.environ["MEDIA_BACKUP_CONFIG"] = self._old
        self.tmp.cleanup()

    def quiet(self, fn, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = fn(*args)
        return code, out.getvalue()


class SettingsFileTests(ConfigTestCase):
    def test_set_get_show(self):
        code, _ = self.quiet(mc.main, ["set", f"dest={self.dir}/lib", "delete_remote=yes",
                                       "live_videos=separate"])
        self.assertEqual(code, 0)
        data = json.loads(self.cfg_file.read_text())
        self.assertEqual(data, {"dest": str(self.dir / "lib"), "delete_remote": True,
                                "live_videos": "separate"})
        self.assertEqual(self.quiet(mc.main, ["get", "delete_remote"])[1].strip(), "true")
        self.assertEqual(self.quiet(mc.main, ["get", "staging"])[1].strip(), "")
        self.assertIn("live_videos    separate", self.quiet(mc.main, ["show"])[1])

    def test_rejects_bad_values(self):
        for item in ["live_videos=sometimes", "delete_remote=maybe", "colour=blue", "dest"]:
            code, out = self.quiet(mc.main, ["set", item])
            self.assertEqual(code, 1, item)
            self.assertIn("error:", out)
        self.assertFalse(self.cfg_file.exists())

    def test_invalid_json_is_reported(self):
        self.cfg_file.parent.mkdir(parents=True)
        self.cfg_file.write_text("{not json")
        with self.assertRaises(mc.ConfigError):
            mc.load()
        self.assertEqual(self.quiet(gb.main, ["verify"])[0], 2)

    def test_resolve_dest(self):
        lib = self.dir / "lib"
        explicit = self.dir / "other"
        self.assertEqual(mc.resolve_dest(explicit, {"dest": str(lib)}), explicit)
        with self.assertRaisesRegex(mc.ConfigError, "no library folder"):
            mc.resolve_dest(None, {})
        with self.assertRaisesRegex(mc.ConfigError, "drive is mounted"):
            mc.resolve_dest(None, {"dest": str(lib)})
        mc.mark_library(lib)
        self.assertEqual(mc.resolve_dest(None, {"dest": str(lib)}), lib)


class ScriptDefaultsTests(ConfigTestCase):
    def setUp(self):
        super().setUp()
        self.lib, self.staging, self.drive = (self.dir / n for n in ("lib", "dl", "drive"))
        for d in (self.staging, self.drive):
            d.mkdir()
        mc.mark_library(self.lib)
        self.rclone = self.dir / "rclone"
        self.rclone.write_text(FAKE_RCLONE.format(python=sys.executable))
        self.rclone.chmod(0o755)
        self.archive = self.drive / "takeout-20261001T080000Z-001.zip"
        with zipfile.ZipFile(self.archive, "w") as zf:
            d = "Takeout/Google Photos/Photos from 2026"
            zf.writestr(f"{d}/IMG_1.HEIC", b"still")
            zf.writestr(f"{d}/IMG_1.HEIC.json", sidecar("IMG_1.HEIC", datetime(2026, 3, 4, 12)))
            zf.writestr(f"{d}/IMG_1.MOV", b"motion")
        t = (datetime.now() - timedelta(hours=30)).timestamp()
        os.utime(self.archive, (t, t))

    def save(self, **values):
        self.cfg_file.parent.mkdir(parents=True, exist_ok=True)
        self.cfg_file.write_text(json.dumps(values))

    def test_import_uses_configured_library_and_options(self):
        self.save(dest=str(self.lib), live_videos="separate")
        code, _ = self.quiet(gb.main, ["import", str(self.archive)])
        self.assertEqual(code, 0)
        self.assertTrue((self.lib / "LivePhotos/2026/03/IMG_1.MOV").exists())

    def test_command_line_overrides_settings(self):
        self.save(dest=str(self.lib), live_videos="separate")
        other = self.dir / "other"
        code, _ = self.quiet(gb.main, ["import", str(self.archive), "--dest", str(other),
                                       "--live-videos", "keep"])
        self.assertEqual(code, 0)
        self.assertTrue((other / "2026/03/IMG_1.MOV").exists())
        self.assertFalse((self.lib / "2026").exists())

    def test_unmounted_library_stops_import(self):
        self.save(dest=str(self.lib))
        (self.lib / mc.LIBRARY_MARKER).unlink()
        code, out = self.quiet(gb.main, ["import", str(self.archive)])
        self.assertEqual(code, 2)
        self.assertIn("drive is mounted", out)
        self.assertEqual(sorted(p.name for p in self.lib.iterdir()), [])

    def test_sync_runs_from_settings_alone(self):
        self.save(dest=str(self.lib), staging=str(self.staging), remote=str(self.drive),
                  delete_remote=True, live_videos="separate")
        code, out = self.quiet(ts.main, ["sync", "--rclone", str(self.rclone)])
        self.assertEqual(code, 0, out)
        self.assertTrue((self.lib / "2026/03/IMG_1.HEIC").exists())
        self.assertTrue((self.lib / "LivePhotos/2026/03/IMG_1.MOV").exists())
        self.assertFalse(self.archive.exists())          # delete_remote from settings

    def test_sync_no_delete_remote_flag_overrides(self):
        self.save(dest=str(self.lib), staging=str(self.staging), remote=str(self.drive),
                  delete_remote=True)
        code, out = self.quiet(ts.main, ["sync", "--rclone", str(self.rclone),
                                         "--no-delete-remote"])
        self.assertEqual(code, 0, out)
        self.assertTrue(self.archive.exists())

    def test_sync_stops_if_staging_missing(self):
        self.save(dest=str(self.lib), staging=str(self.dir / "gone"), remote=str(self.drive))
        code, out = self.quiet(ts.main, ["sync", "--rclone", str(self.rclone)])
        self.assertEqual(code, 2)
        self.assertIn("doesn't exist", out)
        self.assertFalse((self.dir / "gone").exists())

    def test_sync_without_remote_explains(self):
        self.save(dest=str(self.lib), staging=str(self.staging))
        code, out = self.quiet(ts.main, ["sync", "--rclone", str(self.rclone)])
        self.assertEqual(code, 2)
        self.assertIn("--remote", out)

    def test_rclone_listing_error_is_logged_not_raised(self):
        self.save(dest=str(self.lib), staging=str(self.staging),
                  remote=str(self.dir / "no-such-folder"))
        code, out = self.quiet(ts.main, ["sync", "--rclone", str(self.rclone)])
        self.assertEqual(code, 1)
        self.assertIn("couldn't list", out)
        self.assertNotIn("takeout_sync.py", out)   # no traceback from our own code


if __name__ == "__main__":
    unittest.main()
