# media_backup

Tools for backing up personal media.

## How it all fits together

Two scripts work as a pipeline. **`takeout_sync.py`** fetches Google Takeout exports
from Google Drive. **`gphotos_backup.py`** turns those archives into a clean photo
library on your own disk. You can also give `gphotos_backup.py` archives you
downloaded by hand and skip the sync step.

```mermaid
flowchart LR
    GP[("Google Photos")] -->|"scheduled export<br/>every 2 months"| TO["Google Takeout"]
    TO -->|"Add to Drive"| DR[("Google Drive<br/>Takeout folder<br/>takeout-*.zip / .tgz")]
    TO -.->|"or download by hand"| DL["Archives in<br/>your Downloads"]

    subgraph PC["Your computer or NAS"]
        TIMER["systemd timer / cron<br/>every hour"] --> SYNC["takeout_sync.py sync"]
        SYNC -->|"rclone download"| STG["Staging folder<br/>one export at a time"]
        STG --> GB["gphotos_backup.py import"]
        DL --> GB
        GB --> LIB[("Backup library<br/>YYYY/MM/photo.jpg<br/>+ manifest")]
        VER["gphotos_backup.py verify"] -.->|"re-hash files"| LIB
        STAT["takeout_sync.py status"] -.->|"reads export history"| STG
    end

    DR --> SYNC
    SYNC -.->|"--delete-remote<br/>after success"| DR
```

| File | What it does |
|---|---|
| `gphotos_backup.py` | Reads Takeout archives, matches each photo with its metadata, and copies it into `YYYY/MM/` folders. Skips duplicates and records albums in a manifest. Its `verify` command checks the library for missing or corrupt files. |
| `takeout_sync.py` | Uses rclone to find complete Takeout exports on Google Drive, downloads them, runs the import, and cleans up. Its `status` command works out your Takeout schedule. |
| `contrib/takeout-sync.service`, `.timer` | systemd units that run the sync every hour. |
| `tests/` | Unit tests for both scripts (`python3 -m unittest discover -s tests`). |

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

### How `gphotos_backup.py` works

An `import` reads the archives in two passes. Takeout sometimes puts a photo and its
`.json` metadata in different archives, so all metadata is collected before any
photo is copied.

```mermaid
flowchart TD
    SRC["Takeout sources<br/>.zip / .tgz / extracted folders"] --> B

    subgraph P1["Pass 1: index the metadata"]
        B["Open every .json in every archive"] --> C{"Has title and<br/>photoTakenTime?"}
        C -->|yes| D["Add to sidecar index<br/>key: folder + file name"]
        C -->|"no (album metadata.json etc.)"| X1["Ignore"]
    end

    D --> E
    subgraph P2["Pass 2: each photo or video"]
        E{"In Trash / Bin?"} -->|yes| X2["Skip<br/>unless --include-trash"]
        E -->|no| F["Find its sidecar<br/>handles .supplemental-metadata,<br/>51-char truncation, IMG(1).jpg,<br/>-edited, Live Photo videos"]
        F --> G{"Date in sidecar?"}
        G -->|yes| H["Target folder YYYY/MM"]
        G -->|no| I{"Date in file name?<br/>IMG_20190704_153000.jpg"}
        I -->|yes| H
        I -->|no| J["Target folder unknown-date/"]
        H --> K["Stream into a temp file<br/>while computing SHA-256"]
        J --> K
        K --> L{"Hash already<br/>in manifest?"}
        L -->|yes| M["Delete temp copy<br/>count as already backed up"]
        L -->|no| N["Move into library<br/>add _1 if the name is taken"]
        N --> O["--write-exif: exiftool adds<br/>date/GPS only where missing"]
        O --> Q["Set file time to capture time<br/>save Google .json beside it"]
        Q --> R["Insert row into manifest"]
        M --> S["Record album membership<br/>if the folder is an album"]
        R --> S
    end

    S --> T["--album-links: build Albums/ links"]
    T --> U["Print summary"]
```

The manifest, `.gphotos_backup.sqlite`, is what makes re-runs incremental and lets `verify` find damaged files:

| Table | Columns | Purpose |
|---|---|---|
| `media` | `sha256`, `file_sha256`, `path`, `original_name`, `taken`, `date_source`, `size`, `source`, `added` | One row per unique photo. `sha256` is the hash of the bytes Google exported and is used to spot duplicates. `file_sha256` is the hash of the stored file, which differs after `--write-exif`. `verify` checks it. |
| `album` | `sha256`, `album` | Which albums each photo was in (folders other than `Photos from YYYY`). Used for `--album-links`. |

`verify` re-hashes every file listed in `media` and reports any that are **MISSING** or **CORRUPT**.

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

### How `takeout_sync.py` works

```mermaid
flowchart TD
    A["Timer runs takeout_sync.py sync"] --> B{"Lock file held by<br/>another sync?"}
    B -->|yes| Z["Exit quietly"]
    B -->|no| C["rclone lsjson: list the Drive folder"]
    C --> D["Keep takeout-*.zip / .tgz<br/>group parts by export timestamp"]
    D --> E["Next export, oldest first"]
    E --> F{"Already in<br/>imported_exports.json?"}
    F -->|yes| F2["--delete-remote: remove<br/>leftover Drive copies"] --> E
    F -->|no| G{"Newest part older than<br/>--settle-hours?"}
    G -->|"no: still uploading"| E
    G -->|yes| H{"Room in staging<br/>for the whole export?"}
    H -->|no| H2["Log problem, skip"] --> E
    H -->|yes| I["rclone copy all parts<br/>to staging/EXPORT_ID/<br/>(size + MD5 checked)"]
    I --> J["gphotos_backup.import_media"]
    J --> K{"Import errors?"}
    K -->|yes| K2["Keep archives<br/>retry next run"] --> E
    K -->|no| L["Record export in<br/>imported_exports.json"]
    L --> M["Delete local archives<br/>unless --keep-archives"]
    M --> N["--delete-remote:<br/>delete Drive copies"] --> E
    E -->|"no exports left"| O["Work out schedule<br/>log next export due"]
    O --> P["--album-links: refresh Albums/"]
```

**How the schedule is worked out.** Every archive name starts with the time its export began,
for example `takeout-20261001T080000Z-001.zip`. `status`, and the end of every sync, sort those
times, together with exports already imported, and look for the most recent run of exports
about 2 months apart (within 7 days). The first export in that run is when the schedule was created.
From there:

```mermaid
timeline
    title One Takeout schedule = 6 exports, 2 months apart
    Start (export 1) : schedule created
    + 2 months : export 2
    + 4 months : export 3
    + 6 months : export 4
    + 8 months : export 5
    + 10 months : export 6 (last) : status warns you to create a new schedule
```

Exports that don't fit the 2-month pattern, such as a one-off export you ran by hand, are still
imported. They are just left out of the schedule estimate.

## Tests

```bash
python3 -m unittest discover -s tests -v
```
