#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# Events are optional so older extracted installers retain their CLI path.
setup_event() { :; }
[ ! -r "$SCRIPT_DIR/setup_events.sh" ] || source "$SCRIPT_DIR/setup_events.sh"
SETUP_CLI=0
for argument in "$@"; do
    [ "$argument" != --cli ] || SETUP_CLI=1
done
maybe_setup_window() {
    [ "${SETUP_CLI:-0}" = 0 ] || return 0
    [ "${ROGCONTROL_SETUP_CHILD:-0}" != 1 ] || return 0
    [ "${PENDING_REBOOT:-0}" = 0 ] || return 0
    [ -n "${WAYLAND_DISPLAY:-}${DISPLAY:-}" ] || return 0
    [ -f "$SCRIPT_DIR/setup_window.py" ] || return 0
    check_qt_runtime >/dev/null 2>&1 || return 0
    if python3 "$SCRIPT_DIR/setup_window.py" "$SCRIPT_DIR/install.sh" --detach --terminal-shell-pid "$PPID"; then
        exit 0
    fi
    # Startup failed before installation; retain the working terminal path.
}
OK="✓"; WARN="⚠"; ERR="✗"
say()  { printf '%s %s\n' "$OK" "$*"; }
warn() { setup_event item installer "Installer" warning "$*"; printf '%s %s\n' "$WARN" "$*"; }
die()  { setup_event item installer "Installer" failed "$*"; printf '%s %s\n' "$ERR" "$*" >&2; exit 1; }
step() { setup_event phase "$*"; printf '\n\033[1m== %s ==\033[0m\n' "$*"; }

# The one place the version lives is rogcontrol/__init__.py -- read it back
# out rather than keeping a second copy here that a release could forget to
# bump alongside it.
VERSION="$(sed -n 's/^APP_VERSION = "\(.*\)"/\1/p' "$SCRIPT_DIR/__init__.py")"
[ -n "$VERSION" ] || die "Could not read APP_VERSION from $SCRIPT_DIR/__init__.py"
STATE_DIR="$HOME/.local/share/rogcontrol"
STATE_FILE="$STATE_DIR/install-state"
APP_CONFIG="$HOME/.config/rogcontrol.json"
BACKEND_FILE="$HOME/.config/rogcontrol-graphics-backend"

# Reads one key back out of the state file written by a previous install.
prev_get() {
    [ -f "$STATE_FILE" ] || return 0
    grep -E "^$1=" "$STATE_FILE" 2>/dev/null | tail -1 | cut -d= -f2- || true
}

# The window may be hidden in the tray while its Python process keeps the old
# modules in memory. Quit the existing GUI before replacing its library.
APP_WAS_RUNNING=0
stop_running_app() {
    local pid attempt alive
    local -a app_pids=()
    mapfile -t app_pids < <(pgrep -u "$(id -u)" -f \
        '^([^ ]*/)?python(3(\.[0-9]+)?)? -m rogcontrol( (--qt|--show|--hide|--toggle|--minimized))*$' || true)
    [ "${#app_pids[@]}" -gt 0 ] || return 0
    [ -n "${WAYLAND_DISPLAY:-}${DISPLAY:-}" ] || die "ROG Control is running; quit it from its graphical session before installing."
    [ -x "$HOME/.local/bin/rogcontrol" ] || die "ROG Control is running but its launcher is unavailable; quit it before installing."
    python3 "$SCRIPT_DIR/qt/ipc.py" --quit || die "Could not ask ROG Control to quit."
    for ((attempt=0; attempt<100; attempt++)); do
        alive=0
        for pid in "${app_pids[@]}"; do
            if kill -0 "$pid" 2>/dev/null; then alive=1; fi
        done
        if [ "$alive" = 0 ]; then
            APP_WAS_RUNNING=1
            say "Closed the running ROG Control app"
            return 0
        fi
        sleep 0.1
    done
    die "ROG Control did not quit; installation stopped before replacing its files."
}

restart_running_app() {
    # The independent update window reopens the app after the complete install.
    [ "${ROGCONTROL_SETUP_UPDATE:-0}" != 1 ] || return 0
    [ "$APP_WAS_RUNNING" = 1 ] || return 0
    if [ "$PENDING_REBOOT" = 1 ]; then
        warn "ROG Control will be ready to reopen after the required reboot."
        return 0
    fi
    local -a session_env=()
    [ -z "${DISPLAY:-}" ] || session_env+=("--setenv=DISPLAY=$DISPLAY")
    [ -z "${WAYLAND_DISPLAY:-}" ] || session_env+=("--setenv=WAYLAND_DISPLAY=$WAYLAND_DISPLAY")
    if command -v systemd-run >/dev/null 2>&1 && \
       systemd-run --user --collect --unit="rogcontrol-reopen-$$" "${session_env[@]}" \
           "$HOME/.local/bin/rogcontrol" --show >/dev/null 2>&1; then
        say "Restarted ROG Control with the updated files"
    else
        nohup "$HOME/.local/bin/rogcontrol" --show </dev/null >/dev/null 2>&1 &
        say "Starting ROG Control with the updated files"
    fi
}

echo "== ROG Control installer =="
echo "For ASUS ROG laptops on Linux. Installs dependencies, the app, the"
echo "privileged helper, and the background services."
echo

[ "$(id -u)" -ne 0 ] || die "Do NOT run this as root. It uses sudo only where needed."

# Refuse legacy tray-owned update terminals before changing the system.
# Older updaters leave the terminal inside this service's cgroup. Stopping
# the tray later would kill the installer itself. New updaters isolate it.
if [ -r /proc/self/cgroup ] && grep -qE '(^|/)rogcontrol-tray\.service$' /proc/self/cgroup; then
    die "Install this update manually from a terminal opened from your desktop (not from ROG Control). Extract the ZIP, enter its rogcontrol folder, and run: bash install.sh"
fi

# ---------------------------------------------------------------- system ----
# Detected once, here, and before anything else consults it, because three
# separate decisions further down turn on the answer: which package manager
# to install with, whether /usr can be written to at all, and whether the
# tray needs a desktop extension on top of the library.
#
# os-release is read in a subshell on purpose. It defines VERSION, and this
# script has its own VERSION (the install version, set above) that every
# fresh/update decision depends on -- sourcing it in place would silently
# overwrite that with the distro's version string.
OS_ID=""; OS_LIKE=""; OS_NAME=""
if [ -r /etc/os-release ]; then
    OS_ID="$(   . /etc/os-release 2>/dev/null; printf '%s' "${ID:-}" )"
    OS_LIKE="$( . /etc/os-release 2>/dev/null; printf '%s' "${ID_LIKE:-}" )"
    OS_NAME="$( . /etc/os-release 2>/dev/null; printf '%s' "${PRETTY_NAME:-${ID:-}}" )"
fi

# An atomic (rpm-ostree/bootc) system has a read-only /usr that only
# rpm-ostree may change. ostree writes /run/ostree-booted at boot, so this is
# true on Bazzite, Silverblue, Kinoite and any bootc image, and absent on
# every traditional distro including plain Fedora.
if [ -f /run/ostree-booted ]; then ATOMIC=1; else ATOMIC=0; fi

# ID_LIKE rather than ID, because the derivatives are the whole point:
# CachyOS reports ID=cachyos ID_LIKE=arch and Bazzite reports ID=bazzite
# ID_LIKE=fedora, so matching the family handles both -- and every other
# derivative -- without this script having to know their names.
case " $OS_ID $OS_LIKE " in
    *" arch "*)                PM=pacman ;;
    *" fedora "*|*" rhel "*)   PM=dnf ;;
    *" debian "*|*" ubuntu "*) PM=apt ;;
    *)  # No os-release, or a family not named above: fall back to whatever
        # is actually installed, which is how this script always worked.
        if   command -v pacman  >/dev/null 2>&1; then PM=pacman
        elif command -v dnf     >/dev/null 2>&1; then PM=dnf
        elif command -v apt-get >/dev/null 2>&1; then PM=apt
        else PM=unknown; fi ;;
esac
# An atomic host is in the fedora family but has no dnf to run: its packages
# come from rpm-ostree or from a container. Recorded separately from PM so
# the DEPS table below still knows which column of package names to read.
# The presence of a dnf binary is not evidence that the host is mutable:
# Bazzite may expose dnf for containers while the booted host still requires
# rpm-ostree.  The ostree marker is authoritative.
PM_HOST="$PM"
if [ "$ATOMIC" = 1 ]; then PM_HOST=none; fi

# The tray is a StatusNotifierItem. Plasma implements that in the panel
# itself; GNOME Shell does not, and needs an extension on top of the
# library -- which is a desktop question, not a distro one, so it is asked
# the same way on Bazzite and on CachyOS.
DESKTOP=other
case "$(printf '%s' "${XDG_CURRENT_DESKTOP:-${XDG_SESSION_DESKTOP:-}}" \
        | tr '[:upper:]' '[:lower:]')" in
    *gnome*)        DESKTOP=gnome ;;
    *kde*|*plasma*) DESKTOP=kde ;;
esac

# --- hard requirement: PySide6 and Qt Quick ---------------------------------
step "Checking PySide6 and Qt Quick"
setup_event item qt "PySide6 and Qt Quick" checking ""
PENDING_REBOOT=0
# Package names are distribution-specific. PyGObject remains for Gio/GLib
# desktop integrations; neither the window nor the tray imports GTK.
case "$PM" in
    pacman) QT_PACKAGES=(pyside6 qt6-declarative qt6-svg qt6-wayland python-gobject) ;;
    dnf) QT_PACKAGES=(python3-pyside6 qt6-qtdeclarative qt6-qtsvg qt6-qtwayland python3-gobject) ;;
    apt) QT_PACKAGES=(python3-pyside6.qtquick python3-pyside6.qtquickcontrols2
        python3-pyside6.qtwidgets python3-pyside6.qtnetwork python3-pyside6.qtqml
        qml6-module-qtquick qml6-module-qtquick-controls qml6-module-qtquick-layouts
        qml6-module-qtquick-window qml6-module-qtquick-templates qml6-module-qtquick-shapes
        qml6-module-qtqml-models qml6-module-qtqml-workerscript
        libqt6svg6 qt6-wayland python3-gi) ;;
    *) QT_PACKAGES=() ;;
