#!/usr/bin/env python3
"""Back up a Google Photos library to local disk from Google Takeout exports.

Why Takeout?  Since 31 March 2025 the Google Photos Library API only lets
third-party apps read media *they uploaded themselves*, so no script (rclone,
gphotos-sync, etc.) can download a full library through the API any more.
Google Takeout (https://takeout.google.com) is the supported way to export
everything, but its output is awkward to use directly:

* the export is split over many .zip / .tgz archives,
* dates and GPS live in JSON "sidecar" files rather than in the media,
  and the sidecar names are mangled (truncated, "(1)" moved, etc.),
* every photo in an album appears twice (year folder + album folder),
* file modification times are the export date, not the capture date.

This tool reads the archives in place (no need to extract them first) and
builds a clean, de-duplicated library:

    <dest>/2019/07/IMG_1234.jpg
    <dest>/2019/07/IMG_1234.jpg.json      (original Google metadata)
    <dest>/unknown-date/...               (nothing could date these)
    <dest>/LivePhotos/2019/07/IMG_1234.MP4  (only with --live-videos separate)
    <dest>/.gphotos_backup.sqlite         (manifest: hashes, albums, dates)
    <dest>/.plexignore                    (keeps Plex out of Albums/, LivePhotos/)

It is incremental: run it again on a newer Takeout and only new photos are
copied. Only the Python standard library is required; `exiftool` is used if
you ask for --write-exif.

Usage:
    python3 gphotos_backup.py import ~/Downloads/takeout-*.zip --dest /mnt/backup/photos
    python3 gphotos_backup.py import ~/Takeout --dest /mnt/backup/photos --album-links symlink
    python3 gphotos_backup.py verify --dest /mnt/backup/photos
    python3 gphotos_backup.py report --dest /mnt/backup/photos --verify
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import time
import uuid
import zipfile
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import IO, Callable, Iterator, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))
import media_config  # noqa: E402

MEDIA_EXTS = {
    # images
    ".jpg", ".jpeg", ".jpe", ".png", ".gif", ".webp", ".heic", ".heif", ".avif",
    ".bmp", ".tif", ".tiff", ".ico", ".svg",
    # raw
    ".dng", ".cr2", ".cr3", ".crw", ".nef", ".nrw", ".arw", ".srf", ".sr2",
    ".orf", ".raf", ".rw2", ".pef", ".srw", ".raw",
    # video
    ".mp4", ".m4v", ".mov", ".qt", ".avi", ".mkv", ".webm", ".3gp", ".3g2",
    ".mts", ".m2ts", ".mpg", ".mpeg", ".wmv", ".flv", ".mp",
}
TRASH_DIRS = {"trash", "bin", "papierkorb", "corbeille", "papelera", "cestino"}
YEAR_DIR_RE = re.compile(r"^Photos from (\d{4})$", re.IGNORECASE)
DUP_RE = re.compile(r"^(?P<stem>.*?)\((?P<n>\d+)\)(?P<ext>\.[^.]*)?$")
SUPPLEMENTAL = ".supplemental-metadata"
# Google truncates the sidecar file name to this many characters.
SIDECAR_MAX_LEN = 51
FILENAME_DATE_RE = re.compile(
    r"(?<!\d)((?:19|20)\d{2})[-_.]?(0[1-9]|1[0-2])[-_.]?(0[1-9]|[12]\d|3[01])"
    r"(?:[-_ T.]?([01]\d|2[0-3])[-_.:]?([0-5]\d)[-_.:]?([0-5]\d))?(?!\d)"
)
DB_NAME = ".gphotos_backup.sqlite"
ALBUMS_DIR = "Albums"
LIVE_DIR = "LivePhotos"
UNKNOWN_DIR = "unknown-date"
# Live Photos are exported as a still (HEIC/JPG) plus a short clip with the same name.
LIVE_STILL_EXTS = {".heic", ".heif", ".jpg", ".jpeg"}
LIVE_VIDEO_EXTS = {".mov", ".mp4"}
LIVE_VIDEO_MAX_BYTES = 25 * 1024 * 1024   # a 3-second clip; anything bigger is a real video
VIDEO_EXTS = {
    ".mp4", ".m4v", ".mov", ".qt", ".avi", ".mkv", ".webm", ".3gp", ".3g2",
    ".mts", ".m2ts", ".mpg", ".mpeg", ".wmv", ".flv", ".mp",
}
TAKEOUT_NAME_RE = re.compile(r"takeout-(\d{8}T\d{6}Z)", re.IGNORECASE)
PLEXIGNORE = """\
# Created by gphotos_backup.py. Plex skips anything matching these patterns.
# Delete a line if you want Plex to show that folder.

