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
Finds out which files in the Flatpak are the ones of the host.

Most folders have the same contents inside and outside of the Flatpak. But some,
such as /etc, /tmp or the data of other Flatpak apps, are hidden or replaced by
others, depending on the permissions of the Flatpak. Reading or writing there
would seem to work, but with the wrong files.
"""
import functools
import os
import subprocess

import fwbackups
from fwbackups import const as constants
from fwbackups import diagnostics
from fwbackups.i18n import _

# Where the Flatpak finds the /etc and /usr of the host
HOST_FOLDER = '/run/host'
MOUNTINFO = '/proc/self/mountinfo'


class HidingError(OSError):
    """Raised for a path that isn't the one of the host"""


def readableOnHost(paths):
    """Returns a list that says for each path if the host can read it"""
    script = 'for path; do if [ -r "$path" ]; then echo yes; else echo no; fi; done'
    return [line == 'yes' for line in _askHost(script, paths)]


def _askHost(script, paths):
    """Runs a shell script on the host with the paths as arguments, and returns
    the lines that it printed: one for each path"""
    sub = fwbackups.executeSub(['sh', '-c', script, 'sh', *paths], stdoutfd=subprocess.PIPE)
    output, errors = sub.communicate()
    lines = output.splitlines()
    if len(lines) != len(paths):
        raise OSError(_('Could not check which files the Flatpak can access: %s') % errors.strip())
    return lines


class HostFiles:
    """Compares the files in the Flatpak to the ones of the host. Outside of a
    Flatpak, all files are the ones of the host.

    A folder can only differ from the one of the host where something is mounted
    on it. So it is enough to compare the mount points."""

    def __init__(self):
        self.mounts = {}  # mount point: True, False or None, see _state()
        if constants.IS_FLATPAK:
            with open(MOUNTINFO, encoding='utf-8', errors='surrogateescape') as fh:
                self.mounts = dict.fromkeys(diagnostics.mount_points(fh.read()), 'unknown')
        # Backups and restores ask for each file
        self._realFolder = functools.lru_cache(maxsize=1024)(os.path.realpath)
        self._folderState = functools.lru_cache(maxsize=1024)(self._state)

    def _compare(self, mount):
        """Returns True if the mount point is the same file or folder on the
        host, False if it is another one, or None if the host doesn't have it"""
        path = mount.removeprefix(HOST_FOLDER) or '/'
        identity = _askHost('for path; do stat -c "%d %i" -- "$path" 2>/dev/null || echo; done', [path])[0]
        if not identity:
            return None
        try:
            info = os.lstat(mount)
        except OSError:
            return False
        return identity == '%i %i' % (info.st_dev, info.st_ino)

    def _state(self, path):
        """Returns what _compare() says about the mount that path is in"""
        if path in self.mounts:
            if self.mounts[path] == 'unknown':
                self.mounts[path] = self._compare(path)
            return self.mounts[path]
        parent = os.path.dirname(path)
        return False if parent == path else self._folderState(parent)

    def state(self, path, followLinks=False):
        """Returns True if path is on the host too, False if the host has other
        files there, or None if the host doesn't have the folder that it is in.
        The path doesn't have to exist."""
        if not self.mounts:
            return True
        path = os.path.abspath(path)
        if followLinks:
            path = os.path.realpath(path)
        else:
            path = os.path.join(self._realFolder(os.path.dirname(path)), os.path.basename(path))
        return self._state(path)

    def find(self, path):
        """Returns where the file or folder path of the host is in the Flatpak,
        or None if it can't be accessed"""
        for place in [path, HOST_FOLDER + os.path.abspath(path)]:
            if self.state(place) and os.path.lexists(place):
                return place
        return None

    def hasSharedFolders(self, path):
        """Returns True if there are folders of the host inside of path, even if
        path itself isn't one. That is so for /, which most backups are restored to."""
        prefix = os.path.realpath(path).rstrip('/') + '/'
        return any(self._state(mount) for mount in list(self.mounts)
                   if mount.startswith(prefix) and mount != prefix and not mount.startswith(HOST_FOLDER + '/'))

    def checkRead(self, path, followLinks=False):
        """Raises a HidingError if the host has other files at path"""
        if self.state(path, followLinks and os.path.islink(path)) is False:
            raise HidingError(_('The Flatpak has no access to this file or folder of your computer.'))

    def isInstalledApps(self, path):
        """Returns True if path is the folder that Flatpak installs the apps of
        the user in, hidden from this Flatpak. It has no data of the user: the
        apps can be installed again."""
        apps = os.path.realpath(os.path.expanduser('~/.local/share/flatpak'))
        return self.state(apps) is False and os.path.realpath(path) == apps

    def checkWrite(self, path):
        """Raises a HidingError if writing to path doesn't reach the host"""
        if self.state(path) is not True:
            raise HidingError(_('The Flatpak has no access to this file or folder of your computer.'))
