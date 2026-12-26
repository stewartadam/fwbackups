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
import time

from fwbackups import sftp, sshclient
from fwbackups.config import DestinationType

# A connection that wasn't used for this many seconds isn't used again: servers and
# routers can drop it without telling us, and then the next step would wait for long
MAX_IDLE = 30


def fromOptions(options, removePath=None):
    """Returns the destination in the options of a set or a one-time backup.
    removePath is only needed to delete something, see LocalDestination."""
    if options.destinationType == DestinationType.REMOTE:
        return RemoteDestination(options, options.remoteFolder)
    return LocalDestination(options.destination, removePath)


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

    def close(self):
        """There is nothing to close"""

    def listNames(self):
        return os.listdir(self.folder)

    def exists(self, name):
        return os.path.exists(self.path(name))

    def isFolder(self, name):
        return os.path.isdir(self.path(name))

    def remove(self, name):
        """Deletes a backup, which can be a file or a folder"""
        self._removePath(self.path(name))

    def replace(self, name, newName):
        """Renames a backup. If there is another one called newName, it is deleted."""
        if name == newName:
            return
        if os.path.isdir(self.path(newName)):
            self.remove(newName)
        os.replace(self.path(name), self.path(newName))


class RemoteDestination:
    """A folder with backups on an SSH server. A restore also uses it for the path
    of a single backup, which can be a file."""
    remote = True

    def __init__(self, options, folder):
        """options has the settings to connect, such as remoteHost"""
        self.options = options
        self.folder = folder
        self._connected = None  # the RemoteFolder of the open connection
        self._lastUsed = 0

    def path(self, name):
        return os.path.join(self.folder, name)

    @contextlib.contextmanager
    def connect(self, timeout=120):
        """Connects to the server: with destination.connect() as folder. The
        connection stays open for the next time, until close() is called. After an
        error it is closed, because it may be the cause."""
        if self._connected and (self._connected.client.isClosed or time.monotonic() - self._lastUsed > MAX_IDLE):
            self.close()
        if not self._connected:
            client, sftpClient = sftp.connect(self.options.remoteHost, self.options.remoteUsername,
                                              self.options.remotePassword, self.options.remotePort, timeout=timeout)
            self._connected = RemoteFolder(self, client, sftpClient)
        try:
            yield self._connected
        except BaseException:
            self.close()
            raise
        self._lastUsed = time.monotonic()

    def close(self):
        """Closes the connection, if there is one"""
        folder, self._connected = self._connected, None
        if folder:
            for connection in (folder.sftpClient, folder.client):
                # Nothing is lost if this fails: every step has checked its own work
                with contextlib.suppress(OSError, sshclient.SSHError):
                    connection.close()


class RemoteFolder:
    """The folder of a RemoteDestination while there is a connection. Has the same
    functions as a LocalDestination."""

    def __init__(self, destination, client, sftpClient):
        self.path = destination.path
        self.folder = destination.folder
        self.client = client
        self.sftpClient = sftpClient

    def isFolder(self, name=None):
        """Returns whether the folder, or the backup called name in it, is there,
        and not a file or a link"""
        return sftp.isFolder(self.sftpClient, self.path(name) if name else self.folder)

    def listNames(self):
        return self.sftpClient.listdir(self.folder)

    def exists(self, name):
        return sftp.exists(self.sftpClient, self.path(name))

    def remove(self, name):
        sftp.remove(self.sftpClient, self.path(name))

    def replace(self, name, newName):
        if name == newName:
            return
        if self.exists(newName):
            self.remove(newName)
        self.sftpClient.rename(self.path(name), self.path(newName))
