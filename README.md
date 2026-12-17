# media_backup

Tools for backing up personal media.

## Google Photos → local disk (`gphotos_backup.py`)

Turns Google Takeout exports of Google Photos into a clean, de-duplicated,
date-organized local library. Python 3.9+, standard library only.

### Why Takeout and not the API?

Since **31 March 2025** the Google Photos Library API only lets apps read media
*they uploaded themselves*. Tools that used to sync a whole library over the API
(rclone, gphotos-sync, …) can no longer download your existing photos. Google
Takeout is the supported way to get everything out.

### 1. Export your library

1. Go to <https://takeout.google.com>, click **Deselect all**, then tick only **Google Photos**.
2. Choose **.zip** or **.tgz** and the largest archive size (50 GB = fewer files).
3. Optional: pick **Export every 2 months for 1 year** for recurring exports.
4. Download all the archives into one folder when Google emails you. No need to unzip them.

### 2. Import into your backup library

```bash
python3 gphotos_backup.py import ~/Downloads/takeout-*.zip --dest /mnt/backup/photos
```

Preview first with `--dry-run -v`. Result:

```
/mnt/backup/photos/
  2019/07/IMG_1234.jpg          file timestamp = date the photo was taken
  2019/07/IMG_1234.jpg.json     Google's original metadata (date, GPS, description…)
  unknown-date/…                files with no date in the metadata or file name
  Albums/Holiday/IMG_1234.jpg   only with --album-links symlink|hardlink
  .gphotos_backup.sqlite        manifest: hashes, dates, album membership
```

What it handles for you:

- **Multiple archives**, read in place; a photo's metadata can be in a different archive from the photo.
- **Takeout's file naming quirks**: `.supplemental-metadata.json`, names cut short at 51 characters,
  `IMG(1).jpg` ↔ `IMG.jpg(1).json`, `-edited` copies, Live Photo videos.
- **Duplicates**: photos in albums appear twice in Takeout. Files are de-duplicated by SHA-256,
  and album membership is saved in the manifest.
- **Incremental runs**: import a newer Takeout into the same `--dest` and only new items are copied.
- **Trash** is skipped unless you pass `--include-trash`.

Options:

| Flag | Effect |
|---|---|
| `--album-links symlink\|hardlink` | Recreate albums under `Albums/` without using extra space |
| `--write-exif` | Use [exiftool](https://exiftool.org) to add a date or GPS tag where the file has none, so other photo apps can read them |
| `--no-json` | Don't keep the `.json` metadata next to each file |
| `--dry-run -v` | Show where each file would go without copying anything |

### 3. Check the backup later

```bash
python3 gphotos_backup.py verify --dest /mnt/backup/photos
```

Re-hashes every file and reports any that are missing or corrupt.

## Automatic sync from Google Drive (`takeout_sync.py`)

Have Takeout deliver scheduled exports to Google Drive. This script then downloads
each new export, imports it with `gphotos_backup.py`, and cleans up.

### 1. Set up the Takeout schedule

At <https://takeout.google.com>: select only **Google Photos** → **Delivery method: Add to Drive**
→ **Frequency: Export every 2 months for 1 year** → .zip or .tgz, 50 GB parts.
The archives arrive in a `Takeout` folder in My Drive.

> Archives count against your Google storage until they are removed. `--delete-remote` removes
> them after a successful import. If your library is bigger than your free Drive space, deliver
> to Dropbox or OneDrive instead and point `--remote` at that rclone remote.

### 2. Connect rclone to Google Drive

Install [rclone](https://rclone.org/install/), then run `rclone config`:
`n` (new remote) → name `gdrive` → storage `drive` → leave client id/secret blank →
scope `1` (full access, needed for `--delete-remote`; use `2` read-only if you won't delete) →
accept the rest of the defaults and sign in. On a headless machine, choose "no" for auto config
and follow its `rclone authorize` instructions on a computer with a browser.

Check it works:

```bash
rclone lsf gdrive:Takeout
```

### 3. Run it

```bash
python3 takeout_sync.py sync --remote gdrive:Takeout --staging ~/takeout-staging \
    --dest /mnt/backup/photos --delete-remote --dry-run
```

Drop `--dry-run` to do it for real. Each run:

1. Lists `takeout-*.zip|tgz` archives in the Drive folder and groups them by export.
2. Skips exports already imported, and exports whose newest archive is under
   `--settle-hours` old (default 2), because Google may still be uploading parts.
3. Downloads one export at a time to `--staging`, which needs free space for one full export,
   then imports it.
4. Records it in `~/takeout-staging/imported_exports.json` and deletes the local archives.
   With `--delete-remote` it also deletes the Drive copies.

If anything fails, the export is left in place and retried on the next run.

### 4. Run it automatically

Google has no API for reading your Takeout schedule, so the script polls instead.
Listing a Drive folder is cheap, so running hourly is fine, and each export is
imported within a couple of hours of Google finishing it.

systemd (Linux), using the units in `contrib/`:

```bash
mkdir -p ~/.config/systemd/user && cp contrib/takeout-sync.* ~/.config/systemd/user/
```

```bash
systemctl --user daemon-reload && systemctl --user enable --now takeout-sync.timer
```

```bash
loginctl enable-linger "$USER"
```

The last command keeps the timer running when you're logged out. Logs: `journalctl --user -u takeout-sync`.

cron (Linux or macOS), via `crontab -e`:

```
17 * * * * /usr/bin/python3 $HOME/media_backup/takeout_sync.py sync --remote gdrive:Takeout --staging $HOME/takeout-staging --dest /mnt/backup/photos --delete-remote >> $HOME/takeout-sync.log 2>&1
```

### 5. Check the schedule

```bash
python3 takeout_sync.py status --staging ~/takeout-staging --remote gdrive:Takeout
```

```
Schedule started:   2026-10-01 08:00 UTC
Exports so far:     2 of 6
Last export:        2026-12-01 08:00 UTC
Next export due:    2027-02-01 08:00 UTC
Schedule ends:      2027-08-01 08:00 UTC

  2026-10-01 08:00 UTC  imported 2026-10-01T11:02:13+00:00 (8211 new of 8211)
  2026-12-01 08:00 UTC  imported 2026-12-01T10:47:55+00:00 (164 new of 8375)
```

This is worked out from the timestamps in the archive names, since Google won't report it.
It flags an overdue export, and warns when the schedule is on its last export or has run out,
so you know to create a new one. Every sync also logs these lines.

## Tests

```bash
python3 -m unittest discover -s tests -v
```