esac
GUI_PKGS="${QT_PACKAGES[*]}"
check_qt_runtime() {
    python3 "$SCRIPT_DIR/qt/runtime.py"
}
QT_OK=0
check_qt_runtime >/dev/null 2>&1 && QT_OK=1
if [ "$QT_OK" = 1 ]; then
    setup_event item qt "PySide6 and Qt Quick" present "Runtime verified"
    say "PySide6 and required Qt Quick modules present"
else
    setup_event item qt "PySide6 and Qt Quick" queued "Runtime unavailable"
    warn "PySide6/Qt Quick is not usable from this system's python"
    if [ "$ATOMIC" = 1 ]; then
        warn "This is an atomic system - package layering follows the hardware check"
    else
        warn "Required Qt packages will be installed after the hardware check"
    fi
fi

maybe_setup_window

# --- the atomic remedy, deferred until the machine has been vetted ----------
atomic_gui_setup() {
    # An atomic system. /usr is read-only and there is no dnf, so the missing
    # packages cannot simply be installed the way they are everywhere else.
    # rpm-ostree layers them onto the system as real packages; that needs a
    # REBOOT before the app can run, and layered packages make future OS
    # updates slower and can occasionally break them -- but the helper, the
    # services, the hardware access and the settings all land on the real
    # system exactly like every other install, with nothing containerised.
    command -v rpm-ostree >/dev/null 2>&1 \
        || die "rpm-ostree is not installed, so the GUI packages cannot be layered here."
    echo
    echo "  This is an atomic/ostree system: ${OS_NAME:-unknown}"
    echo "  Its /usr is read-only, so the GUI packages are layered onto the"
    echo "  system with rpm-ostree. This needs a REBOOT before the app can run."
    echo
    step "Layering the GUI packages with rpm-ostree"
    echo "  This takes a few minutes and requires a reboot afterward."
    echo "  Packages to layer: $GUI_PKGS"
    # --idempotent so a re-run after a partial install does not fail on
    # the packages that already went in.
    setup_event item qt "PySide6 and Qt Quick" working "Layering packages"
    sudo rpm-ostree install --idempotent -y $GUI_PKGS \
        || die "rpm-ostree could not layer the packages. Nothing else has been changed."
    PENDING_REBOOT=1
    setup_event item qt "PySide6 and Qt Quick" reboot "Layered; reboot required"
    setup_event reboot 1
    say "Packages layered - they become usable after a reboot"
}

# --- fresh install or update? -----------------------------------------------
# An update must not undo work the user has already done: no re-running the
# two-minute fan calibration, no re-installing packages that are present,
# no re-asking questions that were already answered.
PREV_VER="$(prev_get version)"
INSTALLED_VERSION_FILE="$HOME/.local/lib/rogcontrol/__init__.py"
if [ -f "$INSTALLED_VERSION_FILE" ]; then
    INSTALLED_VERSION="$(sed -n 's/^APP_VERSION = "\(.*\)"/\1/p' "$INSTALLED_VERSION_FILE")"
    [ -z "$INSTALLED_VERSION" ] || PREV_VER="$INSTALLED_VERSION"
fi
if [ -n "$PREV_VER" ]; then
    MODE=update
elif [ -f "$HOME/.local/bin/rogcontrol.py" ]; then
    # Installed before this installer started recording state.
    MODE=update; PREV_VER=0
else
    MODE=fresh; PREV_VER=""
fi

case "$MODE" in
    fresh)  step "Fresh install (version $VERSION)" ;;
    update)
        # The second half of an rpm-ostree install. Nothing special has to
        # happen -- every step below is written to be safe to repeat, and
        # the Qt check at the top now passes because the layered packages
        # came up with this boot -- but saying so beats looking like a
        # reinstall the user did not ask for.
        if [ "$(prev_get pending_reboot)" = 1 ]; then
            say "Finishing the install that was waiting on a reboot"
        fi
        if [ "$PREV_VER" = 0 ]; then
            step "Updating an existing install (pre-v10) to version $VERSION"
        elif [ "$PREV_VER" = "$VERSION" ]; then
            step "Reinstalling version $VERSION (repair)"
        else
            step "Updating version $PREV_VER to version $VERSION"
        fi
        say "Your settings, profiles and fan calibration are kept, not reset"

        # Any older version upgrades directly. There is no migration chain
        # to walk: the app only ever fills in config keys that are absent
        # and never rewrites ones that are present.
        if [ "$PREV_VER" != "$VERSION" ]; then
            echo "  Upgrading from $PREV_VER. See 2-FEATURES.txt for what the app does."
        fi

        # Migration used to be left to whichever process happened to load
        # the config next -- the enforcer service, the tray, the window,
        # whichever won the race after this script exited. That meant a
        # migration bug surfaced later, unverified, in a background service
        # with nobody watching, on top of a config this script had already
        # declared "kept, not reset" and moved on from.
        #
        # A same-version repair has nothing to migrate -- migrate_config
        # only fills in keys absent in an older schema, and the file is
        # already this schema -- so there is nothing here worth backing up
        # or re-running.
        if [ "$PREV_VER" != "$VERSION" ] && [ -f "$APP_CONFIG" ]; then
            BACKUP="$APP_CONFIG.backup-v${PREV_VER:-unknown}-$(date +%Y%m%d%H%M%S)"
            cp -p "$APP_CONFIG" "$BACKUP"
            MIGRATE_ERR="$(mktemp)"

            # Migrated and saved now, synchronously, instead of waiting for
            # whatever loads the config next. Verified by profile name
            # rather than a byte-for-byte diff: migrate_config's own
            # contract (config.py) is that it only ever fills in missing
            # keys and never touches or drops one already there, so a
            # profile going missing is the one thing that contract
            # promises cannot happen -- and therefore the one thing worth
            # actually checking rather than trusting.
            if PYTHONPATH="$HOME/.local/lib" python3 -c "
from rogcontrol import config

# profiles is a dict keyed by name, not a list -- so the names are its keys.
before = set(config.load_config('$BACKUP')['profiles'].keys())

# Migrate and rewrite under the config lock, changing nothing else.
config.update_config(lambda cfg: None, path='$APP_CONFIG')

after = set(config.load_config('$APP_CONFIG')['profiles'].keys())

if after != before:
    raise SystemExit(f'profiles before: {sorted(before)} '
                      f'after: {sorted(after)}')
" 2>"$MIGRATE_ERR"
            then
                rm -f "$BACKUP"
                say "Settings migrated to the new format and verified"
            else
                # $APP_CONFIG holds whatever save_config just wrote -- the
                # broken result -- and $BACKUP still holds the untouched
                # original, since nothing above has written to it. Captured
                # in that order: once the restore below runs, the broken
                # copy is gone from everywhere else it could be read back.
                cp -p "$APP_CONFIG" "$BACKUP.failed" 2>/dev/null
                cp -p "$BACKUP" "$APP_CONFIG"
                rm -f "$BACKUP"
                warn "Migration check failed - restored your settings from before it ran"
                warn "  $(cat "$MIGRATE_ERR" 2>/dev/null)"
                warn "  Your original settings are safe, unchanged, at $APP_CONFIG"
                warn "  What migration produced is kept at $BACKUP.failed for a bug report"
            fi
            rm -f "$MIGRATE_ERR"
        fi
        ;;
esac

# ---------------------------------------------------------------- distro ----
# Detection itself happened at the top, before the Qt runtime gate that depends on
# it. This only reports what it found.
step "Detected system"
say "Distro: ${OS_NAME:-unknown}${OS_LIKE:+ (family: $OS_LIKE)}"
say "Package manager: $PM$( [ "$PM_HOST" = none ] && printf '%s' " (atomic - no host package manager)" )"
[ "$ATOMIC" = 1 ] && say "Atomic/ostree system - /usr is read-only"
case "$DESKTOP" in
    gnome) say "Desktop: GNOME" ;;
    kde)   say "Desktop: KDE Plasma" ;;
    *)     say "Desktop: ${XDG_CURRENT_DESKTOP:-unknown}" ;;
esac

# --- ASUS check -------------------------------------------------------------
# Everything here drives ASUS-specific firmware interfaces (asus-wmi, the
# asus_custom_fan_curve hwmon, the ASUS keyboard controller). On any other
# vendor the helper would be useless at best, so stop rather than install
# something that cannot work.
ASUS_DIR=/sys/devices/platform/asus-nb-wmi
VENDOR="$(cat /sys/class/dmi/id/sys_vendor 2>/dev/null || echo unknown)"
PRODUCT="$(cat /sys/class/dmi/id/product_name 2>/dev/null || echo unknown)"
say "Vendor:  $VENDOR"
say "Machine: $PRODUCT"

if [ "${ROGCONTROL_SKIP_VENDOR_CHECK:-0}" = 1 ]; then
    warn "Vendor check skipped by request (ROGCONTROL_SKIP_VENDOR_CHECK=1)"
elif ! printf '%s' "$VENDOR" | grep -qi 'asus'; then
    echo
    die "This machine reports vendor '$VENDOR', not ASUS.

