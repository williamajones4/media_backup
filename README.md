# media_backup

Keeps a local backup of your Google Photos library: a date-organized folder that Plex can read,
updated automatically from scheduled Google Takeout exports. It runs as a Docker container
(made for Unraid, works on any Docker host) with Python, rclone and exiftool included.

**Why Takeout?** Since 31 March 2025 the Google Photos Library API only lets apps read photos
*they uploaded themselves*, so tools that synced a whole library over the API no longer can.
Google Takeout is the supported way to get everything out.

## How it works

```mermaid
flowchart LR
    GP[("Google Photos")] -->|"scheduled export<br/>every 2 months"| TO["Google Takeout"]
    TO -->|"Add to Drive"| DR[("Google Drive<br/>Takeout folder")]
    TO -.->|"or download by hand"| IMP

    subgraph C["media-backup container (runs as 99:100)"]
        SYNC["every hour:<br/>takeout_sync.py sync"] --> GB["gphotos_backup.py import"]
    end

    subgraph HOST["Your server"]
        STG[("Download folder<br/>/staging")]
        LIB[("Photo library<br/>/photos<br/>YYYY/MM/photo.jpg + manifest")]
        CFG[("Drive connection<br/>/config")]
        IMP[("Your own downloads<br/>/import, optional")]
        PLEX["Plex"]
    end

    DR -->|rclone| SYNC
    SYNC -.->|"DELETE_REMOTE=true<br/>after success"| DR
    SYNC <--> STG
    CFG --> SYNC
    IMP --> GB
    GB --> LIB
    LIB -->|read-only| PLEX
```

| File | What it does |
|---|---|
| `takeout_sync.py` | Uses rclone to find complete Takeout exports on Google Drive, downloads them one at a time, imports them and cleans up. `status` works out your Takeout schedule. |
| `gphotos_backup.py` | Reads Takeout archives, matches each photo with its metadata, and copies it into `YYYY/MM/` folders, skipping duplicates. `verify` checks for missing or damaged files, and `report` says what's safe to delete from Google Photos. |
| `docker/media-backup` | The command inside the container: runs the hourly sync and the commands below. |
| `docker/setup-container.sh` | Asks for your folders, builds the image and creates the container. |
| `Dockerfile` | The image: Ubuntu with Python, rclone and exiftool. |
| `tests/` | Unit tests (`python3 -m unittest discover -s tests`). |

## Setup

### 1. Schedule Takeout exports to Google Drive

At <https://takeout.google.com>: click **Deselect all**, tick only **Google Photos**, then choose
**Delivery method: Add to Drive**, **Frequency: Export every 2 months for 1 year**, **.zip** or
**.tgz**, and **50 GB** parts. The archives arrive in a `Takeout` folder in My Drive.

> Archives count against your Google storage until they're removed. With `DELETE_REMOTE=true` the
> container removes them after a successful import. If your library is bigger than your free
> Drive space, deliver to Dropbox or OneDrive instead and point `REMOTE` at that rclone remote.

### 2. Get the code onto the server

In the Unraid terminal (the `>_` icon in the web UI):

```bash
git clone -b init https://github.com/williamajones4/media_backup.git /mnt/user/appdata/media_backup
```

After the pull request is merged, use `main` instead of `init`.

### 3. Create the container

```bash
bash /mnt/user/appdata/media_backup/docker/setup-container.sh
```

It asks for your folders and options (press Enter to keep each default), builds the image, and
starts a container named `media-backup` that restarts with the server. The defaults on Unraid:

| Inside the container | On the server | What it holds |
|---|---|---|
| `/photos` | `/mnt/user/photos/GooglePhotos` | The backup library |
| `/staging` | `/mnt/user/appdata/media-backup/staging` | One Takeout export at a time while it's imported. Needs room for one export; a cache pool makes it faster. |
| `/config` | `/mnt/user/appdata/media-backup/config` | The Google Drive connection |
| `/import` (optional) | a folder you choose | Takeout archives you downloaded yourself, mounted read-only |

Your answers are saved in `/mnt/user/appdata/media-backup/container.conf`; run the script again to
change them. Use the script rather than the container's **Edit** button in the Docker tab, because
the container wasn't made from an Unraid template. You can still start, stop and view logs there.

