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
Where backups are kept: a folder on this computer or on an SSH server. Both have the
same functions, so an operation doesn't have to know which one it is.
"""
import contextlib
import os

from fwbackups import sftp


def fromOptions(options, removePath=None):
    """Returns the destination in the options of a set or a one-time backup.
    removePath is only needed to delete something, see LocalDestination."""
    if options['DestinationType'] == 'remote (ssh)':
        return RemoteDestination(options, options['RemoteFolder'])
    return LocalDestination(options['Destination'], removePath)


class LocalDestination:
    """A folder with backups on this computer"""
    remote = False

    def __init__(self, folder, removePath=None):
        """removePath is called to delete a file or folder"""
        self.folder = folder
        self._removePath = removePath

    def path(self, name):
        return os.path.join(self.folder, name)

    @contextlib.contextmanager
    def connect(self, timeout=None):
        """The functions below need this: with destination.connect() as folder"""
        yield self

    def listNames(self):
        return os.listdir(self.folder)

    def exists(self, name):
        return os.path.exists(self.path(name))

    def remove(self, name):
        """Deletes a backup, which can be a file or a folder"""
        self._removePath(self.path(name))

    def replace(self, name, newName):
        """Renames a backup. If there is one called newName, it is deleted."""
        if os.path.isdir(self.path(newName)):
            self.remove(newName)
        os.replace(self.path(name), self.path(newName))


class RemoteDestination:
    """A folder with backups on an SSH server. A restore also uses it for the path
    of a single backup, which can be a file."""
    remote = True

    def __init__(self, options, folder):
        """options are those to connect, such as RemoteHost"""
        self.options = options
        self.folder = folder

    def path(self, name):
        return os.path.join(self.folder, name)

    @contextlib.contextmanager
    def connect(self, timeout=120):
        """Connects to the server: with destination.connect() as folder"""
        client, sftpClient = sftp.connect(self.options['RemoteHost'], self.options['RemoteUsername'],
                                          self.options['RemotePassword'], self.options['RemotePort'], timeout=timeout)
        try:
            yield RemoteFolder(self, client, sftpClient)
        finally:
            sftpClient.close()
            client.close()


class RemoteFolder:
    """The folder of a RemoteDestination while there is a connection. Has the same
    functions as a LocalDestination."""

    def __init__(self, destination, client, sftpClient):
        self.path = destination.path
        self.folder = destination.folder
        self.client = client
        self.sftpClient = sftpClient

    def isFolder(self):
        """Returns whether the folder is there, and not a file or a link"""
        return sftp.isFolder(self.sftpClient, self.folder)

    def listNames(self):
        return self.sftpClient.listdir(self.folder)

    def exists(self, name):
        return sftp.exists(self.sftpClient, self.path(name))

    def remove(self, name):
        sftp.remove(self.sftpClient, self.path(name))

    def replace(self, name, newName):
        if self.exists(newName):
            self.remove(newName)
        self.sftpClient.rename(self.path(name), self.path(newName))
