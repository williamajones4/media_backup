#!/usr/bin/env bash
# Install the programs media_backup needs: rclone and exiftool.
# The Python scripts need no pip packages, only Python 3.9+.
#
#   ./install.sh               install whatever is missing (asks first)
#   ./install.sh --check       only report what is installed
#   ./install.sh -y            don't ask for confirmation
#   ./install.sh --no-exiftool skip exiftool (only needed for --write-exif)
#   ./install.sh --no-rclone   skip rclone (only needed for takeout_sync.py)
#   ./install.sh --rclone-guide  print the answers for 'rclone config' and exit
#       add --headless or --desktop to override the browser detection
#   ./install.sh --setup       choose the library and download folders and
#                              set up the hourly sync (asked after installing too)
#       answers can be given up front: --dest=DIR --staging=DIR --remote=NAME:PATH
#       --plex / --no-plex   --schedule / --no-schedule; with -y the rest
#       use their defaults
#
# Supports apt (Debian/Ubuntu), dnf (Fedora/RHEL), pacman (Arch),
# zypper (openSUSE) and Homebrew (macOS). On Unraid it explains which plugins
# to install, and keeps settings and the schedule on the flash drive.

set -euo pipefail

CHECK_ONLY=0
ASSUME_YES=0
WANT_RCLONE=1
WANT_EXIFTOOL=1
GUIDE_ONLY=0
FORCE_MODE=""
SETUP_ONLY=0
OPT_DEST=""
OPT_STAGING=""
OPT_REMOTE=""
OPT_PLEX=""        # yes | no | "" (ask)
OPT_SCHEDULE=""    # yes | no | "" (ask)

REPO_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)