ROG Control talks to ASUS firmware interfaces (asus-wmi platform knobs,
the asus_custom_fan_curve hwmon, ASUS keyboard controllers). None of that
exists on other hardware, so installing it here would not do anything.

If you believe this is wrong (some models report an unusual vendor
string), re-run with:  ROGCONTROL_SKIP_VENDOR_CHECK=1 ./install.sh"
fi

if ! lsmod 2>/dev/null | grep -q '^asus_nb_wmi\|^asus_wmi' \
   && [ ! -d /sys/devices/platform/asus-nb-wmi ]; then
    warn "asus-nb-wmi kernel module not loaded - most controls will be unavailable."
    warn "It normally loads automatically on supported ASUS laptops."
fi

# Graphics backend defaults to supergfxctl. Preserve a valid saved choice on
# upgrade; the GPU tab can change it later. Cardwire requires Wayland.
WAYLAND=0
case "${XDG_SESSION_TYPE:-}" in
    wayland) WAYLAND=1 ;;
    x11) WAYLAND=0 ;;
    *) [ -n "${WAYLAND_DISPLAY:-}" ] && WAYLAND=1 ;;
esac
step "Graphics switching"
GRAPHICS_BACKEND=supergfxctl
case "$(cat "$BACKEND_FILE" 2>/dev/null || true)" in
    cardwire) [ "$WAYLAND" = 0 ] || GRAPHICS_BACKEND=cardwire ;;
esac
say "Graphics backend: $GRAPHICS_BACKEND (change it in the GPU tab)"
if [ "$GRAPHICS_BACKEND" = cardwire ]; then
    say "GPU: Cardwire access will be checked when the app starts"
elif command -v nvidia-smi >/dev/null 2>&1; then
    say "GPU: $(nvidia-smi --query-gpu=name --format=csv,noheader 2>/dev/null | head -1)"
else
    warn "No nvidia-smi yet - GPU controls need the NVIDIA driver"
fi

# The machine is an ASUS and the app is worth installing here, so the atomic
# question deferred at the top can now be asked. Deliberately after the
# vendor check and not before it: this is the first step in the whole script
# that changes anything, and a machine that was going to be turned away
# should be turned away without a container or a layered package on it.
if [ "$QT_OK" = 0 ] && [ "$ATOMIC" = 1 ]; then
    atomic_gui_setup
elif [ "$QT_OK" = 0 ]; then
    step "Installing required GUI packages"
    setup_event item qt "PySide6 and Qt Quick" working "Installing required packages"
    case "$PM" in
        pacman) sudo pacman -S --needed --noconfirm "${QT_PACKAGES[@]}" ;;
        dnf) sudo dnf install -y "${QT_PACKAGES[@]}" ;;
        apt) sudo apt-get update && sudo apt-get install -y "${QT_PACKAGES[@]}" ;;
        *) die "Install PySide6, Qt Quick Controls/Layouts, Qt SVG and the Qt Wayland runtime for python3" ;;
    esac || die "Qt packages could not be installed. Use a distribution release providing PySide6 and Qt 6 QML modules; system-wide pip is not required."
    check_qt_runtime || die "Qt packages installed, but this python3 still cannot load the required runtime. See the diagnostic above."

    QT_OK=1
    setup_event item qt "PySide6 and Qt Quick" installed "Runtime verified"
    maybe_setup_window
fi

# ------------------------------------------------------------ deps: repo ----
# Qt Quick is required above. The following dependencies enable individual
# hardware or desktop-integration features.
#
# tuned-ppd is what Bazzite ships for the same job and it answers on the same
# D-Bus name (see hardware.py's PPD_BUS_NAMES / read_power_mode) -- the app
# already works against it with no powerprofilesctl installed. dnf/rpm-ostree
# refuse power-profiles-daemon outright while tuned-ppd is on the system
# (both provide ppd-service), so this has to be checked before that package
# is ever offered, not just left for the app to cope with at runtime.
have_ppd_or_equiv() {
    command -v powerprofilesctl >/dev/null 2>&1 && return 0
    rpm -q tuned-ppd >/dev/null 2>&1
}

ensure_asus_linux_copr() {
    local relver repo_file
    relver="$(rpm -E %fedora 2>/dev/null)"
    [ -n "$relver" ] || return 1
    repo_file="/etc/yum.repos.d/lukenukem-asus-linux-fedora-$relver.repo"
    [ -f "$repo_file" ] && return 0
    step "Adding asus-linux COPR for supergfxctl"
    sudo curl -fsSL \
        "https://copr.fedorainfracloud.org/coprs/lukenukem/asus-linux/repo/fedora-$relver/lukenukem-asus-linux-fedora-$relver.repo" \
        -o "$repo_file"
}

# Check the actual capture elements, not merely an installed gst command.
have_gst_elements() {
    python3 - "$@" <<'PY_GST'
import sys
try:
    import gi
    gi.require_version('Gst', '1.0')
    from gi.repository import Gst
    Gst.init(None)
    raise SystemExit(0 if all(Gst.ElementFactory.find(name) for name in sys.argv[1:]) else 1)
except (ImportError, ValueError):
    raise SystemExit(1)
PY_GST
}

# Optional feature packages must not prevent unrelated packages installing.
install_optional_packages() {
    local package
    if [ "$PM" = apt ]; then
        sudo apt-get update || warn "Package index refresh failed; trying the existing index"
    fi
    for package in "$@"; do
        setup_event item "$package" "$package" working ""
        case "$PM" in
            pacman) if sudo pacman -S --needed --noconfirm "$package"; then
                setup_event item "$package" "$package" installed ""
                say "Installed $package"
            else setup_event item "$package" "$package" warning "Installation failed"; warn "Could not install $package; its feature may be unavailable"; fi ;;
            dnf) if sudo dnf install -y "$package"; then
                setup_event item "$package" "$package" installed ""
                say "Installed $package"
            else setup_event item "$package" "$package" warning "Installation failed"; warn "Could not install $package; its feature may be unavailable"; fi ;;
            apt) if sudo apt-get install -y "$package"; then
                setup_event item "$package" "$package" installed ""
                say "Installed $package"
            else setup_event item "$package" "$package" warning "Installation failed"; warn "Could not install $package; its feature may be unavailable"; fi ;;
        esac
    done
}

# name|check-command|pacman|dnf|apt
DEPS=(
  "python-evdev (key bindings and Fn Lock)|python3 -c 'import evdev'|python-evdev|python3-evdev|python3-evdev"
  "python-gobject (Gio/GLib integrations)|python3 -c 'import gi'|python-gobject|python3-gobject|python3-gi"
  "GStreamer introspection (Ambient lighting)|have_gst_elements|gstreamer|gstreamer1|gir1.2-gstreamer-1.0"
  "GStreamer video elements (Ambient lighting)|have_gst_elements videorate videoconvert videoscale appsink|gst-plugins-base|gstreamer1-plugins-base|gstreamer1.0-plugins-base"
  "PipeWire capture (Ambient lighting)|have_gst_elements pipewiresrc|gst-plugin-pipewire|pipewire-gstreamer|gstreamer1.0-pipewire"
  "Desktop portal (Ambient lighting)|test -f /usr/share/dbus-1/services/org.freedesktop.portal.Desktop.service|xdg-desktop-portal|xdg-desktop-portal|xdg-desktop-portal"
  "libnotify|command -v notify-send|libnotify|libnotify|libnotify-bin"
  "nvidia-utils (nvidia-smi)|command -v nvidia-smi|nvidia-utils|nvidia-driver|nvidia-utils"
  "nvidia-settings|command -v nvidia-settings|nvidia-settings|nvidia-settings|nvidia-settings"
  "power-profiles-daemon (OS power-mode sync)|have_ppd_or_equiv|power-profiles-daemon|power-profiles-daemon|power-profiles-daemon"
)


missing_pkgs=(); missing_names=()
for entry in "${DEPS[@]}"; do
    IFS='|' read -r name check pac dnfp aptp <<<"$entry"
    case "$PM" in
        pacman) pkg="$pac" ;; dnf) pkg="$dnfp" ;; apt) pkg="$aptp" ;; *) pkg="$pac" ;;
    esac
    setup_event item "$pkg" "$name" checking ""
    if ! eval "$check" >/dev/null 2>&1; then
        case "$PM" in
            pacman) pkg="$pac" ;; dnf) pkg="$dnfp" ;; apt) pkg="$aptp" ;; *) pkg="" ;;
        esac
        setup_event item "${pkg:-$pac}" "$name" queued "Missing"
        missing_names+=("$name")
        [ -n "$pkg" ] && missing_pkgs+=("$pkg")
    else
        setup_event item "$pkg" "$name" present "Check passed"
    fi
done

# rogauracore is the one dependency with no package outside the AUR: it is not
# in Fedora's repos, not in the asus-linux COPR, and no COPR anywhere carries
# it. Until now that meant every non-Arch machine simply went without keyboard
# RGB and was told so at the end of the install.
#
# Upstream publishes a prebuilt x86_64 binary with each release, and that is
# what this installs. Building from source instead would need autoconf,
# automake, gcc, make and libusb's headers -- and on an atomic system layering
# those costs a REBOOT before the build could even start, which a one-shot
# installer cannot do.
#
# Pinned to a version and a checksum rather than following "latest": this
# lands in root's PATH and the privileged helper executes it, so what arrives
# has to be exactly what was reviewed, not whatever the release page happens
# to hold that day. Bump the two together.
ROGAURACORE_VERSION=1.6.2
ROGAURACORE_SHA256=e8ebd6b5d5009a492e83d34d27cc9ad1130448a306ff048a96297878f4e28393
ROGAURACORE_URL="https://github.com/Syndelis/rogauracore/releases/download/$ROGAURACORE_VERSION/rogauracore_amd64.tar.gz"

