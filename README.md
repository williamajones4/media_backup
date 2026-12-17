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
| `gphotos_backup.py` | Reads Takeout archives, matches each photo with its metadata, and copies it into `YYYY/MM/` folders. Skips duplicates and records albums in a manifest. Its `verify` command checks the library for missing or corrupt files, and `report` tells you what is safe to delete from Google Photos. |
| `takeout_sync.py` | Uses rclone to find complete Takeout exports on Google Drive, downloads them, runs the import, and cleans up. Its `status` command works out your Takeout schedule. |
| `media_config.py` | Reads and writes the settings file that `./install.sh --setup` creates, which holds your folders and options. |
| `contrib/takeout-sync.service`, `.timer` | Example systemd units for running the sync every hour. `./install.sh --setup` installs its own version for you. |
| `tests/` | Unit tests for both scripts (`python3 -m unittest discover -s tests`). |
| `install.sh` | Installs rclone and exiftool, then asks where your library and downloads go and sets up the hourly sync. |
| `Dockerfile`, `docker/` | A container image with everything included, and `docker/setup-container.sh`, which creates the container. See [Running in Docker](#running-in-docker-recommended-on-unraid). |
| `requirements.txt` | Lists what's needed. It contains no pip packages (see below). |

## Requirements

| What | Needed for | Install |
|---|---|---|
| Python 3.9+ (Linux or macOS) | both scripts | usually already installed: `python3 --version` |
| [rclone](https://rclone.org/install/) | `takeout_sync.py` (downloading from Google Drive) | `sudo apt install rclone` / `brew install rclone` |
| [exiftool](https://exiftool.org) | optional: `--write-exif` (recommended for Plex) | `sudo apt install libimage-exiftool-perl` / `brew install exiftool` |

The easiest way to get them is the install script. It checks your Python version, shows exactly
what it will install, and asks before installing anything:

```bash
./install.sh
```

It supports apt (Debian/Ubuntu), dnf (Fedora), pacman (Arch), zypper (openSUSE) and Homebrew (macOS).
After installing, it offers to run the folder setup described next.
Other options: `./install.sh --check` only reports what's installed, including whether rclone is connected to Google Drive. `--rclone-guide` prints the answers for `rclone config`. `--no-exiftool` or `--no-rclone` skips one of them. `-y` installs without asking.

**With Docker** (the easiest choice on Unraid), nothing needs installing on the server: see
[Running in Docker](#running-in-docker-recommended-on-unraid). To run the scripts directly on
Unraid instead, see [Running on Unraid](#running-on-unraid).

There are **no Python packages to install**. Both scripts use only Python's standard library, so
`pip install -r requirements.txt` finishes without installing anything. `gphotos_backup.py` on its own
also works on Windows. `takeout_sync.py` needs Linux or macOS.

## Choosing your folders (`./install.sh --setup`)

Setup asks a few questions, saves the answers, and turns on the hourly sync:

```bash
./install.sh --setup
```

1. **Photo library folder:** where photos end up, sorted into `YYYY/MM/`. This is the folder you point Plex at.
2. **Download folder:** where Takeout archives wait while they're imported. It needs room for one full export,
   and it can't be inside the library.
3. **Google Drive folder** that Takeout delivers to, such as `gdrive:Takeout`.
4. **Options:** whether to delete archives from Drive after importing, whether Plex will show the library
   (this turns on `--live-videos separate` and `--write-exif`), and whether to recreate albums as `Albums/` links.
5. **Hourly sync:** installs a systemd timer if your system has one, otherwise a crontab entry. On a NAS without either,
   it prints the command to add to the NAS's own task scheduler.

For each folder, setup creates it if needed, checks you can write to it, and shows the free space.
It also warns if the folder is on a separate or network drive. Run setup again any time to change
something: your previous answers are the defaults. Run it as your normal user, not with `sudo`.

The answers are saved to `~/.config/media_backup/config.json`. Both scripts use them as defaults,
so these are all you need once setup is done:

```bash
python3 takeout_sync.py sync
```

```bash
python3 gphotos_backup.py import ~/Downloads/takeout-*.zip
```

```bash
python3 gphotos_backup.py report --verify
```

Command-line options still override the settings, for example `--dest /other/folder` or
`--no-delete-remote`. To view or change a single setting:

```bash
python3 media_config.py show
```

```bash
python3 media_config.py set write_exif=true
```

**Drives that aren't always mounted.** Setup puts a `.media_backup_library` marker file in the library
folder. If the library comes from your settings and the marker is missing, the scripts stop with an
error instead of importing. If the download folder from your settings doesn't exist, the sync stops too.
Without these checks, a USB disk or network share that wasn't mounted would leave an empty folder behind,
and the backup would quietly fill your main disk. If you move the library, recreate the marker with
`python3 media_config.py mark-library /new/path`.

Setup can also run without questions, which is handy on a NAS:

```bash
./install.sh -y --setup --dest=/volume1/photos --staging=/volume1/takeout-staging \
    --remote=gdrive:Takeout --plex --schedule
```

Any question not answered with an option takes its default.

## Running in Docker (recommended on Unraid)

The Docker image contains Python, rclone and exiftool, so nothing is installed on the server
itself. On Unraid this is the simplest route: no plugins, no flash drive tricks, and it survives
reboots like any other container. It runs the hourly sync itself, so there is no cron to set up.

```mermaid
flowchart LR
    subgraph HOST["Server (e.g. Unraid)"]
        LIBH[("Photo library<br/>/mnt/user/photos/GooglePhotos")]
        STGH[("Download folder<br/>.../appdata/media-backup/staging")]
        CFGH[("Settings + Drive connection<br/>.../appdata/media-backup/config")]
        IMPH[("Your own downloads<br/>(optional)")]
        PLEX["Plex container"]
    end
    subgraph C["media-backup container (runs as 99:100)"]
        LOOP["every SYNC_INTERVAL_MINUTES:<br/>takeout_sync.py sync"] --> GB["gphotos_backup.py import"]
    end
    DR[("Google Drive<br/>Takeout folder")] -->|rclone| LOOP
    LIBH <-->|/photos| GB
    STGH <-->|/staging| LOOP
    CFGH <-->|/config| LOOP
    IMPH -->|/import read-only| GB
    LIBH -->|read-only| PLEX
```

### 1. Get the code onto the server

In the Unraid terminal (the `>_` icon in the web UI):

```bash
git clone -b init https://github.com/williamajones4/media_backup.git /mnt/user/appdata/media_backup
```

After the pull request is merged, use `main` instead of `init`.

### 2. Create the container

```bash
bash /mnt/user/appdata/media_backup/docker/setup-container.sh
```

It asks for your folders and options (press Enter to accept each default), builds the image, and
starts a container named `media-backup` that restarts with the server. The defaults on Unraid:

| Inside the container | On the server | What it holds |
|---|---|---|
| `/photos` | `/mnt/user/photos/GooglePhotos` | The backup library. Plex can read it. |
| `/staging` | `/mnt/user/appdata/media-backup/staging` | One Takeout export at a time while it's imported |
| `/config` | `/mnt/user/appdata/media-backup/config` | Settings and the Google Drive connection |
| `/import` (optional) | a folder you choose | Takeout archives you downloaded yourself, mounted read-only |

Your answers are saved in `/mnt/user/appdata/media-backup/container.conf`. To change them, run the
script again. Use the script rather than the container's **Edit** button in the Docker tab, because
the container was made by the script and not from an Unraid template. You can still start, stop
and view logs from the Docker tab.

The container refuses to start if `/photos`, `/staging` or `/config` isn't mapped to a folder on the
server, since files written inside the container are lost when it is recreated. Files are written
as user 99 and group 100 (Unraid's `nobody:users`), like other Unraid containers.

### 3. Connect Google Drive (once)

```bash
docker exec -it media-backup media-backup guide
docker exec -it media-backup media-backup rclone config
```

The first command prints the answers to give `rclone config`. The server has no browser, so you
finish signing in on your laptop, and the guide explains how. The connection is saved in `/config`,
so it survives updates and reboots. The next hourly check picks it up, or run a sync straight away.

### Everyday commands

| Command | What it does |
|---|---|
| `docker logs -f media-backup` | Watch the sync log |
| `docker exec media-backup media-backup sync` | Check Drive and import now |
| `docker exec media-backup media-backup status` | Your Takeout schedule and what's been imported |
| `docker exec media-backup media-backup import` | Import the archives in `/import` |
| `docker exec media-backup media-backup report --verify` | Whether it's safe to delete from Google Photos |
| `docker exec media-backup media-backup verify` | Re-check every file in the library |
| `docker exec media-backup media-backup settings` | Show the settings in use |

**Updating:** `cd /mnt/user/appdata/media_backup && git pull`, then
`bash docker/setup-container.sh -y`. That rebuilds the image and recreates the container with your
saved answers. Your photos, settings and Drive connection stay in their folders. Unraid's Docker tab
may show the update status as "not available" for this container because the image is built
locally. That's expected.

**Container variables** (the script sets these; listed for anyone using `docker run` or Compose):

| Variable | Default | Meaning |
|---|---|---|
| `REMOTE` | `gdrive:Takeout` | rclone remote and folder where Takeout delivers |
| `DELETE_REMOTE` | `false` | Delete archives from Drive after a successful import |
| `PLEX` | `false` | `true` writes missing dates into files and moves Live Photo clips to `LivePhotos/` |
| `ALBUM_LINKS` | `symlink` | `symlink`, `hardlink` or `none` |
| `SYNC_INTERVAL_MINUTES` | `60` | How often to check Drive. `0` = only when you run `sync` |
| `PUID` / `PGID` / `UMASK` | `99` / `100` / `002` | Owner and permissions of the files written |
| `TZ` | `UTC` | Time zone, used to pick each photo's `YYYY/MM` folder |

Plex: map the library folder into the Plex container as described in [Plex in Docker](#plex-in-docker).

## Running on Unraid

> **Simplest:** use [Docker](#running-in-docker-recommended-on-unraid) instead. This section is for
> running the scripts directly on Unraid, without a container.

Unraid runs from memory. At every reboot, only the USB flash drive (`/boot`) and your array and
pools (`/mnt/...`) are kept, and everything else starts fresh. `install.sh` detects Unraid and
adjusts for this:

| Piece | Normal Linux | On Unraid |
|---|---|---|
| Installing rclone and exiftool | apt, dnf, pacman, zypper or Homebrew | Explains which plugin to install, since Unraid has no package manager |
| Settings file | `~/.config/media_backup/config.json` | `/boot/config/media_backup/config.json` (flash drive) |
| rclone's Google Drive connection | rclone's usual place | If rclone keeps it somewhere that's erased at reboot, setup copies it to `/boot/config/rclone/rclone.conf` and the sync uses that copy |
| Hourly schedule | systemd timer or crontab | `/boot/config/plugins/dynamix/media_backup-takeout-sync.cron`, loaded with `update_cron` |
| Sync log | `journalctl` or `~/takeout-sync.log` | `takeout-sync.log` in the download folder |
| Folders | anywhere you can write | must be inside a share, disk or pool under `/mnt`. Setup refuses anything that would be erased |

> This has been tested on a simulated Unraid layout, not on a real Unraid server yet. If something
> doesn't match your server, the [User Scripts option](#scheduling-with-user-scripts-instead) below
> is a reliable fallback for the schedule.

### 1. Install the tools from the Apps tab

- **Python 3.9 or newer:** check with `python3 --version` in the Unraid terminal. If it's missing,
  search the **Apps** tab (Community Applications) for "python" and install a plugin that provides
  Python 3. The long-standing "Python 3 for UNRAID" plugin's support ended in November 2026.
- **rclone:** included with Unraid 7.2 and later. On older versions, install the **rclone** plugin from the Apps tab.
- **exiftool** (optional, for correct dates in Plex): there's no plugin. If `perl -v` works, download
  Image-ExifTool from <https://exiftool.org>, unpack it into a share so the program is at
  `/mnt/user/appdata/exiftool/exiftool`, and save its location:

  ```bash
  python3 /mnt/user/appdata/media_backup/media_config.py set exiftool=/mnt/user/appdata/exiftool/exiftool
  ```

### 2. Put media_backup on a share

A copy anywhere else, such as `/root`, disappears at reboot, and the hourly sync with it.
Setup warns and stops if you run it from there. Open the terminal (the `>_` icon in the web UI, or SSH):

```bash
git clone -b init https://github.com/williamajones4/media_backup.git /mnt/user/appdata/media_backup
```

After the pull request is merged, use `main` instead of `init`. If `git` isn't available, download
the ZIP from the repository's GitHub page and unzip it to the same place.

### 3. Run the installer

```bash
cd /mnt/user/appdata/media_backup && bash install.sh
```

1. It lists any plugins you still need, then offers the folder setup.
2. **Connect Google Drive** when it shows the rclone guide. An Unraid server has no browser, so you
   sign in on your laptop, and the guide walks you through it. If the connection needs to live on the
   flash drive, the guide's commands already include `--config /boot/config/rclone/rclone.conf`.
3. **Choose folders.** The defaults are `/mnt/user/photos/GooglePhotos` for the library and
   `/mnt/user/appdata/media_backup/staging` for downloads.
   - A top-level folder under `/mnt/user` is a share. To pick a share's disks and cache yourself,
     create it in **Shares → Add Share** before running setup. Otherwise it's created with default settings.
   - For the download folder, a share that uses a cache pool makes downloads and imports much faster
     than writing straight to the parity array.
4. **Answer the options and the hourly sync question.** The schedule is saved on the flash drive and
   loaded right away. Its log is `takeout-sync.log` in your download folder.

If the array is stopped when the sync runs, the library's marker file is missing, so the sync stops
with an error instead of writing photos into memory.

### Scheduling with User Scripts instead

If the schedule doesn't show up in `/etc/cron.d/root` after running `update_cron` or rebooting,
use the **User Scripts** plugin from the Apps tab. Some Unraid versions have had bugs in how
`update_cron` runs at boot.

1. Delete `/boot/config/plugins/dynamix/media_backup-takeout-sync.cron`, then run `update_cron`, so the sync doesn't run twice.
2. In **Settings → User Scripts**, add a new script with:

   ```bash
   #!/bin/bash
   python3 /mnt/user/appdata/media_backup/takeout_sync.py sync
   ```

3. Set its schedule to **Custom** with `17 * * * *` (17 minutes past every hour).

### Plex in Docker

On Unraid, Plex usually runs as a Docker container that only sees the folders you map into it.
Edit the Plex container and add a path: set **Host path** to your library folder (for example
`/mnt/user/photos/GooglePhotos`) and **Container path** to something like `/photos`. Read-only is fine.
Then create a Photos library in Plex pointing at `/photos`. The `.plexignore` file works the same inside
the container, so `Albums/` and `LivePhotos/` stay hidden.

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
  LivePhotos/2019/07/IMG_1234.MP4  Live Photo clips, only with --live-videos separate
  .gphotos_backup.sqlite        manifest: hashes, dates, albums, import history
  .plexignore                   tells Plex to skip Albums/ and LivePhotos/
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
| `--live-videos keep\|separate\|skip` | Live Photo motion clips: keep them next to the photo (default), move them to `LivePhotos/`, or don't import them. `skip` makes `report` refuse to call anything safe to delete |
| `--no-plexignore` | Don't create `.plexignore`. It's created only if missing, and never overwritten |
| `--no-json` | Don't keep the `.json` metadata next to each file |
| `--dry-run -v` | Show where each file would go without copying anything |

### How `gphotos_backup.py` works

An `import` reads the archives in two passes. Takeout sometimes puts a photo and its
`.json` metadata in different archives, so all metadata is collected before any
photo is copied.

```mermaid
flowchart TD
    SRC["Takeout sources<br/>.zip / .tgz / extracted folders"] --> PI["Create .plexignore if missing<br/>start an import_run record"]
    PI --> B

    subgraph P1["Pass 1: index the metadata"]
        B["Open every .json in every archive"] --> C{"Has title and<br/>photoTakenTime?"}
        C -->|yes| D["Add to sidecar index<br/>key: folder + file name"]
        C -->|"no (album metadata.json etc.)"| X1["Ignore"]
    end

    D --> E
    subgraph P2["Pass 2: each photo or video"]
        E{"In Trash / Bin?"} -->|yes| X2["Skip<br/>unless --include-trash"]
        E -->|no| LV{"Live Photo clip?<br/>short MOV/MP4 named<br/>like a HEIC/JPG"}
        LV -->|"yes + --live-videos skip"| X3["Skip, count it"]
        LV -->|"no, or keep / separate"| F["Find its sidecar<br/>handles .supplemental-metadata,<br/>51-char truncation, IMG(1).jpg,<br/>-edited, Live Photo videos"]
        F --> G{"Date in sidecar?"}
        G -->|yes| H["Target folder YYYY/MM<br/>LivePhotos/YYYY/MM for clips<br/>with --live-videos separate"]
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
        S --> RM["Record that this export<br/>contained the item (run_media)"]
    end

    RM --> T["--album-links: build Albums/ links"]
    T --> U["Print summary"]
```

The manifest, `.gphotos_backup.sqlite`, is what makes re-runs incremental and lets `verify` find damaged files:

| Table | Columns | Purpose |
|---|---|---|
| `media` | `sha256`, `file_sha256`, `path`, `original_name`, `taken`, `date_source`, `size`, `source`, `added` | One row per unique photo. `sha256` is the hash of the bytes Google exported and is used to spot duplicates. `file_sha256` is the hash of the stored file, which differs after `--write-exif`. `verify` checks it. |
| `album` | `sha256`, `album` | Which albums each photo was in (folders other than `Photos from YYYY`). Used for `--album-links`. |
| `import_run` | `started`, `finished`, `export_time`, `sources`, `seen`, `copied`, `duplicates`, `skipped_live`, `errors` | One row per import. `export_time` comes from the `takeout-YYYYMMDDTHHMMSSZ` archive name, and is empty for archives you renamed or folders you extracted. |
| `run_media` | `run_id`, `sha256` | Exactly which items each import's export contained, including ones already backed up. `report` uses it to prove what was in Google Photos at export time. |

`verify` re-hashes every file listed in `media` and reports any that are **MISSING** or **CORRUPT**.

### 3. Check the backup later

```bash
python3 gphotos_backup.py verify --dest /mnt/backup/photos
```

Re-hashes every file and reports any that are missing or corrupt.

### 4. Using it with Plex

Point a Plex **Photos** library at your `--dest` folder. You can then browse it by year and month,
and Plex plays the videos too. For the best results, import with:

```bash
python3 gphotos_backup.py import ~/Downloads/takeout-*.zip --dest /mnt/backup/photos \
    --write-exif --live-videos separate
```

- **`--write-exif`:** Plex's timeline uses the date stored *inside* each file (EXIF), not the file's date
  on disk or its folder. Camera and phone photos usually have it already. Screenshots, saved images,
  PNGs and some videos often don't, and Plex would show them on the wrong day. This option copies Google's
  date and location into those files only, and needs [exiftool](https://exiftool.org) installed.
- **`--live-videos separate`:** Takeout exports each iPhone Live Photo as a still photo plus a 2–3 second
  clip, and Plex would list each clip as its own video. This option moves the clips to `LivePhotos/`,
  which Plex skips, so they're still backed up but don't clutter Plex.
- **`.plexignore`:** created automatically the first time you import. It tells Plex to skip `Albums/`,
  where the `--album-links` links would make every album photo appear twice, and `LivePhotos/`.
  If the file already exists, it's left alone. Delete a line from it if you do want Plex to show that folder.
- The `.json` files and `.gphotos_backup.sqlite` aren't photos or videos, so Plex ignores them.
- Make sure the account Plex runs as can read the folder. HEIC photos need a recent Plex version.

### 5. Freeing up space in Google Photos

No Google API can delete photos, so deleting from Google Photos is always done by hand.
The `report` command tells you exactly what's safe to delete first:

```bash
python3 gphotos_backup.py report --dest /mnt/backup/photos --verify --csv ~/backed-up.csv
```

```
Integrity:       verified now, no problems
Latest export:   started 2026-12-01 08:00, imported 2026-12-01 10:47, 8,375 items, 0 errors
                 8,375 of the 8,402 items in your backup were in this export

Month          Photos  Videos  Live       Size  In export  Safe to delete
2025-07           212       9    31    1.9 GiB        252  yes
2026-11           140       6    18    1.2 GiB        164  up to 2026-11-24
unknown-date       12       0     0   20.1 MiB         12  see note

Verdict: items TAKEN BEFORE 2026-11-24 that were in Google Photos on 2026-12-01 are backed up and verified.
```

```mermaid
flowchart TD
    A["report --verify"] --> B{"Every file present<br/>and its hash matches?"}
    B -->|no| N1["NOT SAFE<br/>restore or re-import the files"]
    B -->|yes| C{"A Takeout export imported<br/>with 0 errors?"}
    C -->|no| N2["NOT SAFE<br/>import an export first"]
    C -->|yes| D{"Live Photo clips skipped<br/>with --live-videos skip?"}
    D -->|yes| N3["NOT SAFE<br/>re-import with --live-videos separate"]
    D -->|no| E["Cutoff = export date minus<br/>--margin-days (default 7)"]
    E --> F["Per-month table<br/>optional CSV of every item"]
    F --> G["Warnings: export over 70 days old,<br/>undated items, a newer export failed"]
    G --> H["SAFE: delete items taken before the cutoff<br/>by hand, after the checklist"]
```

How it decides:

- **Proof the items are backed up.** Each import records exactly which items that export contained.
  If the most recent export imported with no errors, every item Google had on that date is in your backup.
- **Proof the files are intact.** `--verify` re-reads every file and checks its hash. Without it, the verdict is always "not safe".
- **The cutoff is a week before the export,** for photos that reached Google late, such as from a phone that was offline.
  Change it with `--margin-days`.
- **What the report can't know:** anything *added* to Google Photos after the export, even with an older date
  (a scan, a shared photo). It reminds you of this. The safest routine is: run a fresh Takeout,
  let it import, run the report, then delete.
- **Items with no date** are listed separately. In Google Photos they appear under the day they were
  uploaded, so a date range won't catch them.
- **`--csv`** writes every backed-up item with its original file name and whether it's safe to delete.
  You can search Google Photos by file name to double-check individual items.

The command exits with status `0` only when it's safe to delete, so you can use it in scripts.

Before deleting, keep a **second copy** of the library on another drive or a cloud backup,
because afterwards it's the only copy. Deleting in Google Photos can also remove the photos from synced phones and shared albums.
Deleted items sit in Trash for 60 days, and the space is freed when Trash is emptied.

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

Install [rclone](https://rclone.org/install/) (`./install.sh` does this). Then print the exact answers
to give `rclone config`, tailored to this machine:

```bash
./install.sh --rclone-guide
```

It detects whether a browser can open here for the Google sign-in. A desktop can sign in directly.
On a server or NAS, or over SSH, you sign in on another computer. Add `--desktop` or `--headless`
if it guesses wrong. `./install.sh` also prints this guide on its own whenever rclone has no
Google Drive connection yet. In short, `rclone config`:
`n` (new remote) → name `gdrive` → storage `drive` → leave client id/secret blank →
scope `1` (full access, needed for `--delete-remote`; use `2` read-only if you won't delete) →
accept the rest of the defaults and sign in. On a headless machine, choose "no" for auto config
and follow its `rclone authorize` instructions on a computer with a browser.

Check it works:

```bash
rclone lsf gdrive:Takeout
```

### 3. Run it

After `./install.sh --setup`, this is all it takes:

```bash
python3 takeout_sync.py sync --dry-run
```

Without saved settings, give the folders yourself:

```bash
python3 takeout_sync.py sync --remote gdrive:Takeout --staging ~/takeout-staging \
    --dest /mnt/backup/photos --delete-remote --dry-run
```

Drop `--dry-run` to do it for real. `--write-exif`, `--live-videos` and `--no-plexignore` work the same
as for `gphotos_backup.py`, so for Plex add `--write-exif --live-videos separate`. Each run:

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

**The easy way:** `./install.sh --setup` installs and starts the hourly schedule for you. It uses
a systemd timer if your system has one, otherwise a crontab entry. It also offers to keep the
schedule running after you log out.

To set it up by hand instead, edit the paths in `contrib/takeout-sync.service`, or remove the
options from its `ExecStart` line if you've saved settings, then:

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

Or with cron (Linux or macOS), via `crontab -e`:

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
