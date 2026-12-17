#!/usr/bin/env python3
"""Pull scheduled Google Takeout exports from Google Drive and import them.

Set Takeout to "Add to Drive" with "Export every 2 months for 1 year", then run
this script on a schedule (cron / systemd timer). On each run it:

  1. lists Takeout archives in the Drive folder (via rclone),
  2. groups them by export and skips exports that are already imported or
     still uploading (the newest part must be --settle-hours old),
  3. downloads one complete export at a time into a staging folder,
  4. imports it with gphotos_backup.py (only new photos are copied),
  5. deletes the local archives and, with --delete-remote, the Drive copies.

Google offers no API to read your Takeout schedule, so `status` rebuilds it
from the export timestamps in the archive names (and from exports already
imported): when the schedule started, the next expected export, and when the
1-year schedule runs out. Run `sync` hourly; an export is picked up within
about --settle-hours of Google finishing the upload.

    python3 takeout_sync.py sync --remote gdrive:Takeout \\
        --staging ~/takeout-staging --dest /mnt/backup/photos --delete-remote
    python3 takeout_sync.py status --remote gdrive:Takeout --staging ~/takeout-staging
"""

from __future__ import annotations

import argparse
import fcntl
import json
import re
import shutil
import subprocess
import sys
import tempfile
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gphotos_backup  # noqa: E402
import media_config  # noqa: E402

# takeout-20261217T101500Z-001.zip, takeout-20261217T101500Z-3-001.tgz, ...
ARCHIVE_RE = re.compile(
    r"^takeout-(?P<export>\d{8}T\d{6}Z)(?:-\d+)*-\d{3}\.(?:zip|tgz|tar\.gz)$", re.IGNORECASE)
STATE_FILE = "imported_exports.json"
FREE_SPACE_MARGIN = 1024 ** 3  # keep 1 GiB spare on the staging disk
# A Takeout schedule exports every 2 months, 6 times (1 year) in total.
SCHEDULE_MONTHS = 2
SCHEDULE_COUNT = 6
SCHEDULE_TOLERANCE = timedelta(days=7)


def log(msg: str) -> None:
    print(f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}", flush=True)


@dataclass
class Export:
    export_id: str
    files: list[dict] = field(default_factory=list)   # rclone lsjson entries

    @property
    def size(self) -> int:
        return sum(int(f.get("Size", 0)) for f in self.files)

    @property
    def newest(self) -> datetime:
        return max(_parse_time(f["ModTime"]) for f in self.files)

    @property
    def names(self) -> list[str]:
        return sorted(f["Path"] for f in self.files)


def _parse_time(value: str) -> datetime:
    # rclone gives RFC 3339 with up to nanosecond precision, e.g.
    # 2026-12-17T10:15:00.123456789Z
    value = re.sub(r"(\.\d{6})\d+", r"\1", value).replace("Z", "+00:00")
    return datetime.fromisoformat(value)


class Rclone:
    def __init__(self, exe: str, remote: str, extra: list[str]) -> None:
        self.exe = shutil.which(exe) or exe
        if not Path(self.exe).exists():
            raise SystemExit(f"rclone not found ({exe}); install it from https://rclone.org/install/")
        self.remote = remote.rstrip("/")
        self.extra = extra

    def _run(self, *args: str) -> str:
        cmd = [self.exe, *args, *self.extra]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0:
            raise RuntimeError(f"{' '.join(cmd)} failed:\n{res.stderr.strip()}")
        return res.stdout

    def list_archives(self) -> list[dict]:
        out = self._run("lsjson", "--files-only", self.remote)
        return [e for e in json.loads(out or "[]") if ARCHIVE_RE.match(e["Path"])]

    def _with_list(self, names: list[str], *args: str) -> None:
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as fh:
            fh.write("\n".join(names) + "\n")
            listing = fh.name
        try:
            self._run(*args, "--files-from", listing)
        finally:
            Path(listing).unlink(missing_ok=True)

    def download(self, names: list[str], dest: Path) -> None:
        # rclone verifies sizes and (for Drive) MD5 checksums after transfer.
        self._with_list(names, "copy", self.remote, str(dest))

    def delete(self, names: list[str]) -> None:
        self._with_list(names, "delete", self.remote)


