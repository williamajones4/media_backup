import json
import os
import shutil
import sys
import tempfile
import textwrap
import unittest
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
# Never read the real settings file of the machine running the tests.
os.environ["MEDIA_BACKUP_CONFIG"] = os.path.join(tempfile.gettempdir(), "media_backup-tests-no-config.json")
import takeout_sync as ts  # noqa: E402

# A stand-in for rclone: "remote" paths are folders on local disk.
FAKE_RCLONE = textwrap.dedent('''\
    #!{python}
    import json, os, shutil, sys
    from datetime import datetime, timezone
    args = sys.argv[1:]
    cmd = args.pop(0)
    files = None
    if "--files-from" in args:
        i = args.index("--files-from")
        files = [l.strip() for l in open(args[i + 1]) if l.strip()]
        del args[i:i + 2]
    args = [a for a in args if not a.startswith("--")]
    if cmd == "lsjson":
        root = args[0]
        out = []
        for n in sorted(os.listdir(root)):
            p = os.path.join(root, n)
            if os.path.isfile(p):
                mt = datetime.fromtimestamp(os.path.getmtime(p), timezone.utc)
                out.append({{"Path": n, "Name": n, "Size": os.path.getsize(p),
                            "ModTime": mt.strftime("%Y-%m-%dT%H:%M:%S.123456789Z")}})
        print(json.dumps(out))
    elif cmd == "copy":
        os.makedirs(args[1], exist_ok=True)
        for n in files:
            shutil.copy2(os.path.join(args[0], n), os.path.join(args[1], n))
    elif cmd == "delete":
        for n in files:
            os.remove(os.path.join(args[0], n))
''')


def sidecar(title, when):
    return json.dumps({"title": title,
                       "photoTakenTime": {"timestamp": str(int(when.timestamp()))}})


class ScheduleTests(unittest.TestCase):
    def ids(self, *dates):
        return [d.strftime("%Y%m%dT%H%M%SZ") for d in dates]

    def test_add_months_clamps(self):
        d = datetime(2026, 12, 31, tzinfo=timezone.utc)
        self.assertEqual(ts.add_months(d, 2), datetime(2027, 2, 28, tzinfo=timezone.utc))

    def test_infers_schedule_and_next_export(self):
        start = datetime(2026, 1, 10, 8, 0, tzinfo=timezone.utc)
        exports = self.ids(start, start + timedelta(days=60, hours=3),
                           datetime(2026, 5, 11, 9, 0, tzinfo=timezone.utc))
        s = ts.infer_schedule(exports)
        self.assertEqual(s.start, start)
        self.assertEqual(len(s.exports), 3)
        self.assertEqual(s.next_expected, datetime(2026, 7, 10, 8, 0, tzinfo=timezone.utc))
        self.assertEqual(s.ends, datetime(2026, 11, 10, 8, 0, tzinfo=timezone.utc))

    def test_one_off_export_then_new_schedule(self):
        manual = datetime(2025, 6, 1, tzinfo=timezone.utc)
        start = datetime(2026, 3, 1, tzinfo=timezone.utc)
        s = ts.infer_schedule(self.ids(manual, start))
        self.assertEqual(s.start, start)
        self.assertEqual(s.next_expected, datetime(2026, 5, 1, tzinfo=timezone.utc))

    def test_expired_schedule_warns(self):
        start = datetime(2024, 1, 1, tzinfo=timezone.utc)
        exports = self.ids(*[ts.add_months(start, 2 * i) for i in range(6)])
        lines = ts.describe_schedule(ts.infer_schedule(exports), datetime.now(timezone.utc))
        self.assertTrue(any("run out" in l for l in lines))


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.drive, self.staging, self.dest = d / "drive", d / "staging", d / "library"
        self.drive.mkdir()
        self.rclone = d / "rclone"
        self.rclone.write_text(FAKE_RCLONE.format(python=sys.executable))
        self.rclone.chmod(0o755)

    def tearDown(self):
        self.tmp.cleanup()

    def add_archive(self, name, files, age_hours):
        path = self.drive / name
        with zipfile.ZipFile(path, "w") as zf:
            for arc, data in files.items():
                zf.writestr("Takeout/Google Photos/" + arc, data)
        t = (datetime.now() - timedelta(hours=age_hours)).timestamp()
        os.utime(path, (t, t))

    def run_sync(self, *extra):
        return ts.main(["sync", "--remote", str(self.drive), "--staging", str(self.staging),
                        "--dest", str(self.dest), "--rclone", str(self.rclone), *extra])

    def test_sync_imports_complete_exports_only(self):
        taken = datetime(2026, 3, 4, 12)
        # Complete export, split over two archives (sidecar in the second one).
        self.add_archive("takeout-20261001T080000Z-001.zip",
                         {"Photos from 2026/a.jpg": b"A"}, age_hours=30)
        self.add_archive("takeout-20261001T080000Z-002.zip",
                         {"Photos from 2026/a.jpg.json": sidecar("a.jpg", taken)}, age_hours=29)
        # Export still uploading: its newest part is only 10 minutes old.
        self.add_archive("takeout-20261201T080000Z-001.zip",
                         {"Photos from 2026/b.jpg": b"B"}, age_hours=0.2)
        self.add_archive("notes.txt", {}, age_hours=50)

        self.assertEqual(self.run_sync("--delete-remote"), 0)
        self.assertEqual((self.dest / "2026/03/a.jpg").read_bytes(), b"A")
        self.assertFalse(list(self.dest.rglob("b.jpg")))
        self.assertEqual(sorted(p.name for p in self.drive.iterdir()),
                         ["notes.txt", "takeout-20261201T080000Z-001.zip"])
        state = json.loads((self.staging / ts.STATE_FILE).read_text())
        self.assertEqual(list(state), ["20261001T080000Z"])
        self.assertFalse((self.staging / "20261001T080000Z").exists())

        # Later the second export has settled and gets imported.
        t = (datetime.now() - timedelta(hours=5)).timestamp()
        os.utime(self.drive / "takeout-20261201T080000Z-001.zip", (t, t))
        self.assertEqual(self.run_sync(), 0)
        self.assertTrue(list(self.dest.rglob("b.jpg")))
        self.assertEqual(len(json.loads((self.staging / ts.STATE_FILE).read_text())), 2)
        self.assertEqual(ts.main(["status", "--staging", str(self.staging),
                                  "--remote", str(self.drive),
                                  "--rclone", str(self.rclone)]), 0)

    def test_dry_run_downloads_nothing(self):
        self.add_archive("takeout-20261001T080000Z-001.zip",
                         {"Photos from 2026/a.jpg": b"A"}, age_hours=30)
        self.assertEqual(self.run_sync("--dry-run"), 0)
        self.assertFalse(self.dest.exists())
        self.assertFalse((self.staging / ts.STATE_FILE).exists())


@unittest.skipUnless(shutil.which("rclone"), "rclone not installed")
class RealRcloneTests(SyncTests):
    """Run the sync tests again with the real rclone, using local folders as the remote."""
    def setUp(self):
        super().setUp()
        self.rclone = Path(shutil.which("rclone"))


if __name__ == "__main__":
    unittest.main()
