# media_backup in a container: Python, rclone and exiftool are included, so
# nothing has to be installed on the host (handy on Unraid).
#
#   docker build -t media-backup .
#   docker/setup-container.sh     asks for your folders, builds and starts it
#
# Inside the container: /photos = photo library, /staging = download folder,
# /config = settings and rclone's Google Drive connection, /import (optional,
# read-only) = Takeout archives you downloaded yourself.
FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
        python3 rclone libimage-exiftool-perl tzdata ca-certificates util-linux \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY gphotos_backup.py takeout_sync.py media_config.py install.sh /app/
COPY docker/media-backup /usr/local/bin/media-backup
RUN chmod 755 /usr/local/bin/media-backup /app/install.sh

# Settings (all can be changed with -e when creating the container):
#   REMOTE                 rclone path of the Takeout folder
#   DELETE_REMOTE          delete archives from Drive once imported
#   PLEX                   true: Live Photo clips to LivePhotos/, write missing dates
#   ALBUM_LINKS            symlink | hardlink | none
#   SYNC_INTERVAL_MINUTES  how often to check Drive; 0 = never (run syncs by hand)
#   PUID / PGID / UMASK    owner and permissions of files written (Unraid: 99/100)
#   TZ                     time zone, used for the YYYY/MM folder of each photo
ENV REMOTE=gdrive:Takeout \
    DELETE_REMOTE=false \
    PLEX=false \
    ALBUM_LINKS=symlink \
    SYNC_INTERVAL_MINUTES=60 \
    PUID=99 \
    PGID=100 \
    UMASK=002 \
    TZ=UTC \
    MEDIA_BACKUP_CONFIG=/config/config.json \
    RCLONE_CONFIG=/config/rclone/rclone.conf \
    PYTHONUNBUFFERED=1

ENTRYPOINT ["media-backup"]
CMD ["daemon"]