def group_exports(entries: list[dict]) -> list[Export]:
    groups: dict[str, Export] = defaultdict(lambda: Export(""))
    for e in entries:
        export_id = ARCHIVE_RE.match(e["Path"])["export"]
        groups[export_id].export_id = export_id
        groups[export_id].files.append(e)
    return [groups[k] for k in sorted(groups)]


def export_time(export_id: str) -> datetime:
    return datetime.strptime(export_id, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)


def add_months(dt: datetime, months: int) -> datetime:
    month = dt.month - 1 + months
    year, month = dt.year + month // 12, month % 12 + 1
    for day in range(dt.day, 27, -1):   # clamp 31 Jan + 1 month to end of Feb
        try:
            return dt.replace(year=year, month=month, day=day)
        except ValueError:
            continue
    return dt.replace(year=year, month=month, day=min(dt.day, 28))


@dataclass
class Schedule:
    start: datetime
    exports: list[datetime]          # exports that belong to this schedule
    next_expected: Optional[datetime]
    ends: datetime                   # last export of the schedule

    @property
    def remaining(self) -> int:
        return max(0, SCHEDULE_COUNT - len(self.exports))


def infer_schedule(export_ids: list[str]) -> Optional[Schedule]:
    """Work out the current Takeout schedule from export timestamps.

    The most recent chain of exports roughly 2 months apart is taken to be the
    schedule; its first export is when the schedule was created. One-off
    exports that don't fit the 2-month pattern start a new chain only if
    nothing follows them on schedule.
    """
    times = sorted({export_time(e) for e in export_ids})
    if not times:
        return None
    chain = [times[0]]
    for t in times[1:]:
        expected = add_months(chain[-1], SCHEDULE_MONTHS)
        if abs(t - expected) <= SCHEDULE_TOLERANCE:
            chain.append(t)
        elif t - chain[-1] > SCHEDULE_TOLERANCE:
            chain = [t]                  # a new schedule (or one-off export) began
        # else: a manual export close to the previous one; ignore it
    start = chain[0]
    # Predict from the start date so small upload delays don't accumulate.
    due = [add_months(start, SCHEDULE_MONTHS * i) for i in range(SCHEDULE_COUNT)]
    upcoming = [d for d in due[len(chain):] if d > chain[-1]]
    return Schedule(start, chain, upcoming[0] if upcoming else None, due[-1])


def describe_schedule(sched: Optional[Schedule], now: datetime) -> list[str]:
    if sched is None:
        return ["No Takeout exports seen yet. Create a scheduled export at "
                "https://takeout.google.com (Google Photos, Add to Drive, every 2 months)."]
    fmt = "%Y-%m-%d %H:%M UTC"
    lines = [f"Schedule started:   {sched.start:{fmt}}",
             f"Exports so far:     {len(sched.exports)} of {SCHEDULE_COUNT}",
             f"Last export:        {sched.exports[-1]:{fmt}}"]
    if sched.next_expected:
        lines.append(f"Next export due:    {sched.next_expected:{fmt}}"
                     + ("  (overdue: check takeout.google.com)"
                        if now > sched.next_expected + SCHEDULE_TOLERANCE else ""))
    lines.append(f"Schedule ends:      {sched.ends:{fmt}}")
    if sched.next_expected is None or now > sched.ends:
        lines.append("!! The schedule has run out. Create a new one at https://takeout.google.com")
    elif sched.remaining <= 1:
        lines.append("!! This is the last export of the schedule. Create a new one after it arrives.")
    return lines


def load_state(staging: Path) -> dict:
    path = staging / STATE_FILE
    return json.loads(path.read_text()) if path.exists() else {}


def save_state(staging: Path, state: dict) -> None:
    tmp = staging / (STATE_FILE + ".tmp")
    tmp.write_text(json.dumps(state, indent=2))
    tmp.replace(staging / STATE_FILE)