# Album links point at photos already in the YYYY/MM folders; scanning them
# would show every album photo twice.
Albums/*

# Live Photo motion clips (gphotos_backup.py --live-videos separate)
LivePhotos/*
"""
CHUNK = 1024 * 1024


# --------------------------------------------------------------------------
# Reading Takeout sources (directories, .zip, .tgz/.tar.gz)
# --------------------------------------------------------------------------

@dataclass
class Entry:
    path: PurePosixPath          # path inside the archive / directory
    size: int
    open: Callable[[], IO[bytes]]
    source: str

    @property
    def name(self) -> str:
        return self.path.name

    @property
    def dir(self) -> str:
        return str(self.path.parent)


def iter_source(src: Path) -> Iterator[Entry]:
    """Yield every regular file in a Takeout directory or archive."""
    label = str(src)
    if src.is_dir():
        for root, _dirs, files in os.walk(src):
            for fn in files:
                p = Path(root, fn)
                rel = PurePosixPath(p.relative_to(src).as_posix())
                yield Entry(rel, p.stat().st_size, lambda p=p: open(p, "rb"), label)
    elif zipfile.is_zipfile(src):
        with zipfile.ZipFile(src) as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                yield Entry(PurePosixPath(info.filename), info.file_size,
                            lambda i=info: zf.open(i), label)
    elif tarfile.is_tarfile(src):
        # Streaming mode: each member must be consumed before moving on,
        # which is how the callers below use it.
        with tarfile.open(src, "r|*") as tf:
            for member in tf:
                if not member.isfile():
                    continue
                yield Entry(PurePosixPath(member.name), member.size,
                            lambda m=member: tf.extractfile(m), label)
    else:
        raise ValueError(f"{src}: not a directory, zip or tar archive")


def is_media(name: str) -> bool:
    return os.path.splitext(name)[1].lower() in MEDIA_EXTS


def in_trash(entry: Entry) -> bool:
    return any(part.lower() in TRASH_DIRS for part in entry.path.parent.parts)


# --------------------------------------------------------------------------
# Sidecar (JSON metadata) handling
# --------------------------------------------------------------------------

@dataclass
class SourceIndex:
    sidecars: dict[str, dict[str, dict]]   # folder -> sidecar file name -> JSON
    stills: dict[str, set[str]]            # folder -> lower-case stems of HEIC/JPG files


def index_sources(sources: list[Path], include_trash: bool) -> SourceIndex:
    """Pass 1: read every photo-metadata JSON, keyed by directory then file name,
    and note which still photos exist (to recognise Live Photo clips).

    Takeout may put a photo and its sidecar in *different* archives, so all
    archives are indexed before any media is processed.
    """
    index: dict[str, dict[str, dict]] = defaultdict(dict)
    stills: dict[str, set[str]] = defaultdict(set)
    for src in sources:
        for entry in iter_source(src):
            if not include_trash and in_trash(entry):
                continue
            stem, ext = os.path.splitext(entry.name)
            if ext.lower() in LIVE_STILL_EXTS:
                stills[entry.dir].add(stem.lower())
                continue
            if ext.lower() != ".json" or entry.size > 2_000_000:
                continue
            try:
                with entry.open() as fh:
                    data = json.load(fh)
            except (ValueError, UnicodeDecodeError):
                continue
            if isinstance(data, dict) and "title" in data and (
                "photoTakenTime" in data or "creationTime" in data
            ):
                index[entry.dir][entry.name] = data
    return SourceIndex(index, stills)


def is_live_video(entry: Entry, stills: dict[str, set[str]]) -> bool:
    stem, ext = os.path.splitext(entry.name)
    return (ext.lower() in LIVE_VIDEO_EXTS and entry.size <= LIVE_VIDEO_MAX_BYTES
            and stem.lower() in stills.get(entry.dir, ()))


def _strip_edited(name: str) -> str:
    stem, ext = os.path.splitext(name)
    for suffix in ("-edited", "-bearbeitet", "-modifié", "-editado", "-modificato"):
        if stem.lower().endswith(suffix):
            return stem[: -len(suffix)] + ext
    return name


def find_sidecar(dir_jsons: dict[str, dict], media_name: str) -> Optional[dict]:
    """Find the JSON sidecar for `media_name` among the JSONs of its directory.

    Handles the Takeout naming quirks:
      IMG.jpg          -> IMG.jpg.json | IMG.jpg.supplemental-metadata.json
                          (or either truncated to 51 characters)
      IMG(1).jpg       -> IMG.jpg(1).json | IMG.jpg.supplemental-metadata(1).json
      IMG-edited.jpg   -> sidecar of IMG.jpg
      IMG.MP4 (live photo video) -> sidecar of IMG.HEIC / IMG.JPG
    """
    if not dir_jsons:
        return None

    base, dup = media_name, ""
    m = DUP_RE.match(media_name)
    if m:
        base, dup = m["stem"] + (m["ext"] or ""), f"({m['n']})"

    for b in dict.fromkeys([base, _strip_edited(base)]):
        full = b + SUPPLEMENTAL
        best, best_len = None, -1
        for jname, data in dir_jsons.items():
            stem = jname[:-5]  # drop ".json"
            if dup:
                if not stem.endswith(dup):
                    continue
                stem = stem[: -len(dup)]
            if not stem or not full.startswith(stem):
                continue
            # Google cuts long sidecar names (before adding "(n)"), so a
            # shorter-than-expected prefix is only accepted for long names.
            truncated = len(jname) - len(dup) >= SIDECAR_MAX_LEN - 5
            if len(stem) >= len(b) or truncated:
                if len(stem) > best_len:
                    best, best_len = data, len(stem)
        if best is not None:
            return best

    # Fall back to the "title" field (original upload file name).
    candidates = [base, _strip_edited(base)]
    for b in candidates:
        hits = [d for d in dir_jsons.values() if d.get("title") == b]
        if len(hits) == 1 or (hits and not dup):
            return hits[0]
    # Live-photo videos / renamed extensions: same stem, different extension.
    for b in candidates:
        stem = os.path.splitext(b)[0].lower()
        hits = [d for d in dir_jsons.values()
                if os.path.splitext(str(d.get("title", "")))[0].lower() == stem]
        if len(hits) == 1:
            return hits[0]
    return None


def sidecar_timestamp(data: Optional[dict]) -> Optional[int]:
    if not data:
        return None
    for key in ("photoTakenTime", "creationTime"):
        try:
            ts = int(data[key]["timestamp"])
        except (KeyError, TypeError, ValueError):
            continue
        if ts > 0:
            return ts
    return None


def sidecar_gps(data: Optional[dict]) -> Optional[tuple[float, float, float]]:
    if not data:
        return None
    for key in ("geoData", "geoDataExif"):
        geo = data.get(key) or {}
        lat, lon = geo.get("latitude", 0.0), geo.get("longitude", 0.0)
        if lat or lon:
            return float(lat), float(lon), float(geo.get("altitude", 0.0) or 0.0)
    return None


def filename_timestamp(name: str) -> Optional[int]:
    """Guess a capture time from names like IMG_20190704_153000.jpg (local time)."""
    m = FILENAME_DATE_RE.search(name)
    if not m:
        return None
    parts = [int(x) if x else 0 for x in m.groups()]
    try:
        return int(datetime(*parts).timestamp())
    except (ValueError, OverflowError, OSError):
        return None


# --------------------------------------------------------------------------
# Manifest
# --------------------------------------------------------------------------

SCHEMA = """
CREATE TABLE IF NOT EXISTS media (
    sha256        TEXT PRIMARY KEY,   -- hash of the bytes Google gave us
    file_sha256   TEXT NOT NULL,      -- hash of the stored file (differs if EXIF was written)
    path          TEXT NOT NULL,      -- relative to the backup root
    original_name TEXT NOT NULL,
    taken         INTEGER,            -- unix time, NULL if unknown
    date_source   TEXT,               -- sidecar | filename | none
    size          INTEGER NOT NULL,
    source        TEXT NOT NULL,
    added         INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS album (
    sha256 TEXT NOT NULL REFERENCES media(sha256),
    album  TEXT NOT NULL,
    PRIMARY KEY (sha256, album)
);
CREATE TABLE IF NOT EXISTS import_run (
    id           INTEGER PRIMARY KEY,
    started      INTEGER NOT NULL,
    finished     INTEGER,             -- NULL if the run was interrupted
    export_time  INTEGER,             -- from takeout-YYYYMMDDTHHMMSSZ names, NULL if unknown
    sources      TEXT NOT NULL,       -- JSON list
    seen         INTEGER, copied INTEGER, duplicates INTEGER,
    skipped_live INTEGER, errors INTEGER
);
CREATE TABLE IF NOT EXISTS run_media (   -- every item each run's export contained
    run_id INTEGER NOT NULL REFERENCES import_run(id),
    sha256 TEXT NOT NULL REFERENCES media(sha256),
    PRIMARY KEY (run_id, sha256)
);
"""


def open_db(dest: Path) -> sqlite3.Connection:
    db = sqlite3.connect(dest / DB_NAME)
    db.executescript(SCHEMA)
    return db


# --------------------------------------------------------------------------
# Optional EXIF writing via a persistent exiftool process
# --------------------------------------------------------------------------

class ExifTool:
    def __init__(self) -> None:
        exe = shutil.which("exiftool")
        if not exe:
            try:
                configured = media_config.load().get("exiftool")
            except media_config.ConfigError:
                configured = None
            if configured and os.access(configured, os.X_OK):
                exe = configured
        if not exe:
            raise SystemExit("--write-exif needs exiftool on PATH (https://exiftool.org), "
                             "or its path saved with: python3 media_config.py set exiftool=PATH")
        self.proc = subprocess.Popen(
            [exe, "-stay_open", "True", "-@", "-"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8",
        )

    def fill_missing(self, path: Path, ts: Optional[int],
                     gps: Optional[tuple[float, float, float]]) -> None:
        """Write date/GPS tags only where the file does not already have them."""
        # No -q here: it also suppresses the "{ready}" line we wait for below.
        base = ["-overwrite_original", "-m", "-wm", "cg", "-api", "QuickTimeUTC"]
        args: list[str] = []
        if ts:
            stamp = datetime.fromtimestamp(ts, timezone.utc).astimezone()
            args.append("-AllDates=" + stamp.strftime("%Y:%m:%d %H:%M:%S"))
        if gps:
            lat, lon, alt = gps
            args += [f"-GPSLatitude={abs(lat)}", f"-GPSLatitudeRef={'N' if lat >= 0 else 'S'}",
                     f"-GPSLongitude={abs(lon)}", f"-GPSLongitudeRef={'E' if lon >= 0 else 'W'}"]
            if alt:
                args += [f"-GPSAltitude={abs(alt)}", f"-GPSAltitudeRef={0 if alt >= 0 else 1}"]
        if not args:
            return
        assert self.proc.stdin and self.proc.stdout
        self.proc.stdin.write("\n".join(base + args + [str(path), "-execute"]) + "\n")
        self.proc.stdin.flush()
        while True:
            line = self.proc.stdout.readline()
            if not line:   # exiftool exited instead of answering
                raise OSError(f"exiftool stopped unexpectedly while writing {path}")
            if line.startswith("{ready"):
                break

    def close(self) -> None:
        if self.proc.stdin:
            self.proc.stdin.write("-stay_open\nFalse\n")
            self.proc.stdin.close()
        self.proc.wait(timeout=30)


# --------------------------------------------------------------------------
# Import
# --------------------------------------------------------------------------

def hash_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


def unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    stem, ext = os.path.splitext(path.name)
    n = 1
    while (cand := path.with_name(f"{stem}_{n}{ext}")).exists():
        n += 1
    return cand


def album_of(entry: Entry) -> Optional[str]:
    parent = entry.path.parent.name
    if not parent or YEAR_DIR_RE.match(parent) or parent.lower() in {"google photos", "takeout"}:
        return None
    return parent


@dataclass
class Stats:
    seen: int = 0
    copied: int = 0
    duplicates: int = 0
    no_sidecar: int = 0
    undated: int = 0
    skipped_live: int = 0
    errors: int = 0


def export_time_of(sources: list[Path]) -> Optional[int]:
    """When Google started the export, from names like takeout-20261201T080000Z-001.zip."""
    times = [datetime.strptime(m[1], "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
             for s in sources if (m := TAKEOUT_NAME_RE.search(s.name))]
    return int(min(times).timestamp()) if times else None


def ensure_plexignore(dest: Path) -> None:
    """Create <dest>/.plexignore once; an existing one is never touched."""
    path = dest / ".plexignore"
    if not path.exists():
        path.write_text(PLEXIGNORE, encoding="utf-8")


def import_media(sources: list[Path], dest: Path, *, include_trash: bool = False,
                 keep_json: bool = True, write_exif: bool = False,
                 live_videos: str = "keep", plexignore: bool = True,
                 dry_run: bool = False, verbose: bool = False) -> Stats:
    if live_videos not in {"keep", "separate", "skip"}:
        raise ValueError(f"live_videos must be keep, separate or skip, not {live_videos!r}")
    print("Indexing metadata sidecars...", file=sys.stderr)
    idx = index_sources(sources, include_trash)
    print(f"  {sum(len(v) for v in idx.sidecars.values())} sidecars in "
          f"{len(idx.sidecars)} folders", file=sys.stderr)

    dest.mkdir(parents=True, exist_ok=True)
    if plexignore and not dry_run:
        ensure_plexignore(dest)
    db = open_db(dest)
    incoming = dest / ".incoming"
    incoming.mkdir(exist_ok=True)
    exif = ExifTool() if write_exif and not dry_run else None
    stats = Stats()
    run_id = None
    if not dry_run:
        run_id = db.execute(
            "INSERT INTO import_run (started, export_time, sources) VALUES (?, ?, ?)",
            (int(time.time()), export_time_of(sources),
             json.dumps([str(s) for s in sources]))).lastrowid
        db.commit()
    try:
        for src in sources:
            print(f"Importing {src}", file=sys.stderr)
            for entry in iter_source(src):
                if not is_media(entry.name) or (not include_trash and in_trash(entry)):
                    continue
                stats.seen += 1
                try:
                    _import_one(entry, dest, db, incoming, idx, stats, run_id,
                                keep_json=keep_json, exif=exif, live_videos=live_videos,
                                dry_run=dry_run, verbose=verbose)
                except OSError as exc:
                    stats.errors += 1
                    print(f"  ERROR {entry.path}: {exc}", file=sys.stderr)
                if stats.seen % 500 == 0:
                    db.commit()
                    print(f"  {stats.seen} files, {stats.copied} new...", file=sys.stderr)
            db.commit()
        if run_id is not None:
            db.execute(
                "UPDATE import_run SET finished=?, seen=?, copied=?, duplicates=?, "
                "skipped_live=?, errors=? WHERE id=?",
                (int(time.time()), stats.seen, stats.copied, stats.duplicates,
                 stats.skipped_live, stats.errors, run_id))
    finally:
        if exif:
            exif.close()
        db.commit()
        db.close()
        shutil.rmtree(incoming, ignore_errors=True)
    return stats


def _import_one(entry: Entry, dest: Path, db: sqlite3.Connection, incoming: Path,
                idx: SourceIndex, stats: Stats, run_id: Optional[int], *, keep_json: bool,
                exif: Optional[ExifTool], live_videos: str, dry_run: bool,
                verbose: bool) -> None:
    live = live_videos != "keep" and is_live_video(entry, idx.stills)
    if live and live_videos == "skip":
        stats.skipped_live += 1
        if verbose:
            print(f"  skip Live Photo clip {entry.path}")
        return
    meta = find_sidecar(idx.sidecars.get(entry.dir, {}), entry.name)
    if meta is None:
        stats.no_sidecar += 1
    ts, date_source = sidecar_timestamp(meta), "sidecar"
    if ts is None:
        ts, date_source = filename_timestamp(entry.name), "filename"
    if ts is None:
        date_source = "none"
        stats.undated += 1

    if ts is not None:
        when = datetime.fromtimestamp(ts)
        rel_dir = Path(f"{when:%Y}", f"{when:%m}")
    else:
        rel_dir = Path(UNKNOWN_DIR)
    if live:
        rel_dir = LIVE_DIR / rel_dir

    if dry_run:
        if verbose:
            print(f"  {entry.path} -> {rel_dir / entry.name} [{date_source}]")
        return

    # Copy to a temp file while hashing, then decide whether we need it.
    tmp = incoming / uuid.uuid4().hex
    h = hashlib.sha256()
    with entry.open() as src_fh, open(tmp, "wb") as out:
        for chunk in iter(lambda: src_fh.read(CHUNK), b""):
            h.update(chunk)
            out.write(chunk)
    digest = h.hexdigest()

    album = album_of(entry)
    if db.execute("SELECT 1 FROM media WHERE sha256 = ?", (digest,)).fetchone():
        tmp.unlink()
        stats.duplicates += 1
    else:
        target = unique_path(dest / rel_dir / entry.name)
        target.parent.mkdir(parents=True, exist_ok=True)
        os.replace(tmp, target)
        if exif:
            exif.fill_missing(target, ts, sidecar_gps(meta))
        if ts is not None:
            os.utime(target, (ts, ts))
        if keep_json and meta is not None:
            target.with_name(target.name + ".json").write_text(
                json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
        file_digest = hash_file(target) if exif else digest
        db.execute(
            "INSERT INTO media VALUES (?,?,?,?,?,?,?,?,?)",
            (digest, file_digest, target.relative_to(dest).as_posix(), entry.name, ts,
             date_source, entry.size, entry.source, int(time.time())),
        )
        stats.copied += 1
        if verbose:
            print(f"  + {target.relative_to(dest)} [{date_source}]")
    if album:
        db.execute("INSERT OR IGNORE INTO album VALUES (?, ?)", (digest, album))
    if run_id is not None:
        db.execute("INSERT OR IGNORE INTO run_media VALUES (?, ?)", (run_id, digest))


def _safe_dirname(name: str) -> str:
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .") or "_"


def build_album_links(dest: Path, mode: str) -> int:
    """Create <dest>/Albums/<album>/<file> links pointing into the dated library."""
    db = open_db(dest)
    root = dest / ALBUMS_DIR
    count = 0
    rows = db.execute(
        "SELECT a.album, m.path FROM album a JOIN media m USING (sha256) ORDER BY a.album")
    for album, rel in rows:
        target = dest / rel
        link_dir = root / _safe_dirname(album)
        link_dir.mkdir(parents=True, exist_ok=True)
        link = link_dir / target.name
        if link.exists() or link.is_symlink():
            if link.resolve() == target.resolve():
                continue
            link = unique_path(link)
        if mode == "symlink":
            link.symlink_to(os.path.relpath(target, link_dir))
        else:
            os.link(target, link)
        count += 1
    db.close()
    return count


def verify(dest: Path) -> int:
    """Re-hash every file in the manifest; return the number of problems."""
    db = open_db(dest)
    bad = 0
    rows = db.execute("SELECT file_sha256, path FROM media").fetchall()
    for i, (digest, rel) in enumerate(rows, 1):
        path = dest / rel
        if not path.exists():
            print(f"MISSING  {rel}")
            bad += 1
        elif hash_file(path) != digest:
            print(f"CORRUPT  {rel}")
            bad += 1
        if i % 1000 == 0:
            print(f"  checked {i}/{len(rows)}", file=sys.stderr)
    db.close()
    print(f"{len(rows)} files checked, {bad} problem(s)")
    return bad


# --------------------------------------------------------------------------
# Deletion report
# --------------------------------------------------------------------------

def human_size(n: float) -> str:
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if n < 1024 or unit == "TiB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TiB"


def kind_of(rel_path: str) -> str:
    if rel_path.startswith(LIVE_DIR + "/"):
        return "live"
    return "video" if os.path.splitext(rel_path)[1].lower() in VIDEO_EXTS else "photo"


STALE_EXPORT_DAYS = 70   # a schedule exports every ~61 days


def report(dest: Path, *, do_verify: bool = False, margin_days: int = 7,
           csv_path: Optional[Path] = None, now: Optional[float] = None) -> int:
    """Print what is safely backed up and what can be deleted from Google Photos.

    Returns 0 only when the report says it is safe to delete.
    """
    if not (dest / DB_NAME).exists():
        print(f"No backup library at {dest} (missing {DB_NAME}).")
        return 2
    now = now or time.time()
    db = open_db(dest)
    media = db.execute(
        "SELECT sha256, path, original_name, taken, date_source, size FROM media").fetchall()
    runs = db.execute(
        "SELECT id, started, finished, export_time, seen, copied, skipped_live, errors "
        "FROM import_run WHERE finished IS NOT NULL AND export_time IS NOT NULL "
        "ORDER BY export_time DESC, id DESC").fetchall()
    clean = next((r for r in runs if r[7] == 0), None)
    covered: set[str] = set()
    if clean:
        covered = {h for (h,) in db.execute(
            "SELECT sha256 FROM run_media WHERE run_id = ?", (clean[0],))}
    db.close()

    fmt_day = "%Y-%m-%d"
    fmt_time = "%Y-%m-%d %H:%M"
    def local(ts: float) -> datetime:
        return datetime.fromtimestamp(ts)

    kinds = defaultdict(int)
    for row in media:
        kinds[kind_of(row[1])] += 1
    total_size = sum(r[5] for r in media)

    print(f"Backup library:  {dest}")
    print(f"Items:           {len(media):,}  ({kinds['photo']:,} photos, {kinds['video']:,} videos"
          + (f", {kinds['live']:,} Live Photo clips" if kinds['live'] else "")
          + f"), {human_size(total_size)}")

    problems: list[str] = []
    warnings: list[str] = []

    # 1. Integrity
    if do_verify:
        print("\nChecking every file (this reads the whole library)...")
        bad = verify(dest)
        if bad:
            problems.append(f"{bad} file(s) are missing or corrupt: fix this before deleting")
        integrity = "verified now, no problems" if not bad else f"{bad} PROBLEM(S)"
    else:
        integrity = "not checked (add --verify)"
        problems.append("files have not been verified: run the report with --verify")
    print(f"Integrity:       {integrity}")

    # 2. Latest complete export
    cutoff = None
    if clean is None:
        problems.append("no Takeout export has been imported without errors yet "
                        "(archives must keep their takeout-YYYYMMDDTHHMMSSZ names)")
        print("Latest export:   none imported cleanly")
    else:
        _id, _started, finished, export_ts, seen, copied, skipped_live, _err = clean
        cutoff = export_ts - margin_days * 86400
        print(f"Latest export:   started {local(export_ts):{fmt_time}}, imported "
              f"{local(finished):{fmt_time}}, {seen:,} items, 0 errors")
        print(f"                 {len(covered):,} of the {len(media):,} items in your backup "
              f"were in this export")
        newer_failed = [r for r in runs if r[3] > export_ts and r[7]]
        if newer_failed:
            warnings.append(f"a newer export ({local(newer_failed[0][3]):{fmt_day}}) had "
                            f"{newer_failed[0][7]} import error(s); fix and re-import it")
        if skipped_live:
            problems.append(f"{skipped_live} Live Photo clip(s) were skipped (--live-videos skip) "
                            "and are NOT backed up; deleting in Google deletes them too. "
                            "Re-import with --live-videos separate")
        age_days = (now - export_ts) / 86400
        if age_days > STALE_EXPORT_DAYS:
            warnings.append(f"the latest export is {age_days:.0f} days old; anything added to "
                            "Google Photos since then is not backed up. Run a fresh export first")
        undated_in_export = sum(1 for r in media if r[0] in covered and r[3] is None)
        if undated_in_export:
            warnings.append(f"{undated_in_export} backed-up item(s) have no date "
                            f"({UNKNOWN_DIR}/); in Google Photos they appear under their "
                            "upload date, so they won't fall inside a date range")

    # 3. Per-month table
    months: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for sha, path, _name, taken, _src, size in media:
        key = f"{local(taken):%Y-%m}" if taken is not None else UNKNOWN_DIR
        m = months[key]
        m[kind_of(path)] += 1
        m["size"] += size
        m["in_export"] += sha in covered
    cutoff_month = f"{local(cutoff):%Y-%m}" if cutoff else None

    print(f"\n{'Month':<13}{'Photos':>8}{'Videos':>8}{'Live':>6}{'Size':>11}"
          f"{'In export':>11}  Safe to delete")
    for key in sorted(months):
        m = months[key]
        if cutoff_month is None or key == UNKNOWN_DIR:
            verdict = "-" if cutoff_month is None else "see note"
        elif key < cutoff_month:
            verdict = "yes"
        elif key == cutoff_month:
            verdict = f"up to {local(cutoff):{fmt_day}}"
        else:
            verdict = "no (too recent)"
        print(f"{key:<13}{m['photo']:>8,}{m['video']:>8,}{m['live']:>6,}"
              f"{human_size(m['size']):>11}{m['in_export']:>11,}  {verdict}")

    # 4. CSV of exactly what is covered
    if csv_path and clean:
        import csv
        with open(csv_path, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["taken", "original_name", "backup_path", "size_bytes", "safe_to_delete"])
            for sha, path, name, taken, _src, size in sorted(
                    (r for r in media if r[0] in covered), key=lambda r: (r[3] or 0, r[1])):
                safe = taken is not None and cutoff is not None and taken < cutoff
                w.writerow([local(taken).isoformat(timespec="seconds") if taken else "",
                            name, path, size, "yes" if safe else "no"])
        print(f"\nWrote {csv_path}")

    # 5. Verdict
    print()
    for w_ in warnings:
        print(f"WARNING: {w_}")
    for p_ in problems:
        print(f"NOT SAFE: {p_}")
    if problems:
        print("\nVerdict: do NOT delete anything from Google Photos yet.")
        return 1
    print(f"Verdict: items TAKEN BEFORE {local(cutoff):{fmt_day}} that were in Google Photos on "
          f"{local(clean[3]):{fmt_day}} are backed up and verified.")
    print(f"""
Before you delete:
  [ ] You have a second copy of {dest} (another drive or a cloud backup).
      After deleting, this library is the only copy.
  [ ] Nothing older was added to Google Photos after {local(clean[3]):{fmt_day}}
      (scans, shared photos, a phone that backed up late). If unsure, run a
      fresh Takeout, import it, and run this report again.
  [ ] Deleting in Google Photos can also delete from phones that sync with it,
      and removes items from shared albums.
To delete: photos.google.com lists newest first. Scroll to the last day before
{local(cutoff):{fmt_day}} and tick the checkbox on its date heading, scroll down to your
oldest photo, shift-click it, then Delete. Check the selection count first.
Items stay in Trash for 60 days; storage is freed when Trash is emptied.""")
    return 0


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def main(argv: Optional[list[str]] = None) -> int:
    try:
        cfg = media_config.load()
    except media_config.ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    dest_help = (f"backup library root (default: {cfg['dest']}, from settings)"
                 if cfg.get("dest") else "backup library root")
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    imp = sub.add_parser("import", help="import Google Takeout archives or folders")
    imp.add_argument("sources", nargs="+", type=Path,
                     help="Takeout .zip/.tgz files and/or extracted Takeout folders")
    imp.add_argument("--dest", type=Path, help=dest_help)
    imp.add_argument("--include-trash", action="store_true",
                     help="also import items from the Trash/Bin folder")
    imp.add_argument("--no-json", dest="keep_json", action="store_false",
                     help="don't save Google's metadata JSON next to each file")
    imp.add_argument("--write-exif", action=argparse.BooleanOptionalAction,
                     default=bool(cfg.get("write_exif", False)),
                     help="use exiftool to add missing date/GPS tags to the files")
    imp.add_argument("--album-links", choices=["none", "symlink", "hardlink"],
                     default=cfg.get("album_links", "none"),
                     help="recreate albums under <dest>/Albums as links (default: none)")
    imp.add_argument("--live-videos", choices=["keep", "separate", "skip"],
                     default=cfg.get("live_videos", "keep"),
                     help="Live Photo motion clips: keep next to the photo (default), "
                          "put them under <dest>/LivePhotos (recommended for Plex), or skip")
    imp.add_argument("--no-plexignore", dest="plexignore", action="store_false",
                     help="don't create <dest>/.plexignore")
    imp.add_argument("--dry-run", action="store_true",
                     help="show what would happen without copying anything")
    imp.add_argument("-v", "--verbose", action="store_true")

    ver = sub.add_parser("verify", help="re-hash the library and report missing/corrupt files")
    ver.add_argument("--dest", type=Path, help=dest_help)

    rep = sub.add_parser("report", help="show what is backed up and safe to delete from Google")
    rep.add_argument("--dest", type=Path, help=dest_help)
    rep.add_argument("--verify", action="store_true",
                     help="re-hash every file first (required for a 'safe' verdict)")
    rep.add_argument("--margin-days", type=int, default=7,
                     help="stop this many days before the export date, for photos that "
                          "reached Google late (default 7)")
    rep.add_argument("--csv", type=Path, help="write every backed-up item to this CSV file")

    args = ap.parse_args(argv)
    try:
        args.dest = media_config.resolve_dest(args.dest, cfg)
    except media_config.ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.cmd == "verify":
        return 1 if verify(args.dest) else 0
    if args.cmd == "report":
        return report(args.dest, do_verify=args.verify, margin_days=args.margin_days,
                      csv_path=args.csv)

    for s in args.sources:
        if not s.exists():
            ap.error(f"{s} does not exist")
    stats = import_media(args.sources, args.dest, include_trash=args.include_trash,
                         keep_json=args.keep_json, write_exif=args.write_exif,
                         live_videos=args.live_videos, plexignore=args.plexignore,
                         dry_run=args.dry_run, verbose=args.verbose)
    print(f"\nMedia files seen:   {stats.seen}\n"
          f"Newly copied:       {stats.copied}\n"
          f"Already backed up:  {stats.duplicates}\n"
          f"Without sidecar:    {stats.no_sidecar}\n"
          f"Undated:            {stats.undated}\n"
          + (f"Live clips skipped: {stats.skipped_live}\n" if stats.skipped_live else "")
          + f"Errors:             {stats.errors}")
    if args.album_links != "none" and not args.dry_run:
        n = build_album_links(args.dest, args.album_links)
        print(f"Album links created: {n}")
    return 1 if stats.errors else 0


if __name__ == "__main__":
    sys.exit(main())