# Unraid runs from memory: only the flash drive (/boot) and /mnt survive a
# reboot. The MEDIA_BACKUP_UNRAID_* variables exist only so tests can simulate it.
UNRAID_VERSION_FILE=${MEDIA_BACKUP_UNRAID_VERSION_FILE:-/etc/unraid-version}
UNRAID_FLASH=${MEDIA_BACKUP_UNRAID_FLASH:-/boot}
UNRAID_CRON_TABLE=${MEDIA_BACKUP_UNRAID_CRON_TABLE:-/etc/cron.d/root}
is_unraid() { [ -e "$UNRAID_VERSION_FILE" ]; }
on_unraid_storage() {   # does PATH survive an Unraid reboot?
    case "$1" in /mnt/*|"$UNRAID_FLASH"/*) return 0 ;; *) return 1 ;; esac
}
RCLONE_CONF_OVERRIDE=""   # rclone config file chosen during this run's setup

usage() { sed -n '2,22s/^# \{0,1\}//p' "$0"; }

for arg in "$@"; do
    case "$arg" in
        --check) CHECK_ONLY=1 ;;
        -y|--yes) ASSUME_YES=1 ;;
        --no-rclone) WANT_RCLONE=0 ;;
        --no-exiftool) WANT_EXIFTOOL=0 ;;
        --rclone-guide) GUIDE_ONLY=1 ;;
        --headless) FORCE_MODE=headless ;;
        --desktop) FORCE_MODE=desktop ;;
        --setup) SETUP_ONLY=1 ;;
        --dest=*) OPT_DEST=${arg#*=} ;;
        --staging=*) OPT_STAGING=${arg#*=} ;;
        --remote=*) OPT_REMOTE=${arg#*=} ;;
        --plex) OPT_PLEX=yes ;;
        --no-plex) OPT_PLEX=no ;;
        --schedule) OPT_SCHEDULE=yes ;;
        --no-schedule) OPT_SCHEDULE=no ;;
        -h|--help) usage; exit 0 ;;
        *) echo "Unknown option: $arg" >&2; usage >&2; exit 2 ;;
    esac
done

if [ -t 1 ]; then
    OK=$'\e[32m✓\e[0m'; BAD=$'\e[31m✗\e[0m'; SKIP=$'\e[90m-\e[0m'; B=$'\e[1m'; N=$'\e[0m'
else
    OK="OK"; BAD="ERROR"; SKIP="-"; B=""; N=""
fi

# ---------------------------------------------------------------- rclone guide

# Can rclone open a web browser on this machine for the Google sign-in?
# Sets MODE to "desktop" or "headless", and DETECT_REASON to why.
MODE=""
DETECT_REASON=""
detect_browser_mode() {
    if [ -n "$FORCE_MODE" ]; then
        DETECT_REASON="set with --$FORCE_MODE"
        MODE=$FORCE_MODE
    elif [ -n "${SSH_CONNECTION:-}${SSH_CLIENT:-}${SSH_TTY:-}" ]; then
        # Even with X forwarding, Google's sign-in must reach a small web
        # server rclone runs on THIS machine, which your own browser can't.
        DETECT_REASON="you are connected over SSH, so use a browser on another computer"
        MODE=headless
    elif [ "$(uname -s)" = Darwin ]; then
        DETECT_REASON="macOS desktop session"
        MODE=desktop
    elif [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]; then
        DETECT_REASON="a graphical desktop is running"
        MODE=desktop
    else
        DETECT_REASON="no graphical desktop found (server, NAS or console)"
        MODE=headless
    fi
}

# Run rclone as the user who will run the sync, even under sudo: rclone keeps
# its Drive connection in that user's home directory.
rclone_as_user() {
    local conf=${RCLONE_CONF_OVERRIDE:-$(cfg_get rclone_config)} extra=()
    [ -n "$conf" ] && extra=(--config "$conf")
    if [ "$(id -u)" -eq 0 ] && [ -n "${SUDO_USER:-}" ] && [ "$SUDO_USER" != root ]; then
        sudo -u "$SUDO_USER" -H rclone ${extra[@]+"${extra[@]}"} "$@"
    else
        rclone ${extra[@]+"${extra[@]}"} "$@"
    fi
}

# On Unraid, the rclone config file the sync should use, if rclone's own
# default would be erased at reboot (Unraid 7.2+'s built-in rclone keeps it in
# /root). Prints nothing when rclone's default location is fine.
unraid_rclone_conf() {
    is_unraid || return 0
    local conf active
    conf=${RCLONE_CONF_OVERRIDE:-$(cfg_get rclone_config)}
    if [ -n "$conf" ]; then echo "$conf"; return 0; fi
    command -v rclone >/dev/null 2>&1 || return 0
    active=$(rclone config file 2>/dev/null | tail -n1 || true)
    if [ -n "$active" ] && ! on_unraid_storage "$active"; then
        echo "$UNRAID_FLASH/config/rclone/rclone.conf"
    fi
}

# Names of configured Google Drive remotes, one per line (empty if none).
drive_remotes() {
    rclone_as_user listremotes --long 2>/dev/null | awk '$2 == "drive" {sub(/:$/, "", $1); print $1}'
}

print_rclone_guide() {
    detect_browser_mode
    local mode=$MODE conf rc=rclone
    local where="Run this as the user that will run the sync (not with sudo):"
    if [ -n "${MEDIA_BACKUP_RCLONE_CMD:-}" ]; then
        # Inside the Docker image: the command to type on the host, and the
        # config file lives in the container's /config folder.
        rc=$MEDIA_BACKUP_RCLONE_CMD conf=""
        where="Run this on the server's terminal (on Unraid: the >_ Terminal button):"
    else
        conf=$(unraid_rclone_conf)
        [ -n "$conf" ] && rc="rclone --config '$conf'"
    fi
    cat <<EOF

${B}Connecting rclone to Google Drive${N}
This machine: ${B}${mode}${N} ($DETECT_REASON).
EOF
    [ -n "${MEDIA_BACKUP_RCLONE_CMD:-}" ] \
        || echo "Wrong? Re-run with ./install.sh --rclone-guide --desktop (or --headless)."
    if [ -n "$conf" ]; then
        cat <<EOF
On Unraid, rclone's usual config file is erased at every reboot, so keep the
connection on the flash drive instead: $conf
(./install.sh --setup tells the sync to use that file.)
EOF
    fi
    cat <<EOF

$where

    $rc config

Answer its questions like this. The questions list many options; type the
answer shown, and press Enter alone where it says "(blank)".

  Question                                   Type
  -----------------------------------------  ------------------------------
  n/s/q>  (new remote, set password, quit)   n
  name>                                      gdrive
  Storage>  (long list of services)          drive
  client_id>                                 (blank)
  client_secret>                             (blank)
  scope>                                     1   full access: needed for
                                                 takeout_sync.py --delete-remote
                                             2   read-only: if you will never
                                                 use --delete-remote
                                             (not 3: it can't see Takeout's files)
  service_account_file>                      (blank)
  Edit advanced config?  y/n>                n
EOF
    if [ "$mode" = desktop ]; then
        cat <<'EOF'
  Use auto config?  y/n>                     y
    (newer rclone: "Use web browser to automatically authenticate
     rclone with remote?")
    A browser window opens: sign in to the Google account that receives
    your Takeout exports and click Allow. rclone continues by itself.
EOF
    else
        cat <<EOF
  Use auto config?  y/n>                     n
    (newer rclone: "Use web browser to automatically authenticate
     rclone with remote?")
    rclone then prints a command like:
        rclone authorize "drive" "eyJzY29wZSI6ImRyaXZlIn0"
    1. On a computer WITH a web browser (your laptop), install rclone
       (https://rclone.org/downloads/, ideally the same version as here:
       check with '$rc version'). No configuration is needed there.
    2. Run the exact command rclone printed, on that computer.
    3. Sign in to the Google account that receives your Takeout exports
       and click Allow.
    4. That computer prints a long token between "--->" and "<---End
       paste". Copy all of it, including the braces.
  config_token>                              (paste the token)
EOF
    fi
    cat <<EOF
  Configure this as a Shared Drive (Team Drive)?  y/n>   n
  Keep this "gdrive" remote?  y/e/d>         y
  e/n/d/r/c/s/q>  (back at the menu)         q

Check it works (an error about a missing directory just means Takeout has
not delivered anything to Drive yet):

    $rc lsf gdrive:Takeout

Then use --remote gdrive:Takeout with takeout_sync.py.
EOF
}

# Report the Drive connection and show the guide if there is none.
check_drive_connection() {
    [ "$WANT_RCLONE" = 1 ] && command -v rclone >/dev/null 2>&1 || return 0
    local remotes
    remotes=$(drive_remotes)
    if [ -n "$remotes" ]; then
        echo "$OK Google Drive connected in rclone as: $(echo "$remotes" | sed 's/$/:/' | paste -sd ' ' -)"
    else
        echo "$BAD rclone has no Google Drive connection yet"
        [ "$CHECK_ONLY" = 1 ] || print_rclone_guide
        return 1
    fi
}

# ---------------------------------------------------------------- Folder setup

# True when we may ask questions: not -y, input is a terminal, and the current
# question wasn't already answered with an option (PRESET=1).
interactive() { [ "$ASSUME_YES" != 1 ] && [ -t 0 ] && [ -z "${PRESET:-}" ]; }

# ask VAR "Question" "default": read an answer, or take the default.
ask() {
    local __var=$1 question=$2 default=$3 reply=""
    if interactive; then
        read -r -p "$question [$default]: " reply || reply=""
        printf -v "$__var" '%s' "${reply:-$default}"
    else
        printf -v "$__var" '%s' "$default"
        echo "$question: $default"
    fi
}

# ask_yn VAR "Question" yes|no: sets VAR to yes or no.
ask_yn() {
    local __var=$1 question=$2 default=$3 reply="" hint
    if [ "$default" = yes ]; then hint="Y/n"; else hint="y/N"; fi
    if interactive; then
        while true; do
            read -r -p "$question [$hint] " reply || reply=""
            case "${reply:-$default}" in
                [yY]*) printf -v "$__var" yes; return 0 ;;
                [nN]*) printf -v "$__var" no; return 0 ;;
            esac
        done
    else
        printf -v "$__var" '%s' "$default"
        echo "$question $default"
    fi
}

have_exiftool() {
    command -v exiftool >/dev/null 2>&1 && return 0
    local configured; configured=$(cfg_get exiftool)
    [ -n "$configured" ] && [ -x "$configured" ]
}

abspath() { python3 -c 'import os, sys; print(os.path.abspath(os.path.expanduser(sys.argv[1])))' "$1"; }
cfg_get() { python3 "$REPO_DIR/media_config.py" get "$1" 2>/dev/null || true; }
free_space() { df -Ph "$1" 2>/dev/null | awk 'NR==2 {print $4}'; }

# Warn when DIR is on a separately mounted or network drive.
warn_separate_drive() {
    local dir=$1 role=$2 mnt home_mnt fstype=""
    if is_unraid; then
        case "$dir" in
            /mnt/disks/*|/mnt/remotes/*|/mnt/addons/*)
                echo "  ! This is an Unassigned Devices or remote mount. If it isn't mounted when"
                echo "    the sync runs, the sync stops with an error." ;;
            *)
                echo "  On the Unraid array or a pool. If the array is stopped when the sync runs,"
                echo "  the sync stops with an error instead of writing into memory." ;;
        esac
        if [ "$role" = staging ]; then
            case "$dir" in /mnt/user/*|/mnt/disk[0-9]*)
                echo "  Tip: a share that uses a cache pool makes downloads and imports much"
                echo "  faster than writing straight to the parity array." ;;
            esac
        fi
        return 0
    fi
    mnt=$(df -P "$dir" 2>/dev/null | awk 'NR==2 {print $6}')
    home_mnt=$(df -P "$HOME" 2>/dev/null | awk 'NR==2 {print $6}')
    if [ "$(uname -s)" = Linux ]; then fstype=$(stat -f -c %T "$dir" 2>/dev/null || true); fi
    case "$fstype" in nfs*|cifs|smb*|fuse*|sshfs) ;; *) fstype="" ;; esac
    if [ -n "$fstype" ] || { [ -n "$mnt" ] && [ "$mnt" != / ] && [ "$mnt" != "$home_mnt" ]; }; then
        echo "  ! This is on a separate ${fstype:+network }drive, mounted at $mnt."
        if [ "$role" = library ]; then
            echo "    A marker file is put in the library. If the drive isn't mounted when the"
            echo "    sync runs, the sync stops with an error instead of filling your main disk."
        else
            echo "    If the drive isn't mounted when the sync runs, the sync stops with an error."
        fi
    fi
}

# setup_folder VAR "Label" default role [other-folder]: ask for a folder until
# it is usable. The library and download folders must not contain each other.
setup_folder() {
    local __var=$1 label=$2 default=$3 role=$4 other=${5:-} dir create tmp
    while true; do
        ask dir "$label" "$default"
        dir=$(abspath "$dir")
        if [ -n "$other" ]; then
            case "$dir/" in "$other/"*)
                echo "  $BAD this can't be the library folder or inside it."
                interactive || return 1; continue ;;
            esac
            case "$other/" in "$dir/"*)
                echo "  $BAD the library can't be inside this folder."
                interactive || return 1; continue ;;
            esac
        fi
        if is_unraid; then
            case "$dir" in
                /mnt/user|/mnt/user0|/mnt/disk[0-9]*|/mnt/cache|/mnt/disks|/mnt/remotes)
                    echo "  $BAD pick a folder inside a share, not $dir itself."
                    interactive || return 1; continue ;;
                /mnt/*) ;;
                *)
                    echo "  $BAD on Unraid only folders under /mnt (your shares, disks and pools)"
                    echo "    survive a reboot. $dir would be erased."
                    interactive || return 1; continue ;;
            esac
            case "$dir" in /mnt/user/*)
                local share=${dir#/mnt/user/}; share=${share%%/*}
                if [ ! -d "/mnt/user/$share" ]; then
                    echo "  ! There is no share called '$share' yet; this would create one with"
                    echo "    default settings. To choose its disks and cache, create it first in"
                    echo "    the web UI (Shares > Add Share), then run setup again."
                fi ;;
            esac
        fi
        if [ -e "$dir" ] && [ ! -d "$dir" ]; then
            echo "  $BAD $dir exists but is not a folder."
            interactive || return 1; continue
        fi
        if [ ! -d "$dir" ]; then
            ask_yn create "  $dir doesn't exist yet. Create it?" yes
            if [ "$create" != yes ]; then interactive || return 1; continue; fi
            if ! mkdir -p "$dir" 2>/dev/null; then
                echo "  $BAD couldn't create $dir (no permission?)."
                interactive || return 1; continue
            fi
        fi
        if ! tmp=$(mktemp "$dir/.write-test.XXXXXX" 2>/dev/null); then
            echo "  $BAD you can't write to $dir."
            interactive || return 1; continue
        fi
        rm -f "$tmp"
        echo "  $OK $dir ($(free_space "$dir") free)"
        warn_separate_drive "$dir" "$role"
        printf -v "$__var" '%s' "$dir"
        return 0
    done
}

# Can the library folder hold symbolic links (for Albums/)?
supports_symlinks() {
    local dir=$1 ok=1
    ln -s . "$dir/.symlink-test.$$" 2>/dev/null && ok=0
    rm -f "$dir/.symlink-test.$$"
    return $ok
}

remote_scope() {   # rclone scope of a remote such as gdrive:Takeout
    { rclone_as_user config show "${1%%:*}" 2>/dev/null || true; } \
        | awk -F' = ' '$1 == "scope" {print $2}'
}

run_setup() {
    if [ "$(id -u)" -eq 0 ] && [ -n "${SUDO_USER:-}" ] && [ "$SUDO_USER" != root ]; then
        echo "Folder setup saves settings for the user that runs the sync, so run it"
        echo "without sudo:  ./install.sh --setup"
        return 1
    fi
    local dest staging remote delete="no" plex="no" write_exif="no" live="keep"
    local albums="none" answer schedule default first scope

    local def_dest="$HOME/GooglePhotosBackup" def_staging="$HOME/takeout-staging" go

    echo
    echo "${B}Folder setup${N}"
    if is_unraid; then
        echo "Unraid detected: settings and the schedule are kept on the flash drive."
        def_dest=/mnt/user/photos/GooglePhotos
        def_staging=/mnt/user/appdata/media_backup/staging
        if ! on_unraid_storage "$REPO_DIR"; then
            echo "  ! This copy of media_backup is in $REPO_DIR, which is in memory and"
            echo "    disappears at the next reboot, and the scheduled sync with it. Put it on a"
            echo "    share first, for example:"
            echo "      git clone -b init https://github.com/williamajones4/media_backup.git \\"
            echo "          /mnt/user/appdata/media_backup"
            ask_yn go "  Continue with this copy anyway?" no
            [ "$go" = yes ] || return 1
        fi
    fi
    echo "Settings are saved to $(python3 "$REPO_DIR/media_config.py" path)."
    echo "Both scripts use them, so you won't need --dest or --staging."

    echo
    echo "1. The photo library: where your photos end up, sorted into year/month"
    echo "   folders. Point Plex at this folder. It needs room for your whole library."
    default=${OPT_DEST:-$(cfg_get dest)}
    PRESET=${OPT_DEST:+1} setup_folder dest "Photo library folder" \
        "${default:-$def_dest}" library || return 1

    echo
    echo "2. The download folder: Takeout archives wait here while they're imported,"
    echo "   then get deleted. It needs room for one full export (often 10-100+ GB)."
    default=${OPT_STAGING:-$(cfg_get staging)}
    PRESET=${OPT_STAGING:+1} setup_folder staging "Download folder" \
        "${default:-$def_staging}" staging "$dest" || return 1

    echo
    echo "3. The Google Drive folder Takeout delivers to (rclone name:folder)."
    local rconf active
    rconf=$(unraid_rclone_conf)
    if [ -n "$rconf" ] && [ -z "$(cfg_get rclone_config)" ]; then
        active=$(rclone config file 2>/dev/null | tail -n1 || true)
        echo "  ! rclone keeps its Google Drive connection in $active,"
        echo "    which Unraid erases at every reboot. The sync will use a copy on the flash"
        echo "    drive instead: $rconf"
        if [ -s "$active" ] && [ ! -e "$rconf" ]; then
            mkdir -p "$(dirname "$rconf")" && cp "$active" "$rconf"
            echo "    Copied your current rclone connections there."
        fi
    fi
    RCLONE_CONF_OVERRIDE=$rconf
    first=$(drive_remotes | head -n1)
    default=${OPT_REMOTE:-$(cfg_get remote)}
    PRESET=${OPT_REMOTE:+1} ask remote "Drive folder" "${default:-${first:-gdrive}:Takeout}"
    if [ "$WANT_RCLONE" = 1 ] && command -v rclone >/dev/null 2>&1 \
            && ! drive_remotes | grep -qx "${remote%%:*}"; then
        echo "  ! rclone has no Google Drive connection called '${remote%%:*}' yet."
        echo "    Create it with that name (./install.sh --rclone-guide shows how)."
    fi

    echo
    echo "4. Options"
    scope=$(remote_scope "$remote")
    default=yes
    if [ "$scope" = drive.readonly ]; then
        echo "  ! '${remote%%:*}' has read-only access, so it can't delete from Drive."
        default=no
    elif [ "$(cfg_get delete_remote)" = false ]; then
        default=no
    fi
    ask_yn delete "Delete archives from Google Drive once they're imported (frees Drive space)?" "$default"

    if [ -n "$OPT_PLEX" ]; then
        plex=$OPT_PLEX
    else
        default=no; [ "$(cfg_get live_videos)" = separate ] && default=yes
        ask_yn plex "Will Plex show this library?" "$default"
    fi
    if [ "$plex" = yes ]; then
        live=separate
        if have_exiftool; then
            write_exif=yes
        else
            echo "  ! exiftool isn't installed, so photos without a built-in date may show on"
            echo "    the wrong day in Plex. Install it (./install.sh) and run setup again."
        fi
        echo "  Live Photo clips go to LivePhotos/, which Plex skips."
    elif have_exiftool; then
        default=no; [ "$(cfg_get write_exif)" = true ] && default=yes
        ask_yn write_exif "Write the date and location into files that don't have them?" "$default"
    fi

    if supports_symlinks "$dest"; then
        default=yes; [ "$(cfg_get album_links)" = none ] && default=no
        ask_yn answer "Recreate your Google albums as folders of links under Albums/?" "$default"
        [ "$answer" = yes ] && albums=symlink
    else
        echo "  ! The library's drive can't hold links, so albums won't be recreated as folders"
        echo "    (they are still recorded in the library's database)."
    fi

    python3 "$REPO_DIR/media_config.py" set "dest=$dest" "staging=$staging" "remote=$remote" \
        "delete_remote=$delete" "write_exif=$write_exif" "live_videos=$live" \
        "album_links=$albums" ${rconf:+"rclone_config=$rconf"} >/dev/null
    python3 "$REPO_DIR/media_config.py" mark-library "$dest"
    echo
    echo "$OK Settings saved:"
    python3 "$REPO_DIR/media_config.py" show | sed 's/^/    /'

    echo
    echo "5. Automatic sync"
    if [ -n "$OPT_SCHEDULE" ]; then schedule=$OPT_SCHEDULE; else
        ask_yn schedule "Check Google Drive for new exports every hour?" yes
    fi
    [ "$schedule" = yes ] && install_schedule

    echo
    echo "Done. Useful commands:"
    echo "  python3 $REPO_DIR/takeout_sync.py sync --dry-run   see what the next sync would do"
    echo "  python3 $REPO_DIR/takeout_sync.py status           your Takeout schedule"
    local example_dl="$HOME/Downloads"
    is_unraid && example_dl=/mnt/user/downloads
    echo "  python3 $REPO_DIR/gphotos_backup.py import $example_dl/takeout-*.zip"
    echo "                                                     import archives you downloaded"
    echo "  python3 $REPO_DIR/gphotos_backup.py report --verify   what's safe to delete from Google"
}

install_schedule() {
    local py rclone_dir unit_dir path_env linger
    py=$(command -v python3)
    rclone_dir=$(dirname "$(command -v rclone 2>/dev/null || echo /usr/bin/rclone)")
    path_env="$rclone_dir:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"

    if is_unraid; then
        # Unraid rebuilds its crontab at boot from *.cron files in plugin folders on
        # the flash drive; dynamix (the web UI) is always installed.
        local cron_dir="$UNRAID_FLASH/config/plugins/dynamix" cron_file log line
        cron_file="$cron_dir/media_backup-takeout-sync.cron"
        log="$(cfg_get staging)/takeout-sync.log"
        line="17 * * * * PATH='$path_env' python3 '$REPO_DIR/takeout_sync.py' sync >> '$log' 2>&1"
        mkdir -p "$cron_dir"
        {
            echo "# media_backup: check Google Drive for new Takeout exports every hour."
            echo "# Created by $REPO_DIR/install.sh --setup."
            echo "# To stop it: delete this file, then run update_cron."
            echo "${line//%/\\%}"
        } > "$cron_file"
        command -v update_cron >/dev/null 2>&1 && update_cron || true
        if grep -qF "$REPO_DIR/takeout_sync.py" "$UNRAID_CRON_TABLE" 2>/dev/null; then
            echo "  $OK Hourly sync scheduled (17 minutes past each hour); it survives reboots."
        else
            echo "  ! Saved the schedule to $cron_file, but it isn't active yet."
            echo "    Run update_cron, or reboot. If it still isn't listed in $UNRAID_CRON_TABLE,"
            echo "    use the User Scripts plugin instead (see README, Unraid section)."
        fi
        echo "    Log: $log"
        return 0
    fi

    if command -v systemctl >/dev/null 2>&1 && systemctl --user show-environment >/dev/null 2>&1; then
        unit_dir=${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user
        mkdir -p "$unit_dir"
        [ -e "$unit_dir/takeout-sync.service" ] && echo "  Replacing your existing takeout-sync.service."
        cat > "$unit_dir/takeout-sync.service" <<EOF
# Created by $REPO_DIR/install.sh --setup.
# Settings live in $(python3 "$REPO_DIR/media_config.py" path); run --setup again to change them.
[Unit]
Description=Pull Google Takeout exports from Drive into the local photo backup
Wants=network-online.target
After=network-online.target

[Service]
Type=oneshot
Environment=PATH=$path_env
ExecStart="$py" "$REPO_DIR/takeout_sync.py" sync
Nice=10
IOSchedulingClass=idle
EOF
        cp "$REPO_DIR/contrib/takeout-sync.timer" "$unit_dir/takeout-sync.timer"
        systemctl --user daemon-reload
        systemctl --user enable --now takeout-sync.timer
        echo "  $OK Hourly sync installed as a systemd timer."
        echo "    Logs: journalctl --user -u takeout-sync    Stop: systemctl --user disable --now takeout-sync.timer"
        if [ "$(loginctl show-user "$USER" -p Linger --value 2>/dev/null)" != yes ]; then
            ask_yn linger "  Keep syncing while you're logged out?" yes
            if [ "$linger" = yes ]; then
                if loginctl enable-linger "$USER" 2>/dev/null \
                        || { interactive && sudo loginctl enable-linger "$USER"; }; then
                    echo "  $OK It will keep running after you log out."
                else
                    echo "  ! Couldn't turn that on. Run: sudo loginctl enable-linger $USER"
                fi
            fi
        fi
    elif command -v crontab >/dev/null 2>&1; then
        local tag="# media_backup takeout-sync" line
        line="17 * * * * PATH='$path_env' '$py' '$REPO_DIR/takeout_sync.py' sync >> '$HOME/takeout-sync.log' 2>&1 $tag"
        line=${line//%/\\%}   # cron treats % specially
        { crontab -l 2>/dev/null | grep -vF "$tag" || true; echo "$line"; } | crontab -
        echo "  $OK Hourly sync added to your crontab (17 minutes past each hour)."
        echo "    Log: ~/takeout-sync.log    Remove it with: crontab -e"
        if [ "$(uname -s)" = Darwin ]; then
            echo "  ! On macOS, cron may need Full Disk Access to reach external drives:"
            echo "    System Settings > Privacy & Security > Full Disk Access > add /usr/sbin/cron"
        fi
    else
        echo "  ! No systemd user session or cron found here. Run this every hour with your"
        echo "    system's scheduler (on a NAS, usually its Task Scheduler page):"
        echo "      \"$py\" \"$REPO_DIR/takeout_sync.py\" sync"
    fi
}

# After installing: run setup if no folders are saved yet.
offer_setup() {
    if [ -n "$OPT_DEST$OPT_STAGING$OPT_REMOTE$OPT_PLEX$OPT_SCHEDULE" ]; then
        run_setup; return
    fi
    if [ -n "$(cfg_get dest)" ]; then
        echo "$OK Photo library: $(cfg_get dest)  (change with ./install.sh --setup)"
        return 0
    fi
    if interactive; then
        local go
        echo
        ask_yn go "Choose your photo library folder and set up the hourly sync now?" yes
        if [ "$go" = yes ]; then run_setup; return; fi
    fi
    echo "Next: choose your folders with ./install.sh --setup"
}

if [ "$GUIDE_ONLY" = 1 ]; then
    print_rclone_guide
    exit 0
fi

# ---------------------------------------------------------------- Python
python_ok=0
if command -v python3 >/dev/null 2>&1; then
    py_version=$(python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])')
    if python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)'; then
        python_ok=1
        echo "$OK python3 $py_version"
    else
        echo "$BAD python3 $py_version is too old; Python 3.9 or newer is needed"
    fi
else
    echo "$BAD python3 not found; install Python 3.9 or newer"
fi

if [ "$SETUP_ONLY" = 1 ]; then
    [ "$python_ok" = 1 ] || exit 1
    run_setup
    exit $?
fi

# ---------------------------------------------------------------- Tools
missing=()   # generic names: rclone, exiftool

report_tool() {   # name, wanted?, version command...
    local name=$1 wanted=$2; shift 2
    if [ "$wanted" = 0 ]; then
        echo "$SKIP $name (skipped)"
    elif command -v "$name" >/dev/null 2>&1; then
        echo "$OK $name $("$@" 2>/dev/null | head -n1)"
    else
        echo "$BAD $name not installed"
        missing+=("$name")
    fi
}
report_tool rclone "$WANT_RCLONE" rclone version
if [ "$WANT_EXIFTOOL" = 1 ] && ! command -v exiftool >/dev/null 2>&1 \
        && [ "$python_ok" = 1 ] && have_exiftool; then
    echo "$OK exiftool $("$(cfg_get exiftool)" -ver 2>/dev/null | head -n1) ($(cfg_get exiftool))"
else
    report_tool exiftool "$WANT_EXIFTOOL" exiftool -ver
fi

if [ "$CHECK_ONLY" = 1 ]; then
    drive_ok=0
    check_drive_connection && drive_ok=1
    folders_ok=0
    if [ "$python_ok" = 1 ] && [ -n "$(cfg_get dest)" ]; then
        echo "$OK Photo library: $(cfg_get dest)"
        folders_ok=1
    else
        echo "$BAD No photo library folder chosen yet (./install.sh --setup)"
    fi
    [ "$python_ok" = 1 ] && [ ${#missing[@]} -eq 0 ] && [ "$drive_ok" = 1 ] \
        && [ "$folders_ok" = 1 ] && exit 0 || exit 1
fi

if is_unraid && { [ ${#missing[@]} -gt 0 ] || [ "$python_ok" != 1 ]; }; then
    echo
    echo "This is Unraid. It has no package manager this script can use, and anything"
    echo "installed outside a plugin is gone after a reboot."
    echo "Easiest: skip all of this and run it in Docker, which includes everything:"
    echo "    bash $REPO_DIR/docker/setup-container.sh"
    echo "Or, to run it directly on Unraid:"
    if [ "$python_ok" != 1 ]; then
        echo "  python3   Apps tab (Community Applications): search \"python\" and install a"
        echo "            plugin that provides Python 3.9 or newer. (The long-standing \"Python 3"
        echo "            for UNRAID\" plugin's support ended in November 2026.)"
    fi
    for tool in ${missing[@]+"${missing[@]}"}; do
        case "$tool" in
            rclone)
                echo "  rclone    Included with Unraid 7.2 and later. On older versions, install the"
                echo "            \"rclone\" plugin from the Apps tab." ;;
            exiftool)
                echo "  exiftool  Optional (dates for Plex). If 'perl -v' works, download"
                echo "            Image-ExifTool from https://exiftool.org, unpack it into a share,"
                echo "            e.g. /mnt/user/appdata/exiftool, then run:"
                echo "              python3 media_config.py set exiftool=/mnt/user/appdata/exiftool/exiftool"
                echo "            Or skip it with --no-exiftool." ;;
        esac
    done
    [ "$python_ok" = 1 ] || exit 1
    check_drive_connection || true
    offer_setup || true
    exit 1
fi

if [ ${#missing[@]} -eq 0 ]; then
    echo "Everything needed is installed."
    check_drive_connection || true
    [ "$python_ok" = 1 ] || exit 1
    offer_setup
    exit $?
fi

# ---------------------------------------------------------------- Package manager
os=$(uname -s)
pm=""
if [ "$os" = Darwin ]; then
    if command -v brew >/dev/null 2>&1; then
        pm=brew
    else
        echo "Homebrew is needed to install these on macOS: see https://brew.sh" >&2
        exit 1
    fi
else
    for candidate in apt-get dnf pacman zypper; do
        if command -v "$candidate" >/dev/null 2>&1; then pm=$candidate; break; fi
    done
fi
if [ -z "$pm" ]; then
    echo "No supported package manager found. Install manually:" >&2
    echo "  rclone:   https://rclone.org/install/" >&2
    echo "  exiftool: https://exiftool.org/install.html" >&2
    exit 1
fi

package_name() {   # package manager, tool
    case "$1:$2" in
        *:rclone)            echo rclone ;;
        apt-get:exiftool)    echo libimage-exiftool-perl ;;
        dnf:exiftool)        echo perl-Image-ExifTool ;;
        pacman:exiftool)     echo perl-image-exiftool ;;
        zypper:exiftool)     echo exiftool ;;
        brew:exiftool)       echo exiftool ;;
    esac
}

packages=()
for tool in "${missing[@]}"; do packages+=("$(package_name "$pm" "$tool")"); done

# Homebrew must not run as root; the Linux package managers need root.
sudo_cmd=()
if [ "$pm" != brew ] && [ "$(id -u)" -ne 0 ]; then
    if command -v sudo >/dev/null 2>&1; then
        sudo_cmd=(sudo)
    else
        echo "Installing needs root: re-run as root or install sudo." >&2
        exit 1
    fi
fi

case "$pm" in
    apt-get) install_cmd=(apt-get install -y "${packages[@]}") ;;
    dnf)     install_cmd=(dnf install -y "${packages[@]}") ;;
    pacman)  install_cmd=(pacman -S --needed --noconfirm "${packages[@]}") ;;
    zypper)  install_cmd=(zypper --non-interactive install "${packages[@]}") ;;
    brew)    install_cmd=(brew install "${packages[@]}") ;;
esac

echo
echo "Will run: ${sudo_cmd[*]:+${sudo_cmd[*]} }${install_cmd[*]}"
if [ "$ASSUME_YES" != 1 ]; then
    if [ ! -t 0 ]; then
        echo "Not running interactively; re-run with -y to install." >&2
        exit 1
    fi
    read -r -p "Continue? [Y/n] " answer
    case "$answer" in [nN]*) echo "Nothing installed."; exit 1 ;; esac
fi

if [ "$pm" = apt-get ]; then
    ${sudo_cmd[@]+"${sudo_cmd[@]}"} env DEBIAN_FRONTEND=noninteractive apt-get update -qq
    ${sudo_cmd[@]+"${sudo_cmd[@]}"} env DEBIAN_FRONTEND=noninteractive "${install_cmd[@]}"
else
    ${sudo_cmd[@]+"${sudo_cmd[@]}"} "${install_cmd[@]}"
fi

# ---------------------------------------------------------------- Result
echo
failed=0
for tool in "${missing[@]}"; do
    if command -v "$tool" >/dev/null 2>&1; then
        echo "$OK $tool installed"
    else
        echo "$BAD $tool still not found"
        failed=1
    fi
done
check_drive_connection || true
[ "$failed" = 0 ] && [ "$python_ok" = 1 ] || exit 1
offer_setup