install_rogauracore_prebuilt() {
    local tmp
    # The only architecture upstream builds -- and every laptop this app
    # targets is x86_64 anyway.
    if [ "$(uname -m)" != x86_64 ]; then
        warn "No rogauracore build published for $(uname -m)"
        return 1
    fi
    command -v curl >/dev/null 2>&1 || {
        warn "curl is missing - cannot fetch rogauracore"; return 1; }
    step "Installing rogauracore $ROGAURACORE_VERSION (keyboard RGB)"
    tmp="$(mktemp -d)" || return 1
    setup_event item rogauracore rogauracore downloading "Fetching pinned release"
    if ! curl -fsSL -o "$tmp/rogauracore.tar.gz" "$ROGAURACORE_URL"; then
        warn "Could not download rogauracore from $ROGAURACORE_URL"
        rm -rf "$tmp"; return 1
    fi
    # Checked before it is unpacked, never after: this is a binary that is
    # about to be run as root by the helper.
    if ! printf '%s  %s\n' "$ROGAURACORE_SHA256" "$tmp/rogauracore.tar.gz" \
         | sha256sum -c --status; then
        warn "rogauracore download did not match its expected checksum"
        warn "NOT installed. Expected sha256 $ROGAURACORE_SHA256"
        rm -rf "$tmp"; return 1
    fi
    if ! tar xzf "$tmp/rogauracore.tar.gz" -C "$tmp" \
       || [ ! -f "$tmp/rogauracore_amd64/usr/bin/rogauracore" ]; then
        warn "rogauracore archive did not contain the expected binary"
        rm -rf "$tmp"; return 1
    fi
    # /usr/local/bin, not ~/.local/bin: the privileged helper resolves this
    # binary as root, and root's PATH does not include a user's home
    # directory. It is also where the helper itself goes, and on an atomic
    # system it is /var/usrlocal, so it survives an rpm-ostree update.
    #
    # The udev rules in the tarball are deliberately NOT installed. They put
    # MODE="0666" on the keyboard's USB device so that any user can drive it,
    # and nothing here needs that -- every call goes through the helper, as
    # root. Widening device permissions for a path this app never takes is
    # not the installer's decision to make.
    setup_event item rogauracore rogauracore installing "Checksum verified"
    if sudo install -o root -g root -m 755 \
            "$tmp/rogauracore_amd64/usr/bin/rogauracore" \
            /usr/local/bin/rogauracore; then
        setup_event item rogauracore rogauracore installed ""
        say "rogauracore installed at /usr/local/bin/rogauracore"
        rm -rf "$tmp"; return 0
    fi
    warn "Could not install rogauracore into /usr/local/bin"
    rm -rf "$tmp"; return 1
}

step "Checking dependencies"
if [ ${#missing_names[@]} -eq 0 ]; then
    say "All repository dependencies already present - nothing to install"
elif [ "$PM_HOST" = none ]; then
    # rpm-ostree path. Every one of these is optional, so a failure here
    # costs a feature, not the install -- attempted automatically rather than
    # just printed, same as the Qt package layering above, but errors are warned
    # past instead of fatal.
    say "Missing packages to install: ${missing_names[*]}"
    if [ ${#missing_pkgs[@]} -gt 0 ]; then
        step "Layering optional packages with rpm-ostree"
        echo "  This is an atomic/ostree system: ${OS_NAME:-unknown}"
        echo "  The following missing optional packages will be layered with rpm-ostree:"
        echo "  ${missing_pkgs[*]}"
        echo "  A reboot is required before layered packages become available."
    fi
    if [ ${#missing_pkgs[@]} -gt 0 ]; then
        for package in "${missing_pkgs[@]}"; do
            setup_event item "$package" "$package" working "Layering package"
            if sudo rpm-ostree install --idempotent -y "$package"; then
                PENDING_REBOOT=1
                setup_event item "$package" "$package" reboot "Layered; reboot required"
                setup_event reboot 1
                say "Layered $package - available after a reboot"
            else
                setup_event item "$package" "$package" warning "Layering failed"
                warn "Could not layer $package; its feature may be unavailable"
            fi
        done
    fi
else
    say "Missing packages to install: ${missing_names[*]}"
    if [ ${#missing_pkgs[@]} -gt 0 ] && [ "$PM" != unknown ]; then
        echo "  Will install: ${missing_pkgs[*]}"
        install_optional_packages "${missing_pkgs[@]}"
    else
        warn "Install these manually for your distro"
    fi
fi

# ------------------------------------------------------------- CPU vendor ---
# ryzenadj drives the Ryzen SMU mailbox, so the power limits and the Curve
# Optimizer are AMD-only. This script used to install it on every Arch
# machine it ran on, which put those controls on screen on Intel laptops
# driving a tool that could never work there. The app now hides them by
# vendor; this stops the package being pulled in for nothing as well.
CPU_IS_AMD=0
grep -q AuthenticAMD /proc/cpuinfo 2>/dev/null && CPU_IS_AMD=1

# Offer to take back what an earlier version installed here. Only offered,
# never automatic, and only for a package this machine cannot use: removing
# something from someone's system is their call, so the default is no.
if [ "$CPU_IS_AMD" -eq 0 ] && [ "$PM" = pacman ] && pacman -Qq ryzenadj >/dev/null 2>&1; then
    step "ryzenadj on a non-AMD CPU"
    warn "ryzenadj is installed but only works on AMD Ryzen chips."
    warn "ROG Control ignores it here - the CPU page hides the power limits"
    warn "and the Curve Optimizer on this machine either way."
    # "|| a=" so a run with nothing on stdin takes the [y/N] default rather
    # than dying at EOF under set -e.
    setup_event prompt ryzenadj "Remove ryzenadj with pacman? [y/N]"
    read -rp "  Remove it with pacman? [y/N] " a || a=""
    if [[ "${a:-N}" =~ ^[Yy] ]]; then
        sudo pacman -Rns --noconfirm ryzenadj && say "ryzenadj removed" || \
            warn "pacman could not remove it - check the output above"
    else
        warn "Left in place - it is harmless, just unused"
    fi
fi

# -------------------------------------------------------------- deps: AUR ---
# rogauracore (keyboard RGB) and ryzenadj (CPU power limits) are not in the
# normal repos. Only attempted on Arch-family systems, and ryzenadj only on
# AMD -- see the CPU vendor block above.
ensure_aur_helper() {
    local h tmp
    for h in yay paru; do
        if command -v "$h" >/dev/null 2>&1; then AUR="$h"; return 0; fi
    done
    step "Installing yay for AUR dependencies"
    sudo pacman -S --needed --noconfirm git base-devel
    tmp="$(mktemp -d)"
    if ! git clone --depth 1 https://aur.archlinux.org/yay-bin.git "$tmp/yay-bin" \
       || ! (cd "$tmp/yay-bin" && makepkg -si --noconfirm); then
        rm -rf "$tmp"
        return 1
    fi
    rm -rf "$tmp"
    AUR=yay
}

for tool in rogauracore ryzenadj; do
    setup_event item "$tool" "$tool" checking ""
    if command -v "$tool" >/dev/null 2>&1; then
        setup_event item "$tool" "$tool" present ""
    elif [ "$tool" = ryzenadj ] && { [ "$CPU_IS_AMD" = 0 ] || [ "$PM" != pacman ]; }; then
        setup_event item "$tool" "$tool" warning "Not installed automatically on this CPU/distribution"
    else
        setup_event item "$tool" "$tool" queued "Missing"
    fi
done
aur_want=()
if [ "$PM" = pacman ]; then
    if ! command -v rogauracore >/dev/null 2>&1 || \
       { [ "$CPU_IS_AMD" -eq 1 ] && ! command -v ryzenadj >/dev/null 2>&1; }; then
        step "AUR dependencies"
        AUR=""
        ensure_aur_helper || warn "Could not install an AUR helper"

        if [ -n "$AUR" ]; then
            aur_want=()
            command -v rogauracore >/dev/null 2>&1 || aur_want+=("rogauracore-git")
            if [ "$CPU_IS_AMD" -eq 1 ]; then
                command -v ryzenadj >/dev/null 2>&1 || aur_want+=("ryzenadj")
            fi
            if [ ${#aur_want[@]} -gt 0 ]; then
                echo "  Installing from AUR: ${aur_want[*]}"
                for package in "${aur_want[@]}"; do
                    setup_event item "${package%-git}" "${package%-git}" working "AUR package operation"
                done
                "$AUR" -S --needed --noconfirm "${aur_want[@]}" || \
                    warn "AUR install had problems - check output above"
            fi
        else
            warn "Skipping AUR packages. Keyboard RGB needs rogauracore;"
            if [ "$CPU_IS_AMD" -eq 1 ]; then
                warn "CPU power limits need ryzenadj."
                if ! command -v ryzenadj >/dev/null 2>&1; then
                    setup_event item ryzenadj ryzenadj warning "AUR helper unavailable; CPU power limits need ryzenadj"
                fi
            fi
        fi
    fi
fi

# Report AUR outcomes from the tools now available, not helper launch.
if [ "$PM" = pacman ] && [ "${#aur_want[@]}" -gt 0 ]; then
    for package in "${aur_want[@]}"; do
        tool="${package%-git}"
        if command -v "$tool" >/dev/null 2>&1; then
            setup_event item "$tool" "$tool" installed "Tool available"
        else
            setup_event item "$tool" "$tool" warning "AUR tool unavailable"
        fi
    done
fi

# Last resort, and on anything that is not Arch the ONLY one: there is no
# rogauracore package for Fedora, Bazzite or Debian to have tried above. This
# also catches an Arch machine whose owner declined to build an AUR helper --
# the block above then installed nothing at all.
if ! command -v rogauracore >/dev/null 2>&1 && [ ! -x /usr/local/bin/rogauracore ]; then
    step "Keyboard RGB"
    warn "rogauracore is missing - keyboard colours and effects need it"
    echo "  Installs upstream's prebuilt binary (version $ROGAURACORE_VERSION,"
    echo "  pinned to a checksum) into /usr/local/bin. Backlight brightness"
    echo "  works without it; colours and effects do not."
    install_rogauracore_prebuilt || { setup_event item rogauracore rogauracore warning "Installation failed"; warn "Keyboard RGB dependency could not be installed"; }
fi

# Ensure both graphics backends are available.
# Skip packages already installed.
setup_event item supergfxctl "supergfxctl" checking ""
if ! command -v supergfxctl >/dev/null 2>&1; then
    setup_event item supergfxctl "supergfxctl" working "Package operation"
    step "Installing supergfxctl"
    case "$PM_HOST" in
        none)
            ensure_asus_linux_copr \
                || die "Could not configure the asus-linux repository"
            sudo rpm-ostree install --idempotent -y supergfxctl \
                || die "Could not layer supergfxctl"
            PENDING_REBOOT=1 ;;
        pacman)
            if pacman -Si supergfxctl >/dev/null 2>&1; then
                sudo pacman -S --needed --noconfirm supergfxctl \
                    || die "Could not install supergfxctl from repository"
            else
                AUR=""
                ensure_aur_helper || die "Could not install yay for supergfxctl"
                "$AUR" -S --needed --noconfirm supergfxctl \
                    || die "Could not install supergfxctl from AUR"
            fi ;;
        dnf)
            ensure_asus_linux_copr \
                || die "Could not configure the asus-linux repository"
            sudo dnf install -y supergfxctl \
                || die "Could not install supergfxctl" ;;
        apt)
            sudo apt-get update && sudo apt-get install -y supergfxctl \
                || die "supergfxctl is not available from this apt repository" ;;
        *) die "No automatic supergfxctl package source for this distribution" ;;
    esac
    if [ "$PM_HOST" = none ]; then
        setup_event item supergfxctl "supergfxctl" reboot "Layered; reboot required"
        setup_event reboot 1
    else
        setup_event item supergfxctl "supergfxctl" installed "Package command completed"
    fi
else
    setup_event item supergfxctl "supergfxctl" present ""
fi

# Terra signing keys, one per Fedora release: primary fingerprints as served by
# https://repos.fyralabs.com/terraNN/key.asc. An unlisted release or a key that
# does not match is refused rather than installed unverified.
terra_fingerprint() {
    case "$1" in
        41) echo 13C97683122B3B4C28E5D4133B922F8474A2DEA2 ;;
        42) echo 63FBD5230A95AACC5F9D2A19CD9A823AD6A7A542 ;;
        43) echo 47F7A5060E38FC07F674D11BE43DBFE05C4F92A3 ;;
        44) echo AE09157A4DE88B497EA1D5D300CDAB43DE226D6F ;;
        45) echo C2AC02124AF114F086592E3C8DDE7D14C1C23D8C ;;
        *) return 1 ;;
    esac
}

