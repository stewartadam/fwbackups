#!/bin/sh
# Backs up and restores inside the installed Flatpak of fwbackups, where tar and
# rsync run on the host. See CONTRIBUTING.md for how to build and install it.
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
# cron sets hardly any variables
env -i HOME="$work" PATH=/usr/bin:/bin FLATPAK_USER_DIR="${FLATPAK_USER_DIR:-$HOME/.local/share/flatpak}" sh -c "$command"
tar xOf "$work/backups/Backup-my 'docs'-"*.tar "${work#/}/documents/file" | grep -x content
# lsblk runs on the host, without root permissions
tar xOf "$work/backups/Backup-my 'docs'-"*.tar --wildcards '*/Disk Information (lsblk).json' | grep '"kname"'
tar xOf "$work/backups/Backup-my 'docs'-"*.tar --wildcards '*/Disk Information (lsblk).txt' | tee /dev/stderr | grep -q MOUNTPOINT

echo '== The tests of backups and restores'
# The other tests replace programs that run on the host, or need rsync in the sandbox
cd "$tests"
sandboxPython -m pytest -c ../pyproject.toml -o pythonpath= -p no:cacheprovider -n auto \
    test_flatpak.py test_roundtrip.py test_restore.py test_user_commands.py test_subfolders.py test_exclusions.py