The container refuses to start if `/photos`, `/staging` or `/config` isn't mapped to a folder on the
server, because files written inside the container are lost when it's recreated. Files are written
as user 99, group 100 (Unraid's `nobody:users`).

### 4. Connect Google Drive (once)

```bash
docker exec -it media-backup media-backup guide
```

```bash
docker exec -it media-backup media-backup rclone config
```

The first command prints the answers to give `rclone config`. The server has no browser, so you
finish signing in on your laptop, and the guide explains how. The connection is saved in `/config`.
The next hourly check picks it up, or run `sync` straight away.

### Coming from the old `install.sh` setup

Earlier versions had an `install.sh` that installed the tools on the server itself and scheduled
the sync there. The container replaces all of it: the tools are in the image,
`docker/setup-container.sh` asks for the folders, and the container runs its own hourly sync.
If you ran `./install.sh --setup` before, do this once:

1. **Remove the old hourly job.** It would now fail every hour, because the scripts no longer
   read its settings file. On Unraid:

   ```bash
   rm -f /boot/config/plugins/dynamix/media_backup-takeout-sync.cron && update_cron
   ```

   On other Linux, whichever was set up: `systemctl --user disable --now takeout-sync.timer`
   (then delete `~/.config/systemd/user/takeout-sync.*`), or `crontab -e` and delete the line
   marked `# media_backup takeout-sync`.
2. **Use the same folders.** Give `setup-container.sh` the library and download folders you used
   before. The container then carries on from the same import history and skips everything
   already backed up.
3. **Keep your Google Drive connection** instead of signing in again: after creating the
   container, copy rclone's config into its `/config` folder and restart it. On Unraid:

   ```bash
   cp /boot/config/rclone/rclone.conf /mnt/user/appdata/media-backup/config/rclone/rclone.conf && docker restart media-backup
   ```

   If that file doesn't exist, the connection is in `~/.config/rclone/rclone.conf` instead.
4. **Tidy up (optional).** The old settings file (`/boot/config/media_backup/` on Unraid,
   `~/.config/media_backup/` elsewhere) and the `.media_backup_library` file in your library are no
   longer used and can be deleted. Don't use `install.sh` from an older copy of the code: it no
   longer matches the scripts.

## Everyday use

| Command | What it does |
|---|---|
| `docker logs -f media-backup` | Watch the sync log |
| `docker exec media-backup media-backup sync` | Check Drive and import now |
| `docker exec media-backup media-backup status` | Your Takeout schedule and what's been imported |
| `docker exec media-backup media-backup import` | Import the archives in `/import` |
| `docker exec media-backup media-backup report --verify` | Whether it's safe to delete from Google Photos |
| `docker exec media-backup media-backup verify` | Re-check every file in the library |

**Updating:** `cd /mnt/user/appdata/media_backup && git pull`, then `bash docker/setup-container.sh -y`.
That rebuilds the image and recreates the container with your saved answers; photos and the Drive
connection stay in their folders. Unraid's Docker tab may show the update status as "not available"
because the image is built locally. That's expected.

**Container variables.** The script sets these; they're listed for anyone using `docker run` or Compose.

| Variable | Default | Meaning |
|---|---|---|
| `REMOTE` | `gdrive:Takeout` | rclone remote and folder where Takeout delivers |
| `DELETE_REMOTE` | `false` | Delete archives from Drive after a successful import |
| `PLEX` | `false` | `true` turns on `WRITE_EXIF` and puts Live Photo clips in `LivePhotos/` (see [Plex](#using-it-with-plex)) |
| `WRITE_EXIF` | same as `PLEX` | Write Google's date and location into files that have none |
| `LIVE_VIDEOS` | `keep` (`separate` with Plex) | Live Photo clips: `keep` beside the photo, `separate` into `LivePhotos/`, or `skip` |
| `ALBUM_LINKS` | `symlink` | Recreate albums under `Albums/` as `symlink`s, `hardlink`s, or `none` |
| `SYNC_INTERVAL_MINUTES` | `60` | How often to check Drive. `0` = only when you run `sync` |
| `PUID` / `PGID` / `UMASK` | `99` / `100` / `002` | Owner and permissions of the files written |
| `TZ` | `UTC` | Time zone, used to pick each photo's `YYYY/MM` folder |

### What the library looks like

```
/photos/
  2019/07/IMG_1234.jpg          file time = when the photo was taken
  2019/07/IMG_1234.jpg.json     Google's original metadata (date, GPS, description…)
  unknown-date/…                files with no date in the metadata or file name
  Albums/Holiday/IMG_1234.jpg   links, so albums take no extra space
  LivePhotos/2019/07/IMG_1234.MP4  Live Photo clips, with LIVE_VIDEOS=separate
  .gphotos_backup.sqlite        manifest: hashes, dates, albums, import history
  .plexignore                   tells Plex to skip Albums/ and LivePhotos/
```

The import handles Takeout's quirks for you: a photo's metadata in a different archive from the
photo, `.supplemental-metadata.json` names, names cut short at 51 characters,
`IMG(1).jpg` ↔ `IMG.jpg(1).json`, `-edited` copies, and Live Photo clips. Photos are de-duplicated
by SHA-256 (album photos appear twice in Takeout), each new export only adds what's new, and Trash
is skipped.

## Using it with Plex

Set `PLEX=true` (the setup script asks), then map the library into the Plex container: edit the
Plex container, add a path with **Host path** set to your library folder (e.g.
`/mnt/user/photos/GooglePhotos`) and **Container path** `/photos`, read-only. Create a Photos
library in Plex pointing at `/photos`.

- **Dates:** Plex's timeline uses the date stored *inside* each file. Phone photos usually have it;
  screenshots, saved images and some videos often don't, and would show on the wrong day.
  `PLEX=true` writes Google's date and location into those files only.
- **Live Photos:** Takeout exports each iPhone Live Photo as a photo plus a 2–3 second clip, and Plex
  would list every clip as a video. `PLEX=true` moves the clips to `LivePhotos/`, which Plex skips.
- **`.plexignore`** is created on the first import and tells Plex to skip `Albums/`, where every
  album photo would otherwise appear twice, and `LivePhotos/`. It's never overwritten; delete a
  line to show that folder. The `.json` files and the manifest are ignored by Plex anyway.

## Freeing up space in Google Photos

No Google API can delete photos, so deleting from Google Photos is always done by hand.
The `report` command tells you exactly what's safe to delete first:

```bash
docker exec media-backup media-backup report --verify --csv /photos/backed-up.csv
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
    C -->|yes| D{"Live Photo clips skipped<br/>with LIVE_VIDEOS=skip?"}
    D -->|yes| N3["NOT SAFE<br/>re-import with LIVE_VIDEOS=separate"]
    D -->|no| E["Cutoff = export date minus<br/>--margin-days (default 7)"]
    E --> F["Per-month table<br/>optional CSV of every item"]
    F --> G["Warnings: export over 70 days old,<br/>undated items, a newer export failed"]
    G --> H["SAFE: delete items taken before the cutoff<br/>by hand, after the checklist"]
```

- **Proof the items are backed up:** each import records exactly which items that export contained.
  If the latest export imported with no errors, everything Google had on that date is in your backup.
- **Proof the files are intact:** `--verify` re-reads every file and checks its hash. Without it,
  the verdict is always "not safe".
- **The cutoff is a week before the export,** for photos that reached Google late, such as from a
  phone that was offline. Change it with `--margin-days`.
- **What it can't know:** anything *added* to Google Photos after the export, even with an older
  date (a scan, a shared photo). The safest routine: wait for a fresh export to import, run the
  report, then delete.
- **Items with no date** are listed separately: Google Photos shows them under the day they were
  uploaded, so a date range won't catch them.
- **`--csv`** lists every backed-up item with its original name, so you can search Google Photos by
  file name to double-check.

Before deleting, keep a **second copy** of the library on another drive or a cloud backup, because
afterwards it's the only copy. Deleting in Google Photos can also remove photos from synced phones
and shared albums. Deleted items stay in Trash for 60 days.

## Your Takeout schedule

Google has no API for reading your Takeout schedule, so the container checks Drive every hour
(listing a folder is cheap) and imports each export within a couple of hours of Google finishing
it. `status` works the schedule out from the timestamps in the archive names:

```
Schedule started:   2026-10-01 08:00 UTC
Exports so far:     2 of 6
Last export:        2026-12-01 08:00 UTC
Next export due:    2027-02-01 08:00 UTC
Schedule ends:      2027-08-01 08:00 UTC

  2026-10-01 08:00 UTC  imported 2026-10-01T11:02:13+00:00 (8211 new of 8211)
  2026-12-01 08:00 UTC  imported 2026-12-01T10:47:55+00:00 (164 new of 8375)
```

It flags an overdue export, and warns when the schedule is on its last export or has run out, so
you know to create a new one. Every sync logs these lines too.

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

Exports that don't fit the 2-month pattern, such as one you ran by hand, are still imported; they're
just left out of the schedule estimate.

## How it works inside

### Each sync (`takeout_sync.py`)

```mermaid
flowchart TD
    A["Container runs takeout_sync.py sync"] --> B{"Lock file held by<br/>another sync or import?"}
    B -->|yes| Z["Exit quietly"]
    B -->|no| C["rclone lsjson: list the Drive folder"]
    C --> D["Keep takeout-*.zip / .tgz<br/>group parts by export timestamp"]
    D --> E["Next export, oldest first"]
    E --> F{"Already in<br/>imported_exports.json?"}
    F -->|yes| F2["DELETE_REMOTE: remove<br/>leftover Drive copies"] --> E
    F -->|no| G{"Newest part older<br/>than 2 hours?"}
    G -->|"no: still uploading"| E
    G -->|yes| H{"Room in staging<br/>for the whole export?"}
    H -->|no| H2["Log problem, skip"] --> E
    H -->|yes| I["rclone copy all parts<br/>to staging/EXPORT_ID/<br/>(size + MD5 checked)"]
    I --> J["gphotos_backup.import_media"]
    J --> K{"Import errors?"}
    K -->|yes| K2["Keep archives<br/>retry next run"] --> E
    K -->|no| L["Record export in<br/>imported_exports.json"]
    L --> M["Delete local archives"]
    M --> N["DELETE_REMOTE:<br/>delete Drive copies"] --> E
    E -->|"no exports left"| O["Work out schedule<br/>log next export due"]
    O --> P["Refresh Albums/ links"]
```

If anything fails, the export is left in place and retried on the next run.

### Each import (`gphotos_backup.py`)

An import reads the archives in two passes, because Takeout sometimes puts a photo and its `.json`
metadata in different archives.

```mermaid
flowchart TD
    SRC["Takeout archives"] --> PI["Create .plexignore if missing<br/>start an import_run record"]
    PI --> B

    subgraph P1["Pass 1: index the metadata"]
        B["Open every .json in every archive"] --> C{"Has title and<br/>photoTakenTime?"}
        C -->|yes| D["Add to sidecar index<br/>key: folder + file name"]
        C -->|"no (album metadata.json etc.)"| X1["Ignore"]
    end

    D --> E
    subgraph P2["Pass 2: each photo or video"]
        E{"In Trash / Bin?"} -->|yes| X2["Skip"]
        E -->|no| LV{"Live Photo clip?<br/>short MOV/MP4 named<br/>like a HEIC/JPG"}
        LV -->|"yes + LIVE_VIDEOS=skip"| X3["Skip, count it"]
        LV -->|"no, or keep / separate"| F["Find its sidecar<br/>handles .supplemental-metadata,<br/>51-char truncation, IMG(1).jpg,<br/>-edited, Live Photo videos"]
        F --> G{"Date in sidecar?"}
        G -->|yes| H["Target folder YYYY/MM<br/>LivePhotos/YYYY/MM for clips<br/>with LIVE_VIDEOS=separate"]
        G -->|no| I{"Date in file name?<br/>IMG_20190704_153000.jpg"}
        I -->|yes| H
        I -->|no| J["Target folder unknown-date/"]
        H --> K["Stream into a temp file<br/>while computing SHA-256"]
        J --> K
        K --> L{"Hash already<br/>in manifest?"}
        L -->|yes| M["Delete temp copy<br/>count as already backed up"]
        L -->|no| N["Move into library<br/>add _1 if the name is taken"]
        N --> O["WRITE_EXIF: exiftool adds<br/>date/GPS only where missing"]
        O --> Q["Set file time to capture time<br/>save Google .json beside it"]
        Q --> R["Insert row into manifest"]
        M --> S["Record album membership"]
        R --> S
        S --> RM["Record that this export<br/>contained the item"]
    end

    RM --> T["Build Albums/ links"]
    T --> U["Print summary"]
```

The manifest, `.gphotos_backup.sqlite`, makes imports incremental and lets `verify` and `report`
prove what's backed up:

| Table | Purpose |
|---|---|
| `media` | One row per unique photo: path, capture date, the hash of Google's bytes (for spotting duplicates) and of the stored file (checked by `verify`; differs after EXIF writing). |
| `album` | Which albums each photo was in. Used for the `Albums/` links. |
| `import_run` | One row per import, with the export's date from the archive name and its counts. |
| `run_media` | Exactly which items each export contained, including ones already backed up. `report` relies on it. |

## Without Docker

Both scripts use only Python's standard library (3.9+), so they also run directly on any Linux or
macOS machine with [rclone](https://rclone.org/install/) installed, and
[exiftool](https://exiftool.org) for `--write-exif`. Pass the folders as flags; `--help` lists
the rest:

```bash
python3 gphotos_backup.py import ~/Downloads/takeout-*.zip --dest ~/GooglePhotos --album-links symlink
```

```bash
python3 takeout_sync.py sync --remote gdrive:Takeout --staging ~/takeout-staging --dest ~/GooglePhotos
```

Scheduling is then up to you, for example with cron.

## Tests

```bash
python3 -m unittest discover -s tests -v
```