add_terra_repo() {
    local release pinned actual tmp status=1
    release="$(rpm -E %fedora)" || return 1
    pinned="$(terra_fingerprint "$release")" \
        || { warn "No pinned Terra key for release $release"; return 1; }
    tmp="$(mktemp -d)" || return 1
    if curl -fsSL --proto '=https' -o "$tmp/key.asc" \
            "https://repos.fyralabs.com/terra$release/key.asc"; then
        # Every primary key in the file, so nothing can ride along with ours.
        actual="$(gpg --homedir "$tmp" --batch --show-keys --with-colons "$tmp/key.asc" \
            | awk -F: '$1=="pub"{primary=1} $1=="fpr" && primary{print $10; primary=0}')"
        if [ "$actual" = "$pinned" ]; then
            sudo dnf install -y \
                --repofrompath "terra,https://repos.fyralabs.com/terra$release" \
                --setopt=terra.gpgcheck=1 --setopt="terra.gpgkey=file://$tmp/key.asc" \
                terra-release terra-gpg-keys && status=0
        else
            warn "Terra key fingerprint does not match the pinned value; refusing it"
        fi
    fi
    rm -rf "$tmp"
    return "$status"
}

# Cardwire is distributed outside the default repository on some distros.
CARDWIRE_SKIPPED=0
setup_event item cardwire "Cardwire" checking ""
if ! command -v cardwire >/dev/null 2>&1; then
    setup_event item cardwire "Cardwire" working "Package operation"
    step "Installing Cardwire"
    case "$PM_HOST" in
        none)
            sudo rpm-ostree install --idempotent -y cardwire \
                || die "Could not layer Cardwire; configure Terra and retry"
            PENDING_REBOOT=1 ;;
        pacman)
            if pacman -Si cardwire >/dev/null 2>&1; then
                sudo pacman -S --needed --noconfirm cardwire \
                    || die "Cardwire installation from repository failed"
            else
                AUR=""
                ensure_aur_helper || die "Could not install yay to fetch Cardwire"
                "$AUR" -S --needed --noconfirm cardwire \
                    || die "Cardwire installation from AUR failed"
            fi ;;
        dnf)
            if ! sudo dnf install -y cardwire; then
                step "Adding the Terra package repository for Cardwire"
                if add_terra_repo; then
                    sudo dnf install -y cardwire \
                        || die "Cardwire installation from Terra failed"
                else
                    # Never install unverified: go on without Cardwire.
                    CARDWIRE_SKIPPED=1
                    warn "Skipping Cardwire: no verified Terra repository for this Fedora release"
                fi
            fi ;;
        apt)
            CARDWIRE_TMP="$(mktemp -d)"
            if ! python3 - "$CARDWIRE_TMP" "$(dpkg --print-architecture)" <<'PY'
import hashlib
import pathlib
import sys
import urllib.request

# Pinned release; digests are the ones GitHub publishes for these assets.
VERSION = "0.12.5"
SHA256 = {
    "amd64": "d4108feb93e0496129ee128a5dd305276b5146ad5f3ed41e9c2c78a7f9c3b526",
    "arm64": "c253a065f277cdc24b3b45112d3112af139002945df8efedbc77652778dc6c1b",
}
target, arch = pathlib.Path(sys.argv[1]), sys.argv[2]
if arch not in SHA256:
    raise SystemExit(f"No pinned Cardwire package for {arch}")
url = ("https://github.com/OpenGamingCollective/cardwire/releases/download/"
       f"v{VERSION}/cardwire_{VERSION}-1_{arch}.deb")
with urllib.request.urlopen(urllib.request.Request(
        url, headers={"User-Agent": "rogcontrol-installer"}), timeout=120) as response:
    package = response.read()
if hashlib.sha256(package).hexdigest() != SHA256[arch]:
    raise SystemExit("Cardwire package checksum mismatch; refusing to install it")
(target / "cardwire.deb").write_bytes(package)
PY
            then
                rm -rf "$CARDWIRE_TMP"
                die "Could not download the Cardwire package for this architecture"
            fi
            sudo apt-get install -y "$CARDWIRE_TMP/cardwire.deb" \
                || die "Cardwire .deb installation failed"
            rm -rf "$CARDWIRE_TMP" ;;
        *) die "No automatic Cardwire package source for this distribution" ;;
    esac
    if [ "$CARDWIRE_SKIPPED" = 1 ]; then
        setup_event item cardwire "Cardwire" warning "Skipped; could not be verified"
    elif [ "$PM_HOST" = none ]; then
        setup_event item cardwire "Cardwire" reboot "Layered; reboot required"
        setup_event reboot 1
    else
        setup_event item cardwire "Cardwire" installed "Package command completed"
    fi
else
    setup_event item cardwire "Cardwire" present ""
fi

if [ "$PENDING_REBOOT" = 0 ]; then
    for backend in supergfxctl cardwire; do
        [ "$backend" = cardwire ] && [ "$CARDWIRE_SKIPPED" = 1 ] && continue
        command -v "$backend" >/dev/null 2>&1 \
            || die "$backend was not installed successfully"
    done
fi

# Record the choice only after a verified handover, with the same recovery
# used by the GPU tab. Run the bundled helper through sudo until it is installed.
if [ "$CARDWIRE_SKIPPED" = 1 ]; then
    # The backend handover needs both services, so only start supergfxd.
    sudo systemctl enable --now supergfxd.service \
        || warn "Could not start supergfxd; graphics switching may be unavailable"
elif [ "$PENDING_REBOOT" = 0 ]; then
    if ! PYTHONPATH="$SCRIPT_DIR/.." python3 - "$GRAPHICS_BACKEND" "$SCRIPT_DIR/rogcontrol-helper" "$BACKEND_FILE" <<'PYGRAPHICS'
from pathlib import Path
import subprocess
import sys
from rogcontrol import graphics_backend, hardware


def installer_helper(*args, timeout=30):
    result = subprocess.run(['sudo', 'bash', sys.argv[2], *map(str, args)],
                            capture_output=True, text=True, timeout=timeout)
    return result.returncode == 0, (result.stderr or result.stdout).strip()


hardware.run_helper = installer_helper
graphics_backend.BACKEND_FILE = Path(sys.argv[3])
try:
    print(graphics_backend.configure_backend(sys.argv[1]))
except Exception as error:
    print(str(error), file=sys.stderr)
    sys.exit(1)
PYGRAPHICS
    then
        die "Graphics backend setup failed; see recovery details above"
    fi
else
    # Layered packages cannot run until reboot. Keep the existing choice until
    # the second installer run can configure and verify the services.
    say "Graphics service setup deferred until reboot and the next installer run"
