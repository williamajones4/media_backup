import base64
import contextlib
import csv
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
# Never read the real settings file of the machine running the tests.
os.environ["MEDIA_BACKUP_CONFIG"] = os.path.join(tempfile.gettempdir(), "media_backup-tests-no-config.json")
import gphotos_backup as gb  # noqa: E402

ROOT = "Takeout/Google Photos"


def sidecar(title, ts, lat=0.0, lon=0.0):
    return json.dumps({
        "title": title,
        "photoTakenTime": {"timestamp": str(ts)},
        "creationTime": {"timestamp": "1700000000"},
        "geoData": {"latitude": lat, "longitude": lon, "altitude": 0.0},
    }).encode()


def ts(y, m, d):
    return int(datetime(y, m, d, 12).timestamp())


class FindSidecarTests(unittest.TestCase):
    def check(self, jsons, media, expected_title):
        found = gb.find_sidecar({j: {"title": t} for j, t in jsons.items()}, media)
        self.assertEqual(found and found["title"], expected_title)

    def test_plain(self):
        self.check({"IMG_1.jpg.json": "IMG_1.jpg"}, "IMG_1.jpg", "IMG_1.jpg")

    def test_supplemental(self):
        self.check({"IMG_1.jpg.supplemental-metadata.json": "IMG_1.jpg"}, "IMG_1.jpg", "IMG_1.jpg")

    def test_supplemental_truncated(self):
        self.check({"IMG_20190704_153000123.jpg.supplemental-met.json": "x"},
                   "IMG_20190704_153000123.jpg", "x")

    def test_long_name_truncated(self):
        media = "a_really_long_original_filename_from_camera_x.jpg"   # 49 chars
        self.check({media[:46] + ".json": "x"}, media, "x")

    def test_duplicate_number(self):
        jsons = {"IMG.jpg.json": "first", "IMG.jpg(1).json": "second",
                 "IMG.jpg.supplemental-metadata(2).json": "third"}
        self.check(jsons, "IMG.jpg", "first")
        self.check(jsons, "IMG(1).jpg", "second")
        self.check(jsons, "IMG(2).jpg", "third")

    def test_edited(self):
        self.check({"IMG.jpg.json": "IMG.jpg"}, "IMG-edited.jpg", "IMG.jpg")

    def test_live_photo_video(self):
        self.check({"IMG_9.HEIC.json": "IMG_9.HEIC"}, "IMG_9.MP4", "IMG_9.HEIC")

    def test_no_false_prefix_match(self):
        self.check({"IMG_123.json": "IMG_123.png"}, "IMG_1234.jpg", None)

    def test_filename_date(self):
        self.assertEqual(gb.filename_timestamp("PXL_20210305_101112.jpg"),
                         int(datetime(2021, 3, 5, 10, 11, 12).timestamp()))
        self.assertIsNone(gb.filename_timestamp("DSC_0001.jpg"))


class ImportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.dest = self.dir / "library"

    def tearDown(self):
        self.tmp.cleanup()

    def make_zip(self, name, files):
        path = self.dir / name
        with zipfile.ZipFile(path, "w") as zf:
            for arc, data in files.items():
                zf.writestr(arc, data)
        return path

    def make_tgz(self, name, files):
        path = self.dir / name
        with tarfile.open(path, "w:gz") as tf:
            for arc, data in files.items():
                info = tarfile.TarInfo(arc)
                info.size = len(data)
                tf.addfile(info, io.BytesIO(data))
        return path

    def test_full_import(self):
        # Sidecar for a.jpg lives in the *second* archive, as Takeout sometimes does.
        z1 = self.make_zip("takeout-001.zip", {
            f"{ROOT}/Photos from 2019/a.jpg": b"photo-a",
            f"{ROOT}/Photos from 2019/b.jpg": b"photo-b",
            f"{ROOT}/Photos from 2019/b.jpg.json": sidecar("b.jpg", ts(2019, 7, 4)),
            f"{ROOT}/Holiday/b.jpg": b"photo-b",            # same photo in an album
            f"{ROOT}/Holiday/b.jpg.json": sidecar("b.jpg", ts(2019, 7, 4)),
            f"{ROOT}/Holiday/metadata.json": b'{"title": "Holiday"}',
            f"{ROOT}/Trash/c.jpg": b"deleted",
        })
        z2 = self.make_tgz("takeout-002.tgz", {
            f"{ROOT}/Photos from 2019/a.jpg.supplemental-metadata.json":
                sidecar("a.jpg", ts(2019, 1, 2)),
            f"{ROOT}/Photos from 2020/IMG_20200315_090000.jpg": b"photo-d",
            f"{ROOT}/Photos from 2020/mystery.png": b"photo-e",
        })
        stats = gb.import_media([z1, z2], self.dest)

        self.assertEqual((stats.seen, stats.copied, stats.duplicates, stats.undated),
                         (5, 4, 1, 1))
        a = self.dest / "2019/01/a.jpg"
        self.assertEqual(a.read_bytes(), b"photo-a")
        self.assertEqual(int(a.stat().st_mtime), ts(2019, 1, 2))
        self.assertTrue((self.dest / "2019/01/a.jpg.json").exists())
        self.assertTrue((self.dest / "2019/07/b.jpg").exists())
        self.assertTrue((self.dest / "2020/03/IMG_20200315_090000.jpg").exists())
        self.assertTrue((self.dest / "unknown-date/mystery.png").exists())
        self.assertFalse(any(p.name == "c.jpg" for p in self.dest.rglob("*")))

        db = sqlite3.connect(self.dest / gb.DB_NAME)
        self.assertEqual(db.execute("SELECT album FROM album").fetchall(), [("Holiday",)])
        db.close()

        # Re-running is incremental and album links work.
        again = gb.import_media([z1, z2], self.dest)
        self.assertEqual((again.copied, again.duplicates), (0, 5))
        self.assertEqual(gb.build_album_links(self.dest, "symlink"), 1)
        link = self.dest / "Albums/Holiday/b.jpg"
        self.assertEqual(link.read_bytes(), b"photo-b")
        self.assertEqual(gb.verify(self.dest), 0)

    def test_name_collision_different_content(self):
        z = self.make_zip("t.zip", {
            f"{ROOT}/Photos from 2019/x.jpg": b"one",
            f"{ROOT}/Photos from 2019/x.jpg.json": sidecar("x.jpg", ts(2019, 5, 5)),
            f"{ROOT}/Album/x.jpg": b"two",
            f"{ROOT}/Album/x.jpg.json": sidecar("x.jpg", ts(2019, 5, 5)),
        })
        gb.import_media([z], self.dest)
        self.assertEqual(sorted(p.name for p in (self.dest / "2019/05").glob("*.jpg")),
                         ["x.jpg", "x_1.jpg"])

    def test_extracted_directory_and_verify_detects_corruption(self):
        src = self.dir / "Takeout"
        f = src / "Google Photos" / "Photos from 2018" / "p.jpg"
        f.parent.mkdir(parents=True)
        f.write_bytes(b"pixels")
        (f.parent / "p.jpg.json").write_bytes(sidecar("p.jpg", ts(2018, 8, 8)))
        gb.import_media([src], self.dest)
        stored = self.dest / "2018/08/p.jpg"
        self.assertTrue(stored.exists())
        stored.write_bytes(b"bitrot")
        self.assertEqual(gb.verify(self.dest), 1)


class PlexTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.dest = self.dir / "library"
        self.zip = self.dir / "takeout-20261201T080000Z-001.zip"
        with zipfile.ZipFile(self.zip, "w") as zf:
            d = f"{ROOT}/Photos from 2026"
            zf.writestr(f"{d}/IMG_1.HEIC", b"still")
            zf.writestr(f"{d}/IMG_1.HEIC.json", sidecar("IMG_1.HEIC", ts(2026, 6, 1)))
            zf.writestr(f"{d}/IMG_1.MP4", b"motion")          # Live Photo clip
            zf.writestr(f"{d}/VID_2.MP4", b"real video")      # no matching still
            zf.writestr(f"{d}/VID_2.MP4.json", sidecar("VID_2.MP4", ts(2026, 6, 2)))

    def tearDown(self):
        self.tmp.cleanup()

    def test_keep_is_default(self):
        gb.import_media([self.zip], self.dest)
        self.assertTrue((self.dest / "2026/06/IMG_1.MP4").exists())

    def test_separate_moves_live_clips(self):
        gb.import_media([self.zip], self.dest, live_videos="separate")
        self.assertTrue((self.dest / "LivePhotos/2026/06/IMG_1.MP4").exists())
        self.assertTrue((self.dest / "2026/06/IMG_1.HEIC").exists())
        self.assertTrue((self.dest / "2026/06/VID_2.MP4").exists())

    def test_skip_drops_live_clips(self):
        stats = gb.import_media([self.zip], self.dest, live_videos="skip")
        self.assertEqual(stats.skipped_live, 1)
        self.assertFalse(list(self.dest.rglob("IMG_1.MP4")))

    def test_large_clip_is_not_live(self):
        entry = gb.Entry(gb.PurePosixPath("a/IMG_1.MOV"), gb.LIVE_VIDEO_MAX_BYTES + 1,
                         lambda: None, "x")
        self.assertFalse(gb.is_live_video(entry, {"a": {"img_1"}}))

    def test_plexignore_created_once(self):
        gb.import_media([self.zip], self.dest)
        pi = self.dest / ".plexignore"
        self.assertIn("Albums/*", pi.read_text())
        self.assertIn("LivePhotos/*", pi.read_text())
        pi.write_text("# mine\n")
        gb.import_media([self.zip], self.dest)
        self.assertEqual(pi.read_text(), "# mine\n")

    def test_no_plexignore(self):
        gb.import_media([self.zip], self.dest, plexignore=False)
        self.assertFalse((self.dest / ".plexignore").exists())


