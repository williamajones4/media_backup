#!/usr/bin/env bash
# Build the media-backup image and (re)create its container. Run it on the
# server, e.g. on Unraid's terminal:
#
#   bash /mnt/user/appdata/media_backup/docker/setup-container.sh
#
# It asks for your folders the first time and remembers the answers in
# APPDATA/container.conf. Run it again to change them, or after a "git pull" to
# update: it rebuilds the image and recreates the container. Photos, downloads,
# settings and the Google Drive connection live in host folders and are kept.
#
#   -y            use the saved answers without asking
#   --no-build    reuse the existing image
#   --appdata=DIR where settings live (default /mnt/user/appdata/media-backup
#                 on Unraid, ~/.config/media-backup-docker elsewhere)

set -euo pipefail

REPO_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
NAME=${CONTAINER_NAME:-media-backup}
IMAGE=${IMAGE:-media-backup:latest}
DOCKER=${DOCKER:-docker}
UNRAID_VERSION_FILE=${MEDIA_BACKUP_UNRAID_VERSION_FILE:-/etc/unraid-version}

YES=0 BUILD=1 APPDATA=""
for arg in "$@"; do
    case "$arg" in
        -y|--yes) YES=1 ;;
        --no-build) BUILD=0 ;;
        --appdata=*) APPDATA=${arg#*=} ;;
        -h|--help) sed -n '2,16s/^# \{0,1\}//p' "$0"; exit 0 ;;
        *) echo "unknown option: $arg" >&2; exit 2 ;;
    esac
done

UNRAID=0
[ -f "$UNRAID_VERSION_FILE" ] && UNRAID=1

die() { echo "error: $*" >&2; exit 1; }

command -v "$DOCKER" >/dev/null 2>&1 || die "docker isn't installed (on Unraid: Settings > Docker > Enable Docker)"
"$DOCKER" info >/dev/null 2>&1 || die "can't talk to Docker. Is it running, and are you root (or in the docker group)?"

if [ -z "$APPDATA" ]; then
    if [ $UNRAID = 1 ]; then APPDATA=/mnt/user/appdata/media-backup
    else APPDATA=${XDG_CONFIG_HOME:-$HOME/.config}/media-backup-docker; fi
fi
CONF=$APPDATA/container.conf

# Saved answers: KEY=value lines, read without running them.
declare -A S=(
    [PHOTOS]="" [STAGING]="" [IMPORT]="" [REMOTE]="gdrive:Takeout"
    [DELETE_REMOTE]="false" [PLEX]="false" [ALBUM_LINKS]="symlink"
    [SYNC_INTERVAL_MINUTES]="60" [TZ]="" [PUID]="" [PGID]=""
)
if [ -f "$CONF" ]; then
    while IFS= read -r line; do
        case "$line" in ''|\#*) continue ;; esac
        key=${line%%=*} val=${line#*=}
        [ -n "${S[$key]+x}" ] && S[$key]=$val
    done <"$CONF"
fi

if [ $UNRAID = 1 ]; then
    : "${S[PHOTOS]:=/mnt/user/photos/GooglePhotos}"
    : "${S[STAGING]:=/mnt/user/appdata/media-backup/staging}"
    : "${S[PUID]:=99}" "${S[PGID]:=100}"
else
    : "${S[PHOTOS]:=$HOME/GooglePhotos}"
    : "${S[STAGING]:=$HOME/GooglePhotos-staging}"
    : "${S[PUID]:=$(id -u)}" "${S[PGID]:=$(id -g)}"
fi
if [ -z "${S[TZ]}" ]; then
    S[TZ]=$(readlink /etc/localtime 2>/dev/null | sed -n 's|.*zoneinfo/||p')
    [ -n "${S[TZ]}" ] || S[TZ]=$(cat /etc/timezone 2>/dev/null || echo UTC)
fi

interactive() { [ $YES = 0 ] && [ -t 0 ]; }

ask() {   # key, question
    local key=$1 q=$2 reply
    interactive || return 0
    read -r -p "$q [${S[$key]:-none}]: " reply
    case "$reply" in
        "") ;;
        -) S[$key]="" ;;
        *) S[$key]=$reply ;;
    esac
}

ask_bool() {   # key, question
    local key=$1 q=$2 reply def=n
    [ "${S[$key]}" = true ] && def=y
    interactive || return 0
    while true; do
        read -r -p "$q [$def]: " reply
        case "${reply:-$def}" in
            y|Y|yes) S[$key]=true; return ;;
            n|N|no) S[$key]=false; return ;;
        esac
    done
}

