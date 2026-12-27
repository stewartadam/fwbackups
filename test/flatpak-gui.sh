#!/bin/sh
# Runs the installed Flatpak through the real desktop and file chooser.
# Only run this as a disposable Linux user, e.g. the CI runner.
set -eu

if [ "${FWBACKUPS_GUI_TEST_DISPOSABLE_USER:-}" != 1 ]; then
    echo 'Run this test only in a disposable Linux account/VM; set FWBACKUPS_GUI_TEST_DISPOSABLE_USER=1.' >&2
    exit 1
fi

tests=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d "$HOME/fwbackups-gui-XXXXXX")
setname=GUI-smoke-$(basename "$work")
# Saving a set exercises the real host crontab. Refuse any pre-existing jobs.
if crontab -l > "$work/crontab.before" 2>/dev/null; then
    had_crontab=1
else
    had_crontab=0
fi
if grep -Ev '^[[:space:]]*(#|$)' "$work/crontab.before" | grep -q .; then
    echo 'Refusing to run: this account already has cron jobs.' >&2
    rm -rf "$work"
    exit 1
fi

cleanup() {
    # Remove only the test-generated entry. Do not erase any unrelated jobs.
    if crontab -l > "$work/crontab.after" 2>/dev/null; then
        if grep -Fq "$setname" "$work/crontab.after"; then
            grep -Fv "$setname" "$work/crontab.after" > "$work/crontab.clean" || true
            if [ "$had_crontab" = 0 ] && ! grep -Ev '^[[:space:]]*(#|$)' "$work/crontab.clean" | grep -q .; then
                crontab -r
            else
                crontab "$work/crontab.clean"
            fi
        fi
    fi
    rm -rf "$work"
}
trap cleanup EXIT

# Give the desktop portal its own config and the application a separate HOME.
mkdir -p "$work/config/xdg-desktop-portal" "$work/gui-home"
printf '[preferred]\ndefault=gtk\n' > "$work/config/xdg-desktop-portal/portals.conf"
export XDG_CONFIG_HOME="$work/config"
export LANG=C.UTF-8 LANGUAGE= XDG_CURRENT_DESKTOP=Openbox XDG_SESSION_TYPE=x11
export GDK_BACKEND=x11 GSK_RENDERER=cairo GTK_A11Y=atspi NO_AT_BRIDGE=0
unset WAYLAND_DISPLAY
# The Flatpak user installation remains the one that CI just built.
export FLATPAK_USER_DIR="${FLATPAK_USER_DIR:-$HOME/.local/share/flatpak}"

timeout 240 xvfb-run -a -s '-screen 0 1280x900x24' dbus-run-session -- sh -eu -s "$tests" "$work" "$setname" <<'SESSION'
work=$2
wm=
gtk_portal=
portal=
cleanup_session() {
    for pid in "$portal" "$gtk_portal" "$wm"; do
        [ -z "$pid" ] || kill "$pid" 2>/dev/null || true
    done
}
trap cleanup_session EXIT
openbox > "$work/openbox.log" 2>&1 &
wm=$!
dbus-update-activation-environment DISPLAY XDG_CURRENT_DESKTOP XDG_SESSION_TYPE GDK_BACKEND
gsettings set org.gnome.desktop.interface toolkit-accessibility true
# Run the actual GTK backend on this X display and private D-Bus, not the
# desktop session (if any) that happens to be present on the machine.
${GTK_PORTAL_PATH:-/usr/libexec/xdg-desktop-portal-gtk} > "$work/portal-gtk.log" 2>&1 &
gtk_portal=$!
${DESKTOP_PORTAL_PATH:-/usr/libexec/xdg-desktop-portal} > "$work/portal.log" 2>&1 &
portal=$!
# Use the distro Python: it has the packaged accessibility bindings.
if ! /usr/bin/python3 "$1/flatpak_gui.py" "$work" "$3"; then
    for name in app portal portal-gtk openbox; do
        log="$work/$name.log"
        [ ! -f "$log" ] || { echo "== $log"; cat "$log"; }
    done
    exit 1
fi
SESSION
