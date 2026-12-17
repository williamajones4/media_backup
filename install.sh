#!/usr/bin/env bash
# Install the programs media_backup needs: rclone and exiftool.
# The Python scripts need no pip packages, only Python 3.9+.
#
#   ./install.sh               install whatever is missing (asks first)
#   ./install.sh --check       only report what is installed
#   ./install.sh -y            don't ask for confirmation
#   ./install.sh --no-exiftool skip exiftool (only needed for --write-exif)
#   ./install.sh --no-rclone   skip rclone (only needed for takeout_sync.py)
#
# Supports apt (Debian/Ubuntu), dnf (Fedora/RHEL), pacman (Arch),
# zypper (openSUSE) and Homebrew (macOS).

set -euo pipefail

CHECK_ONLY=0
ASSUME_YES=0
WANT_RCLONE=1
WANT_EXIFTOOL=1

usage() { sed -n '2,13s/^# \{0,1\}//p' "$0"; }

for arg in "$@"; do
    case "$arg" in
        --check) CHECK_ONLY=1 ;;
        -y|--yes) ASSUME_YES=1 ;;
        --no-rclone) WANT_RCLONE=0 ;;
        --no-exiftool) WANT_EXIFTOOL=0 ;;
        -h|--help) usage; exit 0 ;;
        *) echo "Unknown option: $arg" >&2; usage >&2; exit 2 ;;
    esac
done

if [ -t 1 ]; then
    OK=$'\e[32m✓\e[0m'; BAD=$'\e[31m✗\e[0m'; SKIP=$'\e[90m-\e[0m'
else
    OK="OK"; BAD="MISSING"; SKIP="-"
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
    [ "$python_ok" = 1 ] && [ ${#missing[@]} -eq 0 ] && exit 0 || exit 1
fi

if [ ${#missing[@]} -eq 0 ]; then
    echo "Everything needed is installed."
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

if [ "$WANT_RCLONE" = 1 ] && command -v rclone >/dev/null 2>&1; then
    if ! rclone listremotes 2>/dev/null | grep -q .; then
        echo
        echo "Next: connect rclone to Google Drive with 'rclone config'"
        echo "(see 'Connect rclone to Google Drive' in README.md)."
    fi
fi

[ "$failed" = 0 ] && [ "$python_ok" = 1 ]
