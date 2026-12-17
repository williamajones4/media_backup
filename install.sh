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
#
# Supports apt (Debian/Ubuntu), dnf (Fedora/RHEL), pacman (Arch),
# zypper (openSUSE) and Homebrew (macOS).

set -euo pipefail

CHECK_ONLY=0
ASSUME_YES=0
WANT_RCLONE=1
WANT_EXIFTOOL=1
GUIDE_ONLY=0
FORCE_MODE=""

usage() { sed -n '2,15s/^# \{0,1\}//p' "$0"; }

for arg in "$@"; do
    case "$arg" in
        --check) CHECK_ONLY=1 ;;
        -y|--yes) ASSUME_YES=1 ;;
        --no-rclone) WANT_RCLONE=0 ;;
        --no-exiftool) WANT_EXIFTOOL=0 ;;
        --rclone-guide) GUIDE_ONLY=1 ;;
        --headless) FORCE_MODE=headless ;;
        --desktop) FORCE_MODE=desktop ;;
        -h|--help) usage; exit 0 ;;
        *) echo "Unknown option: $arg" >&2; usage >&2; exit 2 ;;
    esac
done

if [ -t 1 ]; then
    OK=$'\e[32m✓\e[0m'; BAD=$'\e[31m✗\e[0m'; SKIP=$'\e[90m-\e[0m'; B=$'\e[1m'; N=$'\e[0m'
else
    OK="OK"; BAD="MISSING"; SKIP="-"; B=""; N=""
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
    if [ "$(id -u)" -eq 0 ] && [ -n "${SUDO_USER:-}" ] && [ "$SUDO_USER" != root ]; then
        sudo -u "$SUDO_USER" -H rclone "$@"
    else
        rclone "$@"
    fi
}

# Names of configured Google Drive remotes, one per line (empty if none).
drive_remotes() {
    rclone_as_user listremotes --long 2>/dev/null | awk '$2 == "drive" {sub(/:$/, "", $1); print $1}'
}

print_rclone_guide() {
    detect_browser_mode
    local mode=$MODE
    cat <<EOF

${B}Connecting rclone to Google Drive${N}
This machine: ${B}${mode}${N} ($DETECT_REASON).
Wrong? Re-run with ./install.sh --rclone-guide --desktop (or --headless).

Run this as the user that will run the sync (not with sudo):

    rclone config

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
        cat <<'EOF'
  Use auto config?  y/n>                     n
    (newer rclone: "Use web browser to automatically authenticate
     rclone with remote?")
    rclone then prints a command like:
        rclone authorize "drive" "eyJzY29wZSI6ImRyaXZlIn0"
    1. On a computer WITH a web browser (your laptop), install rclone
       (https://rclone.org/downloads/, ideally the same version as here:
       run 'rclone version'). No configuration is needed there.
    2. Run the exact command rclone printed, on that computer.
    3. Sign in to the Google account that receives your Takeout exports
       and click Allow.
    4. That computer prints a long token between "--->" and "<---End
       paste". Copy all of it, including the braces.
  config_token>                              (paste the token)
EOF
    fi
    cat <<'EOF'
  Configure this as a Shared Drive (Team Drive)?  y/n>   n
  Keep this "gdrive" remote?  y/e/d>         y
  e/n/d/r/c/s/q>  (back at the menu)         q

Check it works (an error about a missing directory just means Takeout has
not delivered anything to Drive yet):

    rclone lsf gdrive:Takeout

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
report_tool exiftool "$WANT_EXIFTOOL" exiftool -ver

if [ "$CHECK_ONLY" = 1 ]; then
    drive_ok=0
    check_drive_connection && drive_ok=1
    [ "$python_ok" = 1 ] && [ ${#missing[@]} -eq 0 ] && [ "$drive_ok" = 1 ] && exit 0 || exit 1
fi

if [ ${#missing[@]} -eq 0 ]; then
    echo "Everything needed is installed."
    check_drive_connection || true
    [ "$python_ok" = 1 ] && exit 0 || exit 1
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
    "${sudo_cmd[@]}" env DEBIAN_FRONTEND=noninteractive apt-get update -qq
    "${sudo_cmd[@]}" env DEBIAN_FRONTEND=noninteractive "${install_cmd[@]}"
else
    "${sudo_cmd[@]}" "${install_cmd[@]}"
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

[ "$failed" = 0 ] && [ "$python_ok" = 1 ]
