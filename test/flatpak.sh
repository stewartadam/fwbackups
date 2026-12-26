#!/bin/sh
# Backs up, restores and opens the window inside the installed Flatpak of fwbackups,
# where tar and rsync run on the host. See CONTRIBUTING.md for how to build and install it.
#
# Everything is written to a temporary folder in the home folder, because the
# sandbox has a /tmp of its own.
set -eu

app=com.diffingo.fwbackups
tests=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d "$HOME/fwbackups-test-XXXXXX")
trap 'rm -rf "$work"' EXIT

# Use the installed fwbackups and not the one in this repository
sandboxPython() {
    dbus-run-session -- flatpak run --env=TMPDIR="$work" --env=HOME="$work" --env=PYTHONSAFEPATH=1 \
        --env=PYTHONDONTWRITEBYTECODE=1 --command=python3 "$app" "$@"
}

echo '== A scheduled backup, with the command from the crontab'
mkdir "$work/documents" "$work/backups"
echo content > "$work/documents/file"
command=$(sandboxPython - <<'PYTHON'
import os

from fwbackups import config
from fwbackups import const as constants

assert constants.IS_FLATPAK
config._setupConf()
conf = config.BackupSetConf(os.path.join(constants.SETLOC, "my 'docs'.conf"), create=True)
home = os.environ['HOME']
conf.save([home + '/documents'], {**conf.getOptions(), 'Destination': home + '/backups', 'PkgListsToFile': 0, 'DiskInfoToFile': 1},
          {'Custom': False, 'Entry': '0 0 * * *'})
print(conf.getCronLineText()[5])
PYTHON
)
echo "$command"
# cron sets hardly any variables. Without XDG_RUNTIME_DIR, Flatpak's runtime folder has
# another path on the host, so temporary files such as the disk information can't be there.
env -i HOME="$work" PATH=/usr/bin:/bin FLATPAK_USER_DIR="${FLATPAK_USER_DIR:-$HOME/.local/share/flatpak}" sh -c "$command"
tar xOf "$work/backups/Backup-my 'docs'-"*.tar "${work#/}/documents/file" | grep -x content
# lsblk runs on the host, without root permissions
tar xOf "$work/backups/Backup-my 'docs'-"*.tar --wildcards '*/Disk Information (lsblk).json' | grep '"kname"'
tar xOf "$work/backups/Backup-my 'docs'-"*.tar --wildcards '*/Disk Information (lsblk).txt' | tee /dev/stderr | grep -q MOUNTPOINT

echo '== A scheduled backup to a server'
cat > "$work/server.py" <<'PYTHON'
import os
import socket
import sys
import threading
import time

import paramiko

sys.path.insert(0, sys.argv[1])
import test_ssh_folder

listener = socket.create_server(('127.0.0.1', 0))
threading.Thread(target=test_ssh_folder.serve, args=(listener, paramiko.ECDSAKey.generate()), daemon=True).start()
port = os.path.join(os.environ['HOME'], 'port')
with open(port + '.new', 'w') as fh:
    fh.write(str(listener.getsockname()[1]))
os.rename(port + '.new', port)
while os.path.exists(port):  # until the temporary folder is removed
    time.sleep(0.2)
PYTHON
sandboxPython "$work/server.py" "$tests" &
tries=0
until [ -e "$work/port" ]; do
    tries=$((tries + 1))
    [ "$tries" -le 60 ] || { echo 'The server did not start'; exit 1; }
    sleep 1
done
mkdir "$work/server"
command=$(sandboxPython - <<'PYTHON'
import base64
import os

from fwbackups import config
from fwbackups import const as constants

home = os.environ['HOME']
with open(home + '/port') as fh:
    port = int(fh.read())
conf = config.BackupSetConf(os.path.join(constants.SETLOC, 'server.conf'), create=True)
# With the folder that the archive is made in, which has to be left out
conf.save([home + '/documents', home + '/.var/app/com.diffingo.fwbackups/cache/tmp'],
          {**conf.getOptions(), 'Engine': 'tar.gz', 'PkgListsToFile': 0, 'BackupHidden': 1, 'DestinationType': 'remote (ssh)',
           'RemoteHost': '127.0.0.1', 'RemotePort': port, 'RemoteUsername': 'user',
           'RemotePassword': base64.b64encode(b'secret').decode('ascii'), 'RemoteFolder': home + '/server'},
          {'Custom': False, 'Entry': '0 0 * * *'})
print(conf.getCronLineText()[5])
PYTHON
)
env -i HOME="$work" PATH=/usr/bin:/bin FLATPAK_USER_DIR="${FLATPAK_USER_DIR:-$HOME/.local/share/flatpak}" sh -c "$command"
tar xzOf "$work/server/Backup-server-"*.tar.gz "${work#/}/documents/file" | grep -x content
tar tzf "$work/server/Backup-server-"*.tar.gz > "$work/names"
grep "/cache/tmp/" "$work/names"
if grep com.diffingo.fwbackups- "$work/names"; then
    echo 'The backup includes temporary files of fwbackups'
    exit 1
fi

echo '== The window'
# On a display and a session bus of its own, so it is never one that is already open
timeout 120 env -u WAYLAND_DISPLAY xvfb-run -a dbus-run-session -- sh -eu -s "$app" "$work" <<'SH'
flatpak run --env=HOME="$2" "$1" -v > "$2/output" 2>&1 < /dev/null &
fail() {
    echo "$1"
    cat "$2/output"
    exit 1
}
# GTK also makes a hidden window of the same name, but without a class
visible() {
    id=$(xwininfo -root -tree | sed -n 's/^ *\(0x[0-9a-f]*\) "fwbackups": ("fwbackups" .*/\1/p')
    [ -n "$id" ] && xwininfo -id "$id" | grep 'Map State: IsViewable'
}
tries=0
until visible; do
    tries=$((tries + 1))
    [ "$tries" -le 60 ] || fail 'The window did not open' "$2"
    kill -0 $! 2> /dev/null || fail 'fwbackups ended without opening its window' "$2"
    sleep 1
done
gapplication action "$1" quit1
wait $! || fail 'fwbackups did not close properly' "$2"
# An error in a part of the window doesn't keep the rest from opening
if grep -E 'Traceback|CRITICAL' "$2/output"; then
    fail 'fwbackups had errors' "$2"
fi
SH

echo '== The tests of backups and restores'
# The other tests replace programs that run on the host, or need rsync in the sandbox
cd "$tests"
sandboxPython -m pytest -c ../pyproject.toml -o pythonpath= -p no:cacheprovider -n auto \
    test_flatpak.py test_roundtrip.py test_restore.py test_user_commands.py test_subfolders.py test_exclusions.py \
    test_ssh_restore.py test_ssh_folder.py test_ssh_config.py