fi

command -v rogauracore >/dev/null 2>&1 || [ -x /usr/local/bin/rogauracore ] || warn "rogauracore missing - keyboard RGB colour/modes unavailable (brightness still works)"
if [ "$CPU_IS_AMD" -eq 1 ]; then
    command -v ryzenadj >/dev/null 2>&1 || [ -x /usr/local/bin/ryzenadj ] || warn "ryzenadj missing - CPU power limit controls unavailable"
else
    # Not "not offered" outright any more: the app's own PL1/PL2 backend
    # (through asus-wmi, or RAPL as a fallback) needs no package at all, only
    # the firmware exposing the right sysfs nodes -- see
    # docs/INTEL-SUPPORT-PLAN.txt. `rogcontrol --hardware-report` gives the
    # full picture; this line is a same-session hint towards it.
    if [ -e "$ASUS_DIR/ppt_pl1_spl" ] && [ -e "$ASUS_DIR/ppt_pl2_sppt" ]; then
        say "Non-AMD CPU - PL1/PL2 firmware power limits found, no Curve Optimizer"
    else
        warn "Non-AMD CPU - no PL1/PL2 firmware nodes found; RAPL may still work"
        warn "  as a fallback, or this model may have neither - the hardware"
        warn "  report below is how to find out for certain."
    fi
fi

# --------------------------------------------------------------- helper -----
step "Installing privileged helper"
sudo install -o root -g root -m 755 "$SCRIPT_DIR/rogcontrol-helper" /usr/local/bin/rogcontrol-helper
sudo install -d -o root -g root -m 755 /usr/local/lib/rogcontrol
sudo install -o root -g root -m 644 "$SCRIPT_DIR/nvidia_api.py" \
    /usr/local/lib/rogcontrol/nvidia_api.py
sudo install -o root -g root -m 644 "$SCRIPT_DIR/nvidia_clocks.py" \
    /usr/local/lib/rogcontrol/nvidia_clocks.py
sudo install -o root -g root -m 644 "$SCRIPT_DIR/aura_power.py" \
    /usr/local/lib/rogcontrol/aura_power.py
sudo install -o root -g root -m 644 "$SCRIPT_DIR/nvidia_boot.py" \
    /usr/local/lib/rogcontrol/nvidia_boot.py
say "Helper installed at /usr/local/bin/rogcontrol-helper"

# The app calls the helper through `sudo -n` (non-interactive) from a
# background service, so it needs a passwordless rule. Scoped to exactly
# this one binary for this one user - not a general sudo exemption.
# Validated with visudo before being put in place; a malformed sudoers file
# can lock you out of sudo entirely, so this never writes it directly.
SUDOERS=/etc/sudoers.d/rogcontrol
RULE="$USER ALL=(root) NOPASSWD: /usr/local/bin/rogcontrol-helper"
if sudo test -f "$SUDOERS" && sudo grep -qF "$RULE" "$SUDOERS" 2>/dev/null; then
    say "sudoers rule already present"
else
    tmp="$(mktemp)"; printf '%s\n' "$RULE" > "$tmp"
    if sudo visudo -cqf "$tmp" 2>/dev/null; then
        sudo install -o root -g root -m 440 "$tmp" "$SUDOERS"
        say "sudoers rule installed (passwordless, this binary only)"
    else
        warn "sudoers rule failed validation - NOT installed"
        warn "Add manually with 'sudo visudo -f $SUDOERS':"
        warn "  $RULE"
    fi
    rm -f "$tmp"
fi

# ------------------------------------------------------- keyboard input -----
# Input access is granted only to someone who has key bindings or Fn Lock on,
# so upgrades keep it for them. Enabling either in the app installs it later.
step "Configuring optional keyboard input access"
INPUT_OPTIN="$(python3 - "$APP_CONFIG" <<'PYINPUT'
import json
import sys

try:
    with open(sys.argv[1]) as stream:
        cfg = json.load(stream)
    print(int(any(isinstance(cfg.get(key), dict) and cfg[key].get('enabled') is True
                  for key in ('key_bindings', 'fn_lock'))))
except FileNotFoundError:
    print(0)
except (OSError, ValueError, AttributeError):
    print('unknown')
PYINPUT
)" || INPUT_OPTIN=unknown
case "$INPUT_OPTIN" in
    1) if sudo /usr/local/bin/rogcontrol-helper inputaccess 1; then
           say "ASUS input access kept for your key bindings / Fn Lock"
       else
           warn "Could not set up input access; turn key bindings or Fn Lock off and on in the app"
       fi ;;
    0) sudo /usr/local/bin/rogcontrol-helper inputaccess 0 >/dev/null \
           || warn "Could not remove unused input access rules"
       say "No input access granted; enabling key bindings or Fn Lock adds it" ;;
    *) warn "Could not read your settings; input access left as it was" ;;
esac

# ------------------------------------------------------------- sleep hook ---
# The suspend/resume fan-drop hook is gone (no longer wanted). Clean up any
# copy an older install left behind, from every location it has ever lived in.
SLEEP_HOOK=/usr/local/bin/rogcontrol-fan-sleep-hook
SLEEP_UNIT=/etc/systemd/system/rogcontrol-fan-sleep.service
if sudo test -e "$SLEEP_UNIT" 2>/dev/null; then
    step "Removing old suspend/resume fan hook"
    sudo systemctl disable rogcontrol-fan-sleep.service >/dev/null 2>&1 || true
    sudo rm -f "$SLEEP_UNIT"
    sudo systemctl daemon-reload
fi
for OLD_SLEEP_HOOK in "$SLEEP_HOOK" \
                      /usr/lib/systemd/system-sleep/rogcontrol-fan-sleep-hook \
                      /etc/systemd/system-sleep/rogcontrol-fan-sleep-hook; do
    if sudo test -e "$OLD_SLEEP_HOOK" 2>/dev/null; then
        sudo rm -f "$OLD_SLEEP_HOOK" \
            && say "Removed old fan hook from $(dirname "$OLD_SLEEP_HOOK")"
    fi
done

# ------------------------------------------------------------------ app -----
step "Installing application"
mkdir -p "$HOME/.local/bin"

# The application is a python package now, not one big script, so it goes
# where an import can find it rather than into ~/.local/bin. The enforcer and
# the tray both already look for it here (they add ~/.local/lib to sys.path
# when there is no package beside them).
#
# Wiped first: a module deleted or renamed between versions would otherwise
# stay behind and keep being importable, and a stale __pycache__ next to a
# newer source file is its own class of confusing. Nothing of the user's
# lives here -- settings are in ~/.config/rogcontrol.json.
#
# The enforcer imports out of this directory and is Restart=always, so it has
# to be stopped for the moment the directory does not exist. Left running, it
# dies on ImportError, systemd restarts it, and it dies again -- and an
# install interrupted anywhere in here (set -e, a full disk, Ctrl-C) leaves
# it crash-looping for as long as the machine is up. Stopped, the worst case
# is a service that is not running until the next install or login, which is
# visible and harmless. It is started again at the end of the services step.
stop_running_app
ENFORCER_WAS_RUNNING=0
if systemctl --user is-active --quiet rogcontrol-enforcer.service 2>/dev/null; then
    ENFORCER_WAS_RUNNING=1
    systemctl --user stop rogcontrol-enforcer.service >/dev/null 2>&1 || true
    say "Stopped the enforcer while the library is replaced"
fi
# Same reasoning as the enforcer above: now that the tray is Restart=on-
# failure too, an ImportError from a half-replaced library would otherwise
# crash-loop it for as long as the directory is missing.
if systemctl --user is-active --quiet rogcontrol-tray.service 2>/dev/null; then
    systemctl --user stop rogcontrol-tray.service >/dev/null 2>&1 || true
    say "Stopped the tray while the library is replaced"
fi

