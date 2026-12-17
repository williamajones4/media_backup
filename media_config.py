#!/usr/bin/env python3
"""Shared settings for media_backup, written by `./install.sh --setup`.

The settings file is JSON at ~/.config/media_backup/config.json (or
$XDG_CONFIG_HOME/media_backup/config.json, or the path in $MEDIA_BACKUP_CONFIG).
On Unraid, where only the flash drive and /mnt survive a reboot, it is
/boot/config/media_backup/config.json.
gphotos_backup.py and takeout_sync.py use it for their defaults, so --dest,
--staging and --remote become optional. Anything given on the command line
still wins.

    python3 media_config.py show            print the settings
    python3 media_config.py path            print where the file is
    python3 media_config.py get dest        print one setting (empty if unset)
    python3 media_config.py set dest=/mnt/photos staging=~/takeout-staging ...
    python3 media_config.py mark-library DIR   create DIR and its marker file
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, Optional

# Written into the library folder by setup. If a configured library has no
# marker, the drive it lives on is probably not mounted, and importing would
# quietly fill the disk underneath the mount point instead.
LIBRARY_MARKER = ".media_backup_library"

KEYS: dict[str, type] = {
    "dest": str,            # photo library folder
    "staging": str,         # download folder for takeout_sync.py
    "remote": str,          # rclone path of the Takeout folder, e.g. gdrive:Takeout
    "delete_remote": bool,  # delete archives from Drive after import
    "write_exif": bool,
    "live_videos": str,     # keep | separate | skip
    "album_links": str,     # none | symlink | hardlink
    "rclone_config": str,   # rclone config file to use (Unraid: one on the flash drive)
    "exiftool": str,        # exiftool program, if it isn't on PATH
}
CHOICES = {"live_videos": {"keep", "separate", "skip"},
           "album_links": {"none", "symlink", "hardlink"}}


class ConfigError(Exception):
    pass


# The two environment variables below exist only so tests can simulate Unraid.
def unraid_flash() -> Optional[Path]:
    """Unraid's flash drive (/boot) if this is Unraid, else None."""
    version_file = os.environ.get("MEDIA_BACKUP_UNRAID_VERSION_FILE", "/etc/unraid-version")
    if not Path(version_file).exists():
        return None
    return Path(os.environ.get("MEDIA_BACKUP_UNRAID_FLASH", "/boot"))


def config_path() -> Path:
    if os.environ.get("MEDIA_BACKUP_CONFIG"):
        return Path(os.environ["MEDIA_BACKUP_CONFIG"]).expanduser()
    flash = unraid_flash()
    if flash is not None:
        return flash / "config" / "media_backup" / "config.json"
    base = os.environ.get("XDG_CONFIG_HOME") or "~/.config"
    return Path(base).expanduser() / "media_backup" / "config.json"


def load() -> dict[str, Any]:
    path = config_path()
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise ConfigError(f"{path} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{path} must contain a JSON object")
    return data


def save(cfg: dict[str, Any]) -> Path:
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
    return path


def parse_value(key: str, raw: str) -> Any:
    if key not in KEYS:
        raise ConfigError(f"unknown setting {key!r}; known: {', '.join(KEYS)}")
    if KEYS[key] is bool:
        low = raw.strip().lower()
        if low in {"1", "true", "yes", "y", "on"}:
            return True
        if low in {"0", "false", "no", "n", "off"}:
            return False
        raise ConfigError(f"{key} must be true or false, not {raw!r}")
    if key in CHOICES and raw not in CHOICES[key]:
        raise ConfigError(f"{key} must be one of {', '.join(sorted(CHOICES[key]))}")
    if key in {"dest", "staging", "rclone_config", "exiftool"}:
        return str(Path(raw).expanduser().resolve())
    return raw


def mark_library(dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    marker = dest / LIBRARY_MARKER
    if not marker.exists():
        marker.write_text("This folder is a media_backup photo library. "
                          "Don't delete this file.\n", encoding="utf-8")


def resolve_dest(cli_value: Optional[Path], cfg: dict[str, Any]) -> Path:
    """The library folder to use: --dest if given, else the configured one.

    A configured library must still have its marker file (see LIBRARY_MARKER).
    """
    if cli_value is not None:
        return cli_value.expanduser()
    if not cfg.get("dest"):
        raise ConfigError("no library folder: pass --dest, or run ./install.sh --setup "
                          f"to save one in {config_path()}")
    dest = Path(cfg["dest"]).expanduser()
    if not (dest / LIBRARY_MARKER).exists():
        raise ConfigError(
            f"the configured library {dest} is missing its {LIBRARY_MARKER} marker file. "
            "If it is on a USB or network drive, check that the drive is mounted. "
            f"If you moved or recreated the library, run: python3 media_config.py "
            f"mark-library {dest}")
    return dest


def main(argv: list[str]) -> int:
    if not argv or argv[0] in {"-h", "--help"}:
        print(__doc__)
        return 0 if argv else 2
    cmd, rest = argv[0], argv[1:]
    try:
        if cmd == "path":
            print(config_path())
        elif cmd == "show":
            cfg = load()
            if not cfg:
                print(f"No settings saved yet ({config_path()}). Run ./install.sh --setup")
            for key in KEYS:
                if key in cfg:
                    print(f"{key:<14} {json.dumps(cfg[key]) if not isinstance(cfg[key], str) else cfg[key]}")
        elif cmd == "get":
            if len(rest) != 1:
                raise ConfigError("usage: media_config.py get KEY")
            value = load().get(rest[0], "")
            print(str(value).lower() if isinstance(value, bool) else value)
        elif cmd == "set":
            cfg = load()
            for item in rest:
                key, sep, raw = item.partition("=")
                if not sep:
                    raise ConfigError(f"expected key=value, got {item!r}")
                cfg[key] = parse_value(key, raw)
            print(f"Saved {save(cfg)}")
        elif cmd == "mark-library":
            if len(rest) != 1:
                raise ConfigError("usage: media_config.py mark-library DIR")
            mark_library(Path(rest[0]).expanduser())
        else:
            raise ConfigError(f"unknown command {cmd!r}")
    except (ConfigError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