def sync(args: argparse.Namespace) -> int:
    staging: Path = args.staging.expanduser()
    staging.mkdir(parents=True, exist_ok=True)

    with open(staging / ".lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log("another sync is already running; exiting")
            return 0
        return _sync_locked(args, staging)


def _delete_remote(rclone: "Rclone", names: list[str], tag: str) -> bool:
    try:
        rclone.delete(names)
        return True
    except RuntimeError as exc:
        log(f"{tag}: couldn't delete from Drive (will retry next run): {exc}")
        return False


def _sync_locked(args: argparse.Namespace, staging: Path) -> int:
    rclone = Rclone(args.rclone, args.remote, args.rclone_arg)
    state = load_state(staging)
    try:
        exports = group_exports(rclone.list_archives())
    except RuntimeError as exc:
        log(f"error: couldn't list {args.remote}: {exc}")
        log("check the rclone connection: rclone lsf " + args.remote)
        return 1
    cutoff = datetime.now(timezone.utc) - timedelta(hours=args.settle_hours)
    log(f"found {len(exports)} export(s) in {args.remote}")

    failures = 0
    for exp in exports:
        tag = f"export {exp.export_id} ({len(exp.files)} archive(s), {exp.size / 1024**3:.1f} GiB)"
        if exp.export_id in state:
            if args.delete_remote:
                log(f"{tag}: already imported, removing leftover Drive copies")
                failures += not _delete_remote(rclone, exp.names, tag)
            continue
        if exp.newest > cutoff:
            log(f"{tag}: still uploading or too recent, will retry later")
            continue

        free = shutil.disk_usage(staging).free
        if free < exp.size + FREE_SPACE_MARGIN:
            log(f"{tag}: not enough space in {staging} "
                f"({free / 1024**3:.1f} GiB free); skipping")
            failures += 1
            continue

        if args.dry_run:
            log(f"{tag}: would download and import {', '.join(exp.names)}")
            continue

        work = staging / exp.export_id
        work.mkdir(exist_ok=True)
        try:
            log(f"{tag}: downloading")
            rclone.download(exp.names, work)
            archives = [work / n for n in exp.names]
            missing = [a.name for a in archives if not a.exists()]
            if missing:
                raise RuntimeError(f"download incomplete, missing: {', '.join(missing)}")

            log(f"{tag}: importing into {args.dest}")
            stats = gphotos_backup.import_media(
                archives, args.dest.expanduser(), include_trash=args.include_trash,
                keep_json=args.keep_json, write_exif=args.write_exif,
                live_videos=args.live_videos, plexignore=args.plexignore)
            log(f"{tag}: {stats.seen} media, {stats.copied} new, "
                f"{stats.duplicates} already backed up, {stats.errors} error(s)")
            if stats.errors:
                raise RuntimeError(f"{stats.errors} file(s) failed to import; "
                                   "archives kept for another attempt")
        except (RuntimeError, OSError, ValueError) as exc:
            log(f"{tag}: FAILED: {exc}")
            failures += 1
            continue

        state[exp.export_id] = {
            "imported_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "archives": exp.names, "seen": stats.seen, "new": stats.copied,
        }
        save_state(staging, state)
        if not args.keep_archives:
            shutil.rmtree(work, ignore_errors=True)
        if args.delete_remote:
            log(f"{tag}: deleting archives from Drive")
            failures += not _delete_remote(rclone, exp.names, tag)

    sched = infer_schedule(list(state) + [e.export_id for e in exports])
    for line in describe_schedule(sched, datetime.now(timezone.utc)):
        log(line)

    if args.album_links != "none" and not args.dry_run and args.dest.expanduser().exists():
        n = gphotos_backup.build_album_links(args.dest.expanduser(), args.album_links)
        if n:
            log(f"created {n} album link(s)")
    log("done" if not failures else f"done with {failures} problem(s)")
    return 1 if failures else 0


def status(args: argparse.Namespace) -> int:
    staging: Path = args.staging.expanduser()
    state = load_state(staging) if staging.exists() else {}
    remote_ids: list[str] = []
    if args.remote:
        rclone = Rclone(args.rclone, args.remote, args.rclone_arg)
        remote_ids = [e.export_id for e in group_exports(rclone.list_archives())]
    now = datetime.now(timezone.utc)
    for line in describe_schedule(infer_schedule(list(state) + remote_ids), now):
        print(line)
    print()
    for export_id in sorted(set(state) | set(remote_ids)):
        where = []
        if export_id in state:
            info = state[export_id]
            where.append(f"imported {info['imported_at']} ({info['new']} new of {info['seen']})")
        if export_id in remote_ids:
            where.append("on Drive")
        print(f"  {export_time(export_id):%Y-%m-%d %H:%M UTC}  {', '.join(where)}")
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    try:
        cfg = media_config.load()
    except media_config.ConfigError as exc:
        log(f"error: {exc}")
        return 2

    def from_settings(key: str) -> str:
        return f" (default: {cfg[key]}, from settings)" if cfg.get(key) else ""

    ap = argparse.ArgumentParser(
        description="Download scheduled Google Takeout exports from Drive and import them.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--staging", type=Path,
                        help="local folder for downloads and sync state "
                             "(needs room for one export)" + from_settings("staging"))
    common.add_argument("--rclone", default="rclone", help="rclone executable")
    common.add_argument("--rclone-arg", action="append", default=[],
                        help="extra argument for every rclone call, e.g. --rclone-arg=--config=/path")

    sp = sub.add_parser("sync", parents=[common], help="download and import new exports")
    sp.add_argument("--remote", default=cfg.get("remote"),
                    help="rclone path of the Takeout folder, e.g. gdrive:Takeout"
                         + from_settings("remote"))
    sp.add_argument("--dest", type=Path, help="photo library root" + from_settings("dest"))
    sp.add_argument("--delete-remote", action=argparse.BooleanOptionalAction,
                    default=bool(cfg.get("delete_remote", False)),
                    help="delete archives from Drive after a successful import")
    sp.add_argument("--keep-archives", action="store_true",
                    help="keep downloaded archives in the staging folder")
    sp.add_argument("--settle-hours", type=float, default=2,
                    help="wait until an export's newest archive is this old (default 2)")
    sp.add_argument("--album-links", choices=["none", "symlink", "hardlink"],
                    default=cfg.get("album_links", "none"))
    sp.add_argument("--write-exif", action=argparse.BooleanOptionalAction,
                    default=bool(cfg.get("write_exif", False)))
    sp.add_argument("--include-trash", action="store_true")
    sp.add_argument("--no-json", dest="keep_json", action="store_false")
    sp.add_argument("--live-videos", choices=["keep", "separate", "skip"],
                    default=cfg.get("live_videos", "keep"),
                    help="Live Photo clips: keep beside the photo, put under LivePhotos/ "
                         "(recommended for Plex), or skip")
    sp.add_argument("--no-plexignore", dest="plexignore", action="store_false")
    sp.add_argument("--dry-run", action="store_true",
                    help="list what would be downloaded without downloading")

    st = sub.add_parser("status", parents=[common],
                        help="show the inferred Takeout schedule and export history")
    st.add_argument("--remote", default=cfg.get("remote"),
                    help="also look at archives waiting on Drive" + from_settings("remote"))

    args = ap.parse_args(argv)
    if cfg.get("rclone_config") and not any(a.startswith("--config") for a in args.rclone_arg):
        args.rclone_arg.insert(0, f"--config={cfg['rclone_config']}")
    try:
        if args.staging is None:
            if not cfg.get("staging"):
                raise media_config.ConfigError(
                    "no staging folder: pass --staging, or run ./install.sh --setup")
            args.staging = Path(cfg["staging"]).expanduser()
            if not args.staging.is_dir():
                raise media_config.ConfigError(
                    f"the configured download folder {args.staging} doesn't exist. If it is "
                    "on a USB or network drive, check that the drive is mounted.")
        if args.cmd == "sync":
            if not args.remote:
                raise media_config.ConfigError(
                    "no Drive folder: pass --remote (e.g. gdrive:Takeout), "
                    "or run ./install.sh --setup")
            args.dest = media_config.resolve_dest(args.dest, cfg)
    except media_config.ConfigError as exc:
        log(f"error: {exc}")
        return 2
    return sync(args) if args.cmd == "sync" else status(args)


if __name__ == "__main__":
    sys.exit(main())