class ReportTests(unittest.TestCase):
    EXPORT = datetime(2026, 12, 1, 8, 0, tzinfo=timezone.utc)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.dest = self.dir / "library"

    def tearDown(self):
        self.tmp.cleanup()

    def export(self, files, when=None):
        when = when or self.EXPORT
        path = self.dir / f"takeout-{when:%Y%m%dT%H%M%SZ}-001.zip"
        with zipfile.ZipFile(path, "w") as zf:
            for arc, data in files.items():
                zf.writestr(f"{ROOT}/{arc}", data)
        return path

    def run_report(self, **kw):
        out = io.StringIO()
        kw.setdefault("now", (self.EXPORT + timedelta(days=1)).timestamp())
        with contextlib.redirect_stdout(out):
            code = gb.report(self.dest, **kw)
        return code, out.getvalue()

    def library(self):
        return self.export({
            "Photos from 2026/a.jpg": b"A",
            "Photos from 2026/a.jpg.json": sidecar("a.jpg", ts(2026, 3, 5)),
            "Photos from 2026/b.jpg": b"B",
            "Photos from 2026/b.jpg.json": sidecar("b.jpg", ts(2026, 11, 28)),
            "Photos from 2026/scan.png": b"S",           # no date at all
        })

    def test_export_time_recorded(self):
        gb.import_media([self.library()], self.dest)
        db = sqlite3.connect(self.dest / gb.DB_NAME)
        (export_time, seen, errors), = db.execute(
            "SELECT export_time, seen, errors FROM import_run")
        self.assertEqual((export_time, seen, errors), (int(self.EXPORT.timestamp()), 3, 0))
        self.assertEqual(db.execute("SELECT COUNT(*) FROM run_media").fetchone()[0], 3)
        db.close()

    def test_unverified_is_not_safe(self):
        gb.import_media([self.library()], self.dest)
        code, out = self.run_report()
        self.assertEqual(code, 1)
        self.assertIn("have not been verified", out)
        self.assertIn("do NOT delete", out)

    def test_verified_clean_export_is_safe(self):
        gb.import_media([self.library()], self.dest)
        csv_path = self.dir / "items.csv"
        code, out = self.run_report(do_verify=True, csv_path=csv_path)
        self.assertEqual(code, 0, out)
        cutoff = datetime.fromtimestamp(self.EXPORT.timestamp() - 7 * 86400)
        self.assertIn(f"TAKEN BEFORE {cutoff:%Y-%m-%d}", out)
        self.assertRegex(out, r"2026-03 .* yes")
        self.assertRegex(out, rf"2026-11 .* up to {cutoff:%Y-%m-%d}")
        self.assertIn("unknown-date", out)
        self.assertIn("have no date", out)
        rows = list(csv.DictReader(open(csv_path)))
        safe = {r["original_name"]: r["safe_to_delete"] for r in rows}
        self.assertEqual(safe, {"a.jpg": "yes", "b.jpg": "no", "scan.png": "no"})

    def test_corruption_is_not_safe(self):
        gb.import_media([self.library()], self.dest)
        next(self.dest.rglob("a.jpg")).write_bytes(b"rot")
        code, out = self.run_report(do_verify=True)
        self.assertEqual(code, 1)
        self.assertIn("missing or corrupt", out)

    def test_skipped_live_clips_are_not_safe(self):
        z = self.export({
            "Photos from 2026/IMG_1.HEIC": b"still",
            "Photos from 2026/IMG_1.HEIC.json": sidecar("IMG_1.HEIC", ts(2026, 3, 5)),
            "Photos from 2026/IMG_1.MOV": b"motion",
        })
        gb.import_media([z], self.dest, live_videos="skip")
        code, out = self.run_report(do_verify=True)
        self.assertEqual(code, 1)
        self.assertIn("Live Photo clip(s) were skipped", out)

    def test_stale_export_warns(self):
        gb.import_media([self.library()], self.dest)
        code, out = self.run_report(
            do_verify=True, now=(self.EXPORT + timedelta(days=100)).timestamp())
        self.assertIn("100 days old", out)

    def test_manual_folder_import_does_not_count(self):
        src = self.dir / "Takeout"
        (src / "Google Photos" / "Photos from 2026").mkdir(parents=True)
        (src / "Google Photos" / "Photos from 2026" / "p.jpg").write_bytes(b"P")
        gb.import_media([src], self.dest)
        code, out = self.run_report(do_verify=True)
        self.assertEqual(code, 1)
        self.assertIn("no Takeout export has been imported", out)

    def test_missing_library(self):
        code, out = self.run_report()
        self.assertEqual(code, 2)