LIBDIR="$HOME/.local/lib/rogcontrol"
rm -rf "$LIBDIR"
mkdir -p "$LIBDIR/qt" "$LIBDIR/qml" "$LIBDIR/gnome-tray"
for f in "$SCRIPT_DIR"/*.py; do
    # rogcontrol-*.py are the standalone executables sitting in the same
    # directory. They are not part of the package (and are not even importable
    # module names), so they go to ~/.local/bin below instead.
    case "$(basename "$f")" in rogcontrol-*) continue ;; esac
    install -m 644 "$f" "$LIBDIR/"
done
for sub in qt qml gnome-tray; do
    cp -R "$SCRIPT_DIR/$sub/." "$LIBDIR/$sub/"
done
find "$LIBDIR" -type d -name __pycache__ -prune -exec rm -rf {} +
say "Application package installed to ~/.local/lib/rogcontrol"

# The launcher. `python3 -m rogcontrol` with ~/.local/lib on the path, which
# is the one thing a user, a .desktop file and the tray all need and none of
# them should have to know. Flags are passed straight through, so
# --minimized/--toggle/--self-test/--quit all still work.
cat > "$HOME/.local/bin/rogcontrol" <<EOF
#!/usr/bin/env bash
# ROG Control launcher - generated by install.sh, edits will be overwritten.
export PYTHONPATH="$HOME/.local/lib\${PYTHONPATH:+:\$PYTHONPATH}"
exec python3 -m rogcontrol "\$@"
EOF
chmod 755 "$HOME/.local/bin/rogcontrol"
say "Launcher installed: ~/.local/bin/rogcontrol"

for s in rogcontrol-tray rogcontrol-cycle-profile.py rogcontrol-cycle-kbdlight.py \
         rogcontrol-adjust-kbdbrightness.py rogcontrol-adjust-kbdspeed.py \
         rogcontrol-apply.py rogcontrol-enforcer.py; do
    install -m 755 "$SCRIPT_DIR/$s" "$HOME/.local/bin/$s"
done
say "Tray and shortcut scripts installed to ~/.local/bin"

# The retired standalone application this replaces. Removed so that nothing -- an old
# autostart entry a desktop has already cached, a hotkey the user bound by
# hand, muscle memory at a terminal -- can start the retired window against
# the same config the new one is using. Only that one file: the settings, the
# services and the helper are shared by both and stay exactly where they are.
if [ -f "$HOME/.local/bin/rogcontrol.py" ]; then
    rm -f "$HOME/.local/bin/rogcontrol.py"
    say "Removed the old standalone app (~/.local/bin/rogcontrol.py) - settings kept"
    if pgrep -f "local/bin/rogcontrol.py" >/dev/null 2>&1; then
        warn "The old app is still running. Quit it from its tray icon (or log"
        warn "out) before using the new one - two trays would fight over the config."
    fi
fi

mkdir -p "$HOME/.local/share/icons/hicolor/256x256/apps"
install -m 644 "$SCRIPT_DIR/rogcontrol.png" \
    "$HOME/.local/share/icons/hicolor/256x256/apps/rogcontrol.png"
# Keep the tray's legacy base icon separate from the app-grid icon.
install -m 644 "$SCRIPT_DIR/rogcontrol-Performance.png" \
    "$HOME/.local/share/icons/hicolor/256x256/apps/rogcontrol-Performance.png"
rm -f "$HOME/.local/share/icons/hicolor/256x256/apps/rogcontrol-tray.png"
# The tray's per-profile-colour icons
# (Performance and any custom profile), these two cover Quiet and the two
# Balanced profiles. See rogcontrol-tray's PROFILE_ICON_PATH.
install -m 644 "$SCRIPT_DIR/rogcontrol-quiet.png" \
    "$HOME/.local/share/icons/hicolor/256x256/apps/rogcontrol-quiet.png"
install -m 644 "$SCRIPT_DIR/rogcontrol-balanced.png" \
    "$HOME/.local/share/icons/hicolor/256x256/apps/rogcontrol-balanced.png"
rm -f "$HOME/.local/share/icons/hicolor/scalable/apps/rogcontrol.svg"
for size in 16x16 22x22 24x24 32x32 48x48 64x64 128x128 512x512; do
    rm -f "$HOME/.local/share/icons/hicolor/$size/apps/rogcontrol.png"
done
gtk-update-icon-cache -f "$HOME/.local/share/icons/hicolor" 2>/dev/null || true
say "Icon installed (stale sizes removed, cache refreshed)"

mkdir -p "$HOME/.local/share/applications"
sed "s|/home/YOUR_USERNAME|$HOME|g" "$SCRIPT_DIR/org.rogcontrol.RogControl.desktop" \
    > "$HOME/.local/share/applications/org.rogcontrol.RogControl.desktop"
sed "s|/home/YOUR_USERNAME|$HOME|g" "$SCRIPT_DIR/rogcontrol-cycle-profile.desktop" \
    > "$HOME/.local/share/applications/rogcontrol-cycle-profile.desktop"
update-desktop-database "$HOME/.local/share/applications" 2>/dev/null || true
say "App-grid entry installed; tray startup follows the Start on boot setting"

# --- fresh install: create settings before starting any service --------------
# Without this a fresh install leaves no config at all, and the boot-apply
# service returns immediately because there is nothing to apply -- so a new
# user gets whatever the firmware happened to be doing until they open the
# window. Create GPU-aware defaults before the startup helper reads config;
# the apply service below then applies them only when Start on boot is enabled.
#
# load_config() returns GPU-aware defaults; save_config() writes them only
# when the file is absent, preserving existing settings on updates.
if [ ! -f "$APP_CONFIG" ]; then
    if PYTHONPATH="$HOME/.local/lib" python3 -c "
import os
from rogcontrol import config, hardware
limits = hardware.detect_gpu_limits()
with config.config_lock():
    # Re-checked under the lock: never overwrite settings that appeared meanwhile.
    if not os.path.exists(config.CONFIG_PATH):
        config.save_config(config.load_config(gpu_min_w=limits['min_w'], gpu_max_w=limits['max_w']))
" 2>/dev/null
    then
        say "Default settings written to $(basename "$APP_CONFIG")"
    else
        warn "Could not write the default settings - open the app once to create them"
    fi
fi

# -------------------------------------------------------------- services ----
step "Installing services"
mkdir -p "$HOME/.config/systemd/user"
install -m 644 "$SCRIPT_DIR/rogcontrol-apply.service" \
               "$SCRIPT_DIR/rogcontrol-enforcer.service" \
               "$SCRIPT_DIR/rogcontrol-session.service" \
               "$SCRIPT_DIR/rogcontrol-tray.service" "$HOME/.config/systemd/user/"
systemctl --user daemon-reload
# Stop any tray launched by a legacy desktop entry before applying the saved
# preference. The shared startup helper removes both legacy autostart entries.
pkill -f 'python3? .*/rogcontrol-tray$' 2>/dev/null || true
START_ON_BOOT=unknown
if START_ON_BOOT="$(PYTHONPATH="$HOME/.local/lib" python3 - <<'PY_STARTUP'
import sys
from rogcontrol import startup

enabled = startup.is_enabled()
print('1' if enabled else '0')
try:
    startup.configure_services(enabled, start_now=True)
except Exception as error:
    print(f'Could not configure ROG Control startup: {error}', file=sys.stderr)
    raise SystemExit(1)
PY_STARTUP
)"; then
    if [ "$START_ON_BOOT" = 1 ]; then
        say "Start on boot enabled: hardware services at OS boot, tray at graphical login"
    else
        say "Start on boot is off: profile apply, enforcer and tray services disabled"
    fi
else
    warn "Could not apply the saved Start on boot setting; check the error above."
fi

# An intentionally disabled enforcer is not a startup failure.
if [ "$START_ON_BOOT" = 1 ]; then
    if systemctl --user is-active --quiet rogcontrol-enforcer.service 2>/dev/null; then
        say "Enforcer is running on the new library"
    elif [ "$(systemctl --user is-active rogcontrol-enforcer.service 2>/dev/null || true)" = activating ] \
      || [ "$(systemctl --user is-active rogcontrol-apply.service 2>/dev/null || true)" = activating ]; then
        say "Enforcer startup is in progress; it waits for the initial profile apply"
    elif [ "$ENFORCER_WAS_RUNNING" = 1 ]; then
        warn "The enforcer did not come back up after the update."
        warn "  systemctl --user status rogcontrol-enforcer.service"
    fi
fi

# Leftovers from an older build that used keyboard power-event hooks.
if [ -f /etc/systemd/system-sleep/rogcontrol-sleep-hook.py ] || \
   [ -f /etc/systemd/system/rogcontrol-shutdown-hook.service ]; then
    sudo systemctl disable --now rogcontrol-shutdown-hook.service 2>/dev/null || true
    sudo rm -f /etc/systemd/system/rogcontrol-shutdown-hook.service \
               /etc/systemd/system-sleep/rogcontrol-sleep-hook.py \
               /usr/local/bin/rogcontrol-shutdown-hook.py
    sudo systemctl daemon-reload
    say "Removed leftover hooks from an earlier install"
fi

# --------------------------------------------------------------- verify -----
step "Verifying"
if sudo -n /usr/local/bin/rogcontrol-helper asusd_status >/dev/null 2>&1; then
    say "Passwordless helper works"
else
    warn "Helper not callable without a password - the enforcer cannot work."
    warn "Check $SUDOERS."
fi

# The installed runtime diagnostic loads Qt and QML only. It never imports
# device controllers, probes hardware, starts services, or needs a display.
if [ "$PENDING_REBOOT" = 1 ]; then
    warn "Skipping the Qt runtime check until after the reboot"
elif python3 "$LIBDIR/qt/runtime.py"; then
    setup_event item qt "PySide6 and Qt Quick" present "Installed runtime verified"
    say "Installed Qt runtime and QML modules are available"
else
    setup_event item qt "PySide6 and Qt Quick" failed "Installed runtime check failed"
    warn "The installed Qt runtime is incomplete - the window will not start."
    warn "Run: python3 \"$LIBDIR/qt/runtime.py\""
fi

# Exec=rogcontrol in the .desktop file resolves through PATH, and the launcher
# is useless from a terminal otherwise too. Most desktops add ~/.local/bin,
# but not all of them do.
if [ "$(command -v rogcontrol 2>/dev/null)" = "$HOME/.local/bin/rogcontrol" ]; then
    say "Launcher is on PATH"
else
    warn "~/.local/bin is not on your PATH, so 'rogcontrol' will not be found."
    warn "Add it in ~/.profile (or your shell's rc file) and log back in:"
    warn "  export PATH=\"\$HOME/.local/bin:\$PATH\""
fi

