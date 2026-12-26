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
A SSH server for the tests, on a free local port. It runs in this process and
serves the real filesystem.
"""
import asyncio
import inspect
import os
import stat
import threading
from typing import ClassVar

import asyncssh


class FileServer(asyncssh.SFTPServer):
    """Set the attributes here to change what the server does. All paths are
    bytes."""
    refused = ()  # attributes that can't be set: permissions, mtime
    onOpen = None  # called with the path of each file before it is opened
    unsafeNames: ClassVar = {}  # names to add to the list of files, by folder
    forbidden = ()  # names of files that can't be opened

    async def scandir(self, path):
        for name in self.unsafeNames.get(path, []):
            info = os.lstat(os.path.join(path, name))
            yield asyncssh.SFTPName(name, attrs=asyncssh.SFTPAttrs(permissions=info.st_mode, size=info.st_size))
        async for entry in super().scandir(path):
            yield entry

    def open(self, path, pflags, attrs):
        if os.path.basename(path) in self.forbidden:
            raise asyncssh.SFTPPermissionDenied('Permission denied')
        # root may write to read-only files, but most servers aren't used as root
        if pflags & asyncssh.FXF_WRITE and os.path.exists(path) and not os.stat(path).st_mode & stat.S_IWUSR:
            raise asyncssh.SFTPPermissionDenied('Permission denied')
        if self.onOpen:
            self.onOpen(path)
        return super().open(path, pflags, attrs)

    def remove(self, path):
        if not os.stat(os.path.dirname(path)).st_mode & stat.S_IWUSR:
            raise asyncssh.SFTPPermissionDenied('Permission denied')
        super().remove(path)

    def setstat(self, path, attrs):
        if any(getattr(attrs, name) is not None for name in self.refused):
            raise asyncssh.SFTPOpUnsupported('Operation unsupported')
        super().setstat(path, attrs)


class Login(asyncssh.SSHServer):
    def __init__(self, username, password, key):
        self.username = username
        self.password = password
        self.key = key

    def begin_auth(self, username):
        return True

    def password_auth_supported(self):
        return True

    def validate_password(self, username, password):
        return (username, password) == (self.username, self.password)

    def public_key_auth_supported(self):
        return self.key is not None

    def validate_public_key(self, username, key):
        return username == self.username and key == self.key.convert_to_public()


class Server:
    """Lets in the user with the password or private key, and nobody else.
    `jumps' counts the connections made through this server to another one."""

    def __init__(self, username='user', password='secret', key=None):
        self.jumps = 0
        self.hostKey = asyncssh.generate_private_key('ssh-ed25519')
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()

        class JumpLogin(Login):
            def connection_requested(login, host, port, originHost, originPort):
                self.jumps += 1
                return True

        self.acceptor = self._run(asyncssh.listen(
            '127.0.0.1', 0, server_factory=lambda: JumpLogin(username, password, key),
            server_host_keys=[self.hostKey], sftp_factory=FileServer))
        self.port = self.acceptor.get_port()

    def _run(self, awaitable):
        async def run():
            result = awaitable
            while inspect.isawaitable(result):
                result = await result
            return result
        return asyncio.run_coroutine_threadsafe(run(), self.loop).result()

    def knownHost(self, key=None):
        """Returns the line for this server in a known_hosts file"""
        key = (key or self.hostKey).export_public_key().decode('ascii')
        return '[127.0.0.1]:%i %s' % (self.port, key)

    def close(self):
        def close():
            self.acceptor.close()
            self.loop.stop()

        # asyncio objects may only be used in the thread of their loop
        self.loop.call_soon_threadsafe(close)