# A real 64x48 JPEG with no EXIF data, for tests that run the actual exiftool.
TINY_JPEG = base64.b64decode(
    "/9j/4AAQSkZJRgABAQAAAQABAAD/4gHYSUNDX1BST0ZJTEUAAQEAAAHIAAAAAAQwAABtbnRyUkdCIFhZWiAH4AABAAEAAAAAAABhY3NwAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAQAA9tYAAQAAAADTLQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAlkZXNjAAAA8AAAACRyWFlaAAABFAAAABRnWFlaAAABKAAAABRiWFlaAAABPAAAABR3dHB0AAABUAAAABRyVFJDAAABZAAAAChnVFJDAAABZAAAAChiVFJDAAABZAAAAChjcHJ0AAABjAAAADxtbHVjAAAAAAAAAAEAAAAMZW5VUwAAAAgAAAAcAHMAUgBHAEJYWVogAAAAAAAAb6IAADj1AAADkFhZWiAAAAAAAABimQAAt4UAABjaWFlaIAAAAAAAACSgAAAPhAAAts9YWVogAAAAAAAA9tYAAQAAAADTLXBhcmEAAAAAAAQAAAACZmYAAPKnAAANWQAAE9AAAApbAAAAAAAAAABtbHVjAAAAAAAAAAEAAAAMZW5VUwAAACAAAAAcAEcAbwBvAGcAbABlACAASQBuAGMALgAgADIAMAAxADb/2wBDAAYEBQYFBAYGBQYHBwYIChAKCgkJChQODwwQFxQYGBcUFhYaHSUfGhsjHBYWICwgIyYnKSopGR8tMC0oMCUoKSj/2wBDAQcHBwoIChMKChMoGhYaKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCj/wAARCAAwAEADASIAAhEBAxEB/8QAFQABAQAAAAAAAAAAAAAAAAAAAAb/xAAUEAEAAAAAAAAAAAAAAAAAAAAA/8QAFgEBAQEAAAAAAAAAAAAAAAAAAAUH/8QAFBEBAAAAAAAAAAAAAAAAAAAAAP/aAAwDAQACEQMRAD8AjAFlmwAAAAAAAAAAAAAAAAAAAAAD/9k=")


@unittest.skipUnless(shutil.which("exiftool"), "exiftool not installed")
class ExifToolIntegrationTests(unittest.TestCase):
    def test_write_exif_fills_only_missing_tags(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            dated = d / "dated.jpg"
            dated.write_bytes(TINY_JPEG)
            subprocess.run(["exiftool", "-q", "-overwrite_original",
                            "-DateTimeOriginal=2015:05:05 05:05:05", str(dated)], check=True)
            z = d / "takeout-20261201T080000Z-001.zip"
            when = datetime(2020, 8, 9, 10, 11, 12)
            meta = json.dumps({"title": "plain.jpg",
                               "photoTakenTime": {"timestamp": str(int(when.timestamp()))},
                               "geoData": {"latitude": 51.5, "longitude": -0.12,
                                           "altitude": 0.0}})
            with zipfile.ZipFile(z, "w") as zf:
                zf.writestr(f"{ROOT}/Photos from 2020/plain.jpg", TINY_JPEG)
                zf.writestr(f"{ROOT}/Photos from 2020/plain.jpg.json", meta)
                zf.write(dated, f"{ROOT}/Photos from 2020/dated.jpg")
                zf.writestr(f"{ROOT}/Photos from 2020/dated.jpg.json",
                            sidecar("dated.jpg", ts(2020, 1, 1)))
            dest = d / "lib"
            stats = gb.import_media([z], dest, write_exif=True)
            self.assertEqual(stats.errors, 0)

            def tag(path, name):
                out = subprocess.run(["exiftool", "-s3", "-n", f"-{name}", str(path)],
                                     capture_output=True, text=True, check=True)
                return out.stdout.strip()
            plain = dest / "2020/08/plain.jpg"
            self.assertEqual(tag(plain, "DateTimeOriginal"), "2020:08:09 10:11:12")
            self.assertAlmostEqual(float(tag(plain, "GPSLatitude")), 51.5, places=4)
            self.assertAlmostEqual(float(tag(plain, "GPSLongitude")), -0.12, places=4)
            stored = next(dest.rglob("dated.jpg"))
            self.assertEqual(tag(stored, "DateTimeOriginal"), "2015:05:05 05:05:05")
            self.assertEqual(gb.verify(dest), 0)   # manifest has the post-EXIF hash


if __name__ == "__main__":
    unittest.main()