# What this particular machine supports. The app greys out anything missing
# rather than offering a control that silently does nothing, so this is
# just telling you up front what you will and will not see.
echo
echo "  Feature support on this machine:"
# Probe on every run so a changed driver, kernel, package, or session can
# change the feature report. An update preserves settings and fan calibration,
# but does not reuse old capability answers.
#
# cap <label> <0|1> <state-key> [note]
CAP_STATE=""
cap() {
    local label="$1" now="$2" key="$3" note="${4:-}" before mark suffix=""
    before="$(prev_get "cap_$key")"
    CAP_STATE="${CAP_STATE}cap_$key=$now"$'\n'
    if [ "$MODE" = update ] && [ -n "$before" ] && [ "$before" != "$now" ]; then
        if [ "$now" -eq 1 ]; then suffix="  <- NEW since last install"
        else suffix="  <- NO LONGER AVAILABLE"; fi
    elif [ "$MODE" = update ] && [ -z "$before" ]; then
        suffix="  <- newly checked in v$VERSION"
    fi
    if [ "$now" -eq 1 ]; then mark="$OK"; else mark="$WARN"; fi
    printf '    %s %s%s%s\n' "$mark" "$label" \
        "$( [ "$now" -eq 1 ] || printf '%s' "${note:+ - $note}" )" "$suffix"
}
# The window and installer share these probes. Run them unconditionally after
# installing the new package, so an update checks the new driver/kernel and
# newly added features just as a fresh install does. The report is read-only
# apart from temporary write/restore checks used to verify writable GPU knobs.
FEATURE_REPORT=""
if FEATURE_REPORT="$(PYTHONPATH="$HOME/.local/lib" python3 -m rogcontrol.feature_report 2>/dev/null)" \
    && [ -n "$FEATURE_REPORT" ]; then
    while IFS='|' read -r key label available; do
        [ -n "$key" ] || continue
        cap "$label" "$available" "$key" "unavailable on this device or session"
    done <<< "$FEATURE_REPORT"
else
    warn "Feature detection failed; open ROG Control to retry the live checks."
    # A transient probe failure must not erase the last recorded capabilities.
    CAP_STATE="$(grep '^cap_' "$STATE_FILE" 2>/dev/null || true)"
    [ -z "$CAP_STATE" ] || CAP_STATE+=$'\n'
fi

# --- fan calibration status -------------------------------------------------
# The calibration lives in the app's own config and is never touched by the
# installer, so an update keeps it. Only say something if it is missing.
echo
if grep -q '"fan_rpm_cal"' "$APP_CONFIG" 2>/dev/null; then
    say "Fan RPM calibration found - kept as is, no need to re-run it"
elif [ "$(prev_get cap_fan_curve)" = 1 ] || grep -qx asus_custom_fan_curve /sys/class/hwmon/*/name 2>/dev/null; then
    if [ "$MODE" = fresh ]; then
        warn "Fans are not calibrated yet."
        echo "     The RPM numbers shown come from the developer's laptop and will be"
        echo "     somewhat wrong on yours. Open the Fans tab and press"
        echo "     \"Calibrate fan RPM\" once (about two minutes) to measure your own."
    else
        warn "Fans still not calibrated - see the Fans tab, \"Calibrate fan RPM\""
    fi
fi

# --- record state for next time ---------------------------------------------
mkdir -p "$STATE_DIR"
{
    echo "version=$VERSION"
    echo "installed_at=$(date -Is)"
    # So the run after the reboot below can tell it is finishing an install
    # rather than starting one.
    echo "pending_reboot=$PENDING_REBOOT"
    printf '%s' "$CAP_STATE"
} > "$STATE_FILE"
say "Install state recorded (next run will detect this as an update)"

restart_running_app

# Ship the uninstaller next to everything else so it is findable later.
install -m 755 "$SCRIPT_DIR/uninstall.sh" "$HOME/.local/bin/rogcontrol-uninstall.sh" 2>/dev/null \
    && say "Uninstaller available: ~/.local/bin/rogcontrol-uninstall.sh"

# --- confirm the tray ---------------------------------------------------------
# When startup is enabled, the tray was scheduled in the services step above.
# Check it rather than assuming success, with the same reasoning as the
# enforcer check: a tray that fails to launch (no Qt tray support in
# the session, e.g. a desktop with no such extension) is silent everywhere
# except a status check like this one.
if [ "$START_ON_BOOT" != 1 ]; then
    say "Tray startup is off or could not be configured; check Start on boot in Quick Access"
elif [ -z "${WAYLAND_DISPLAY:-}${DISPLAY:-}" ]; then
    say "No graphical session here - the tray starts at your next login"
elif systemctl --user is-active --quiet rogcontrol-tray.service 2>/dev/null; then
    say "Tray running - look for the icon in your status area"
elif [ "$(systemctl --user is-active rogcontrol-tray.service 2>/dev/null || true)" = activating ]; then
    say "Tray startup is in progress"
else
    warn "The tray did not stay running. Try it by hand to see why:"
    warn "  ~/.local/bin/rogcontrol-tray"
    warn "Or check:  systemctl --user status rogcontrol-tray.service"
fi

# The library above is necessary but not sufficient, and which half is
# missing depends on the desktop rather than the distro -- so this is asked
# of the session, and reads the same on Bazzite and on CachyOS.
case "$DESKTOP" in
gnome)
    # GNOME Shell has no StatusNotifierItem support of its own. Without the
    # extension the tray process starts, stays running, and shows nothing --
    # which looks exactly like the app being broken, and is the one failure
    # here that a status check cannot see.
    # Any extension that owns the watcher name works, not only AppIndicator.
    setup_event item tray-host "Tray icon host" checking ""
    tray_host=0
    { gdbus call --session --dest org.freedesktop.DBus --object-path /org/freedesktop/DBus \
        --method org.freedesktop.DBus.NameHasOwner org.kde.StatusNotifierWatcher \
        || busctl --user call org.freedesktop.DBus /org/freedesktop/DBus org.freedesktop.DBus \
            NameHasOwner s org.kde.StatusNotifierWatcher; } 2>/dev/null | grep -q true && tray_host=1
    gnome-extensions list 2>/dev/null | grep -qi appindicator && tray_host=1
    tray_uuid=""
    if [ "$tray_host" = 1 ]; then
        setup_event item tray-host "Tray icon host" present "Watcher or extension detected; provider not identified"
        say "Tray icon host present - the tray icon can show"
    elif [ -t 0 ]; then
        step "Choose tray icon extension"
        echo "  1) AppIndicator and KStatusNotifierItem Support"
        echo "  2) Status Tray"
        echo "  3) None — skip; everything works, only the tray icon is missing"
        setup_event prompt tray "Tray extension: 1) AppIndicator 2) Status Tray 3) None [default 3]"
        read -rp "  Choose [1/2/3, default 3]: " TRAY_CHOICE || TRAY_CHOICE=""
        case "${TRAY_CHOICE:-3}" in
            1) tray_uuid=appindicatorsupport@rgcjonas.gmail.com ;;
            2) tray_uuid=status-tray@keithvassallo.com ;;
        esac
    fi
    if [ -n "$tray_uuid" ]; then
        setup_event item tray-host "Tray icon host" working "Waiting for GNOME extension approval"
        echo "  Accept the GNOME Shell dialog to install the extension."
        # The shell answers 'successful' only after the user accepts its dialog.
        if gdbus call --session --dest org.gnome.Shell.Extensions \
            --object-path /org/gnome/Shell/Extensions \
            --method org.gnome.Shell.Extensions.InstallRemoteExtension "$tray_uuid" 2>/dev/null \
            | grep -q successful; then
            setup_event item tray-host "Tray icon host" installed "GNOME confirmed installation; login may be required"
            say "Tray extension installed - you may need to log out and back in"
        else
            setup_event item tray-host "Tray icon host" warning "Extension installation not confirmed"
            warn "GNOME needs an extension before any tray icon can appear:"
            warn "  'AppIndicator and KStatusNotifierItem Support'"
            if [ "$ATOMIC" = 1 ]; then
                warn "  Bazzite ships it - enable it in the Extensions app."
            else
                warn "  Install it from extensions.gnome.org, or your distro's"
                warn "  gnome-shell-extension-appindicator package, then log back in."
            fi
            warn "Everything else works without it; only the icon is missing."
        fi
    elif [ "$tray_host" = 0 ]; then
        setup_event item tray-host "Tray icon host" warning "No tray extension selected"
        warn "No tray icon extension - only the tray icon is missing; add one from extensions.gnome.org"
    fi
    # Replace only ROG Control's menu layout; keep the host's click preferences.
    python3 "$LIBDIR/status_tray_compat.py" \
        || warn "Native tray layout could not be installed; standard menu kept"
    ;;
kde)
    setup_event item tray-host "Tray icon host" present "KDE Plasma native support"
    say "KDE Plasma shows tray icons natively - no extension needed"
    ;;
esac

echo
if [ "$PENDING_REBOOT" = 1 ]; then
    setup_event reboot 1
    echo "Almost done - one reboot to go."
    echo
    echo "  Everything is installed: the helper, the services, your settings,"
    echo "  the menu entry. The only thing missing is the Qt libraries that"
    echo "  were layered a moment ago, and rpm-ostree cannot make those live"
    echo "  in a running system - they arrive with the next boot."
    echo
    echo "    1. Reboot"
    echo "    2. Run ./install.sh again from this same folder"
    echo
    echo "  The second run keeps every setting, skips everything already done,"
    echo "  and will not ask you anything again. Background services follow your"
    echo "  Start on boot setting in Quick Access."
else
    echo "Done."
    echo "  Launch from the app grid ('ROG Control'), or just: rogcontrol"
    if [ "$START_ON_BOOT" = 1 ]; then
        echo "  The tray starts at login; the window opens from it."
    else
        echo "  Background startup is off or needs attention; see Start on boot in Quick Access."
    fi
    echo "  Services:  systemctl --user status rogcontrol-enforcer.service"
    echo "             systemctl --user status rogcontrol-tray.service"
fi
echo
echo "  Optional keyboard shortcuts (bind in your desktop settings):"
echo "    ~/.local/bin/rogcontrol-cycle-profile.py"
echo "    ~/.local/bin/rogcontrol-cycle-kbdlight.py"
echo "    ~/.local/bin/rogcontrol-adjust-kbdbrightness.py up|down"
echo "    ~/.local/bin/rogcontrol-adjust-kbdspeed.py up|down"
echo "    rogcontrol --show   (bring the window up)"
echo "    rogcontrol --hide   (put it away without quitting)"
