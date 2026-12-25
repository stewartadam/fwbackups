# Copyright (C) 2026 Stewart Adam
# This file is part of fwbackups.

# fwbackups is free software; you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 2 of the License, or
# (at your option) any later version.

# fwbackups is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.

# You should have received a copy of the GNU General Public License
# along with fwbackups; if not, write to the Free Software
# Foundation, Inc., 51 Franklin St, Fifth Floor, Boston, MA  02110-1301  USA
"""
Saves the disk layout, for recreating the partitions if a disk has to be replaced.

lsblk gets it from the kernel and udev, so unlike fdisk it doesn't need root
permissions. Inside Flatpak, both run on the host.
"""
import json
import os
import re
import subprocess

import fwbackups
from fwbackups.i18n import _

from . import const as constants

# Everything lsblk knows that helps to recreate partitions and volumes. Sizes are in
# bytes, but START is in sectors of 512 bytes, whatever the sector size of the disk.
JSON_COLUMNS = ['NAME', 'KNAME', 'TYPE', 'SIZE', 'START', 'MODEL', 'SERIAL', 'LOG-SEC', 'PHY-SEC',
                'PTTYPE', 'PTUUID', 'PARTTYPE', 'PARTTYPENAME', 'PARTLABEL', 'PARTUUID', 'PARTFLAGS',
                'FSTYPE', 'FSVER', 'LABEL', 'UUID', 'MOUNTPOINTS']
TEXT_COLUMNS = ['NAME', 'SIZE', 'TYPE', 'START', 'PARTTYPENAME', 'FSTYPE', 'LABEL', 'UUID', 'MOUNTPOINTS']
# Used if lsblk doesn't have the column
REPLACEMENT_COLUMNS = {'MOUNTPOINTS': 'MOUNTPOINT'}  # util-linux older than 2.37


def _run(script, environment):
    """Runs a shell script. Returns what it printed, and the first line of its
    errors or None."""
    try:
        sub = fwbackups.executeSub(script, env=environment, shell=True, stdoutfd=subprocess.PIPE)
        stdout, stderr = sub.communicate()
    except (OSError, UnicodeError) as error:
        return '', str(error)
    # One line is enough: fdisk repeats the same error for each disk
    errors = stderr.strip().splitlines()
    return stdout, errors[0] if errors else None


def _lsblk(options, columns, environment):
    """Runs lsblk with those of the columns that it has. Returns the same as _run()."""
    columns = list(columns)
    while True:
        # A fixed language for the error below, in an encoding that keeps labels readable
        output, error = _run('LC_ALL=C.UTF-8 lsblk %s -o %s' % (options, ','.join(columns)), environment)
        # Older versions of lsblk also print the columns that follow the unknown one
        unknown = re.search(r'unknown column: ([^,\s]+)', error or '')
        if not unknown or unknown.group(1) not in columns:
            return output, error
        position = columns.index(unknown.group(1))
        replacement = REPLACEMENT_COLUMNS.get(unknown.group(1))
        columns[position:position + 1] = [replacement] if replacement else []


def _addStarts(devices):
    """Adds where partitions start, which lsblk before util-linux 2.38 can't tell"""
    for device in devices:
        if 'start' not in device:
            try:
                with open('/sys/class/block/%s/start' % device['kname']) as fh:
                    device['start'] = int(fh.read())
            except (OSError, ValueError):  # not a partition
                device['start'] = None
        _addStarts(device.get('children', []))


def _lsblkJson(environment):
    output, error = _lsblk('--json --bytes', JSON_COLUMNS, environment)
    try:
        layout = json.loads(output)
    except ValueError:
        return '', error
    if not layout['blockdevices']:
        return '', error
    _addStarts(layout['blockdevices'])
    return json.dumps(layout, indent=2, ensure_ascii=False) + '\n', error


def save(folder, environment=None):
    """Writes the disk layout to files in folder: from lsblk and, for root, also
    from fdisk. Returns the paths of those that could be written, and a list of the
    reasons why others could not."""
    outputs = {
        'Disk Information (lsblk).json': _lsblkJson(environment),
        'Disk Information (lsblk).txt': _lsblk('', TEXT_COLUMNS, environment),
    }
    if constants.UID == 0:
        # Usually in one of the sbin folders, which cron leaves out of PATH
        outputs['Disk Information (fdisk).txt'] = _run('PATH="$PATH:/usr/sbin:/sbin" fdisk -l', environment)
    paths = []
    problems = []
    for name, (output, error) in outputs.items():
        # Not the exit status: fdisk's is 0 even if it could not read any disk
        if not output.strip():
            problems.append('%s: %s' % (name, error or _('no disks were found')))
            continue
        path = os.path.join(folder, name)
        try:
            with open(path, 'w', encoding='utf-8', opener=lambda name, flags: os.open(name, flags, 0o600)) as fh:
                fh.write(output)
        except (OSError, UnicodeError) as error:
            problems.append('%s: %s' % (name, error))
            continue
        paths.append(path)
    return paths, problems