check_dir() {   # path, description
    local dir=$1 what=$2
    case "$dir" in
        /*) ;;
        *) die "$what must be a full path starting with /: $dir" ;;
    esac
    if [ $UNRAID = 1 ]; then
        case "$dir" in
            /mnt/*/*) ;;
            /mnt/*) die "$what can't be a share root like $dir: use a folder inside it" ;;
            *) die "$what must be under /mnt on Unraid (everything else is erased at reboot): $dir" ;;
        esac
    fi
}

cat <<EOF
media-backup container setup
Settings are kept in $CONF
Press Enter to keep the value in brackets.

EOF
ask PHOTOS  "Photo library folder (the backup itself; Plex can read it)"
ask STAGING "Download folder for Takeout archives (needs room for one export)"
ask IMPORT  "Folder of Takeout archives you download yourself, or - for none"
ask REMOTE  "rclone remote and Drive folder where Takeout delivers"
ask_bool DELETE_REMOTE "Delete archives from Google Drive after a successful import? (y/n)"
ask_bool PLEX "Tune the library for Plex (dates in files, Live Photo clips apart)? (y/n)"
ask ALBUM_LINKS "Album folders: symlink, hardlink or none"
ask SYNC_INTERVAL_MINUTES "Check Drive every how many minutes (0 = never)"
ask TZ   "Time zone"
ask PUID "User id that owns the files"
ask PGID "Group id that owns the files"

check_dir "${S[PHOTOS]}" "Photo library"
check_dir "${S[STAGING]}" "Download folder"
[ -z "${S[IMPORT]}" ] || check_dir "${S[IMPORT]}" "Import folder"
case "${S[PHOTOS]}/" in "${S[STAGING]}"/*) die "the photo library can't be inside the download folder" ;; esac
case "${S[STAGING]}/" in "${S[PHOTOS]}"/*) die "the download folder can't be inside the photo library" ;; esac
case "${S[ALBUM_LINKS]}" in symlink|hardlink|none) ;; *) die "album links must be symlink, hardlink or none" ;; esac
case "${S[SYNC_INTERVAL_MINUTES]}" in ''|*[!0-9]*) die "the interval must be a whole number of minutes" ;; esac
case "${S[REMOTE]}" in *:*) ;; *) die "the Drive location must look like gdrive:Takeout" ;; esac

mkdir -p "$APPDATA/config" "${S[PHOTOS]}" "${S[STAGING]}"
chown "${S[PUID]}:${S[PGID]}" "$APPDATA/config" "${S[PHOTOS]}" "${S[STAGING]}" 2>/dev/null || true

{
    echo "# media-backup container settings, written by docker/setup-container.sh"
    for key in PHOTOS STAGING IMPORT REMOTE DELETE_REMOTE PLEX ALBUM_LINKS SYNC_INTERVAL_MINUTES TZ PUID PGID; do
        echo "$key=${S[$key]}"
    done
} >"$CONF"

if [ $BUILD = 1 ]; then
    echo
    echo "Building $IMAGE from $REPO_DIR ..."
    "$DOCKER" build -t "$IMAGE" "$REPO_DIR"
fi

run_args=(
    -d --name "$NAME" --restart unless-stopped
    -v "${S[PHOTOS]}:/photos"
    -v "${S[STAGING]}:/staging"
    -v "$APPDATA/config:/config"
    -e "REMOTE=${S[REMOTE]}"
    -e "DELETE_REMOTE=${S[DELETE_REMOTE]}"
    -e "PLEX=${S[PLEX]}"
    -e "ALBUM_LINKS=${S[ALBUM_LINKS]}"
    -e "SYNC_INTERVAL_MINUTES=${S[SYNC_INTERVAL_MINUTES]}"
    -e "TZ=${S[TZ]}"
    -e "PUID=${S[PUID]}" -e "PGID=${S[PGID]}"
    -e "CONTAINER_NAME=$NAME"
)
[ -z "${S[IMPORT]}" ] || run_args+=(-v "${S[IMPORT]}:/import:ro")

if "$DOCKER" container inspect "$NAME" >/dev/null 2>&1; then
    echo "Replacing the existing $NAME container (your files are kept)."
    "$DOCKER" rm -f "$NAME" >/dev/null
fi
"$DOCKER" run "${run_args[@]}" "$IMAGE" >/dev/null
sleep 2
if [ "$("$DOCKER" container inspect -f '{{.State.Running}}' "$NAME")" != true ]; then
    "$DOCKER" logs "$NAME" >&2 || true
    die "the container stopped straight away (log above)"
fi

cat <<EOF

The $NAME container is running. Next steps:

1. Connect Google Drive (once). See which answers to give rclone:
       docker exec -it $NAME media-backup guide
   then run:
       docker exec -it $NAME media-backup rclone config
2. Watch it work:   docker logs -f $NAME
   Your Takeout schedule:   docker exec $NAME media-backup status
   Sync right now:          docker exec $NAME media-backup sync
EOF
[ -z "${S[IMPORT]}" ] || echo "   Import archives in ${S[IMPORT]}:   docker exec $NAME media-backup import"
cat <<EOF
   Safe to delete from Google Photos?   docker exec $NAME media-backup report --verify

To update later: git pull in $REPO_DIR, then run this script again with -y.
EOF
