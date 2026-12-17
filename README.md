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

### Tests

```bash
python3 -m unittest discover -s tests -v
```
