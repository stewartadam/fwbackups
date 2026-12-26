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
first=
cleanUp() {
    # Let the backup that is still held finish, or it would write to the folder again
    rm -f "$work/hold"
    [ -z "$first" ] || wait "$first" || true
    rm -rf "$work"
}
trap cleanUp EXIT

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

from fwbackups import config, scheduling
from fwbackups import const as constants

assert constants.IS_FLATPAK
config._setupConf()
conf = config.BackupSetConf(os.path.join(constants.SETLOC, "my 'docs'.conf"), create=True)
home = os.environ['HOME']
conf.save([home + '/documents'], {**conf.getOptions(), 'Destination': home + '/backups', 'PkgListsToFile': 0, 'DiskInfoToFile': 1},
          {'Custom': False, 'Entry': '0 0 * * *'})
print(scheduling._cron_line(conf.getSetName(), conf.get('Times', 'Entry')).command)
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
import asyncio
import os
import sys
import time

sys.path.insert(0, sys.argv[1])
import ssh_server

home = os.environ['HOME']


class FileServer(ssh_server.FileServer):
    async def open(self, path, pflags, attrs):
        """Holds the upload of the backup of the set `first' while the file `hold' exists"""
        folder, name = os.path.split(os.fsdecode(path))
        if folder == home + '/server' and '-first-' in name and os.path.exists(home + '/hold'):
            open(home + '/uploading', 'w').close()
            while os.path.exists(home + '/hold'):
                await asyncio.sleep(0.1)  # other backups go on
        return super().open(path, pflags, attrs)


ssh_server.FileServer = FileServer
server = ssh_server.Server()
port = home + '/port'
with open(port + '.new', 'w') as fh:
    fh.write(str(server.port))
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
# Saves a set that backs up to the server, and runs it like cron does.
# Usage: backUpToServer name engine path...
backUpToServer() {
    command=$(sandboxPython - "$@" <<'PYTHON'
import base64
import os
import sys

from fwbackups import config, scheduling
from fwbackups import const as constants

name, engine, *paths = sys.argv[1:]
home = os.environ['HOME']
with open(home + '/port') as fh:
    port = int(fh.read())
conf = config.BackupSetConf(os.path.join(constants.SETLOC, name + '.conf'), create=True)
conf.save(paths,
          {**conf.getOptions(), 'Engine': engine, 'PkgListsToFile': 0, 'BackupHidden': 1, 'DestinationType': 'remote (ssh)',
           'RemoteHost': '127.0.0.1', 'RemotePort': port, 'RemoteUsername': 'user', 'Excludes': home + '/server',
           'RemotePassword': base64.b64encode(b'secret').decode('ascii'), 'RemoteFolder': home + '/server'},
          {'Custom': False, 'Entry': '0 0 * * *'})
print(scheduling._cron_line(conf.getSetName(), conf.get('Times', 'Entry')).command)
PYTHON
    )
    env -i HOME="$work" PATH=/usr/bin:/bin FLATPAK_USER_DIR="${FLATPAK_USER_DIR:-$HOME/.local/share/flatpak}" sh -c "$command"
}
# With the folder that the archive is made in, which has to be left out
cache=$work/.var/app/$app/cache/tmp
backUpToServer server tar.gz "$work/documents" "$cache"
tar xzOf "$work/server/Backup-server-"*.tar.gz "${work#/}/documents/file" | grep -x content
tar tzf "$work/server/Backup-server-"*.tar.gz > "$work/names"
grep "/cache/tmp/" "$work/names"
if grep com.diffingo.fwbackups- "$work/names"; then
    echo 'The backup includes temporary files of fwbackups'
    exit 1
fi

echo '== A backup of the home folder during another backup to a server'
# The server holds the upload of the first one until the others are done. Until then,
# its archive is in the home folder.
touch "$work/hold"
backUpToServer first tar.gz "$work/documents" &
first=$!
tries=0
until [ -e "$work/uploading" ]; do
    tries=$((tries + 1))
    [ "$tries" -le 60 ] || { echo 'The first backup did not reach the server'; exit 1; }
    sleep 1
done
for engine in tar.gz rsync; do
    backUpToServer "home-$engine" "$engine" "$work" || { echo "The $engine backup failed or is not complete"; exit 1; }
done
find "$cache" -name 'Incomplete-Backup-first-*' | grep . || { echo 'The archive of the first backup is not in the home folder'; exit 1; }
# Only complete backups have names that start with Backup-
tar tzf "$work/server/Backup-home-tar.gz-"*.tar.gz > "$work/names-tar.gz"
(cd "$work/server/Backup-home-rsync-"* && find .) > "$work/names-rsync"
for engine in tar.gz rsync; do
    grep "${work#/}/documents/file$" "$work/names-$engine"
    grep -q "/cache/tmp" "$work/names-$engine"
    if grep 'Incomplete-Backup-first-' "$work/names-$engine"; then
        echo "The $engine backup includes the archive of the other backup"
        exit 1
    fi
done
rm "$work/hold"
wait "$first"
first=
tar xzOf "$work/server/Backup-first-"*.tar.gz "${work#/}/documents/file" | grep -x content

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
