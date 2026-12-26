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
The connection to a SSH server. asyncssh does the work, on an event loop in a
thread of its own. The functions here can be called from any other thread, and
return once the work is done.
"""
import asyncio
import collections
import concurrent.futures
import errno
import os
import threading
import weakref

import asyncssh

from fwbackups import OperationCancelled, sshconfig
from fwbackups.i18n import _


class SSHError(Exception):
    """Raised if a connection can't be made or was lost. What the server refuses
    to do with a file raises an OSError instead, like for a local file."""


class AuthenticationError(SSHError):
    """Raised if the server doesn't accept the user name, password or keys"""


# Like os.stat_result. A server doesn't have to send them all: others are None.
Attributes = collections.namedtuple('Attributes', 'st_mode st_size st_atime st_mtime')

_lock = threading.Lock()
_loop = None
_thread = None
_stopped = False
_connections = weakref.WeakSet()


def _getLoop():
    """Returns the event loop, and starts it if needed"""
    global _loop, _thread
    with _lock:
        if _stopped:
            raise SSHError(_('fwbackups is closing'))
        if _loop is None:
            _loop = asyncio.new_event_loop()
            _thread = threading.Thread(target=_loop.run_forever, name='SSH', daemon=True)
            _thread.start()
        return _loop


def shutdown():
    """Closes all connections and stops the thread, before fwbackups quits.
    What still uses a connection gets a SSHError."""
    global _stopped
    with _lock:
        _stopped = True
    if _loop is None:
        return

    async def stop():
        for connection in list(_connections):
            connection.abort()
        tasks = asyncio.all_tasks() - {asyncio.current_task()}
        if tasks:
            _done, pending = await asyncio.wait(tasks, timeout=1)
            for task in pending:  # such as one that is still connecting
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
        await asyncio.get_running_loop().shutdown_default_executor(1)

    asyncio.run_coroutine_threadsafe(stop(), _loop).result()
    _loop.call_soon_threadsafe(_loop.stop)
    _thread.join()


def _translate(error):
    """Returns the exception to raise for one from asyncssh"""
    reason = str(error)
    if isinstance(error, asyncssh.PermissionDenied):
        return AuthenticationError(reason)
    if isinstance(error, asyncssh.SFTPNoSuchFile):
        return FileNotFoundError(errno.ENOENT, reason)
    if isinstance(error, asyncssh.SFTPPermissionDenied):
        return PermissionError(errno.EACCES, reason)
    if isinstance(error, (asyncssh.SFTPNoConnection, asyncssh.SFTPConnectionLost)):
        return SSHError(reason)
    if isinstance(error, asyncssh.SFTPError):
        return OSError(reason)
    return SSHError(reason)


def _run(coroutine, checkCancel=None):
    """Runs the coroutine on the event loop and returns its result. While it
    runs, checkCancel is called in this thread, if there is one. If that raises an
    exception, such as OperationCancelled, the coroutine is cancelled."""
    try:
        loop = _getLoop()
    except SSHError:
        coroutine.close()
        raise
    future = asyncio.run_coroutine_threadsafe(coroutine, loop)
    try:
        while checkCancel is not None and not concurrent.futures.wait([future], 0.1).done:
            checkCancel()
        return future.result()
    except asyncssh.Error as error:
        raise _translate(error) from error
    except concurrent.futures.CancelledError as error:  # by shutdown()
        raise SSHError(_('fwbackups is closing')) from error
    except BaseException:  # such as Ctrl+C
        future.cancel()
        raise


class _HostKeyPolicy(asyncssh.SSHClient):
    """Accepts servers that aren't in known_hosts, but not one that has another
    key there. asyncssh asks for both."""

    def __init__(self, options):
        self.options = options
        self.changed = False

    def validate_host_public_key(self, host, addr, port, key):
        port = port if port != sshconfig.DEFAULT_PORT else None
        self.changed = bool(asyncssh.match_known_hosts(self.options.known_hosts, host, addr, port)[0])
        return not self.changed


class Client:
    """A connection to a server"""

    def __init__(self, connection):
        self._connection = connection

    @property
    def serverVersion(self):
        return self._connection.get_extra_info('server_version')

    @property
    def isClosed(self):
        """Whether the connection was closed or lost"""
        return self._connection.is_closed()

    def run(self, command, timeout):
        """Runs a command on the server and returns its output, as bytes"""
        return _run(self._connection.run(command, stdin=asyncssh.DEVNULL, encoding=None, timeout=timeout)).stdout

    def close(self):
        async def close():
            self._connection.close()
            try:
                await asyncio.wait_for(self._connection.wait_closed(), 5)
            except (OSError, asyncssh.Error):
                self._connection.abort()
        _run(close())


class SFTPClient:
    """The files on a server. The functions are named after those in the os
    module, and also raise an OSError if the server refuses something."""

    def __init__(self, sftp):
        self._sftp = sftp

    @staticmethod
    def _attributes(attributes):
        return Attributes(attributes.permissions, attributes.size, attributes.atime, attributes.mtime)

    def stat(self, path):
        return self._attributes(_run(self._sftp.stat(path)))

    def lstat(self, path):
        return self._attributes(_run(self._sftp.lstat(path)))

    def listdir(self, path):
        return [name for name in _run(self._sftp.listdir(path)) if name not in (os.curdir, os.pardir)]

    def listAttributes(self, path):
        """Returns a dictionary with the names in a folder and their Attributes, like
        from lstat(). That takes no more requests than listdir()."""
        return {entry.filename: self._attributes(entry.attrs) for entry in _run(self._sftp.readdir(path))
                if entry.filename not in (os.curdir, os.pardir)}

    def mkdir(self, path, mode=None):
        _run(self._sftp.mkdir(path, asyncssh.SFTPAttrs(permissions=mode)))

    def rmdir(self, path):
        _run(self._sftp.rmdir(path))

    def remove(self, path):
        _run(self._sftp.remove(path))

    def rename(self, old, new):
        _run(self._sftp.rename(old, new))

    def chmod(self, path, mode):
        _run(self._sftp.chmod(path, mode))

    def utime(self, path, times):
        _run(self._sftp.utime(path, times))

    def symlink(self, target, path):
        _run(self._sftp.symlink(target, path))

    def readlink(self, path):
        return _run(self._sftp.readlink(path))

    def create(self, path):
        """Creates an empty file, or empties an existing one"""
        async def create():
            async with self._sftp.open(path, 'wb'):
                pass
        _run(create())

    def put(self, src, dst):
        """Uploads the local file src to the path dst. Returns the attributes
        of the uploaded file. Raises an OSError if its size isn't right, or if
        dst is a folder: asyncssh would put the file into it."""
        async def put():
            if await self._sftp.isdir(dst):
                raise IsADirectoryError(errno.EISDIR, os.strerror(errno.EISDIR), dst)
            size = os.path.getsize(src)
            await self._sftp.put(src, dst, follow_symlinks=True)
            attributes = await self._sftp.stat(dst)
            if attributes.size is not None and attributes.size < size:
                raise OSError(_('Only %(a)s of %(b)s bytes arrived on the server') % {'a': attributes.size, 'b': size})
            return attributes
        return self._attributes(_run(put()))

    def get(self, src, dst, checkCancel=None):
        """Downloads the file src to the local path dst, which can't be a folder.
        checkCancel, if any, is called again and again, and can raise
        OperationCancelled to stop. dst is cut off then, but not written to anymore."""
        if os.path.isdir(dst):
            raise IsADirectoryError(errno.EISDIR, os.strerror(errno.EISDIR), dst)
        stopped = threading.Event()

        async def get():
            try:
                await self._sftp.get(src, dst, follow_symlinks=True)
            finally:
                stopped.set()

        try:
            _run(get(), checkCancel)
        except OperationCancelled:
            stopped.wait(10)
            raise

    def close(self):
        async def close():
            # Doesn't wait: the server may have stopped answering
            self._sftp.exit()
        _run(close())


def connect(host, username, password, port, timeout):
    """Connects to a server and returns its Client and SFTPClient. The user's
    ~/.ssh/config applies, see sshconfig.resolve()."""
    async def connect():
        connection = await asyncssh.connect(host, client_factory=lambda: policy, connect_timeout=timeout,
                                            login_timeout=timeout, **arguments)
        _connections.add(connection)
        try:
            # Names of files don't have to be UTF-8
            sftp = await asyncio.wait_for(connection.start_sftp_client(path_errors='surrogateescape'), timeout)
        except BaseException:
            connection.abort()
            raise
        return Client(connection), SFTPClient(sftp)

    policy = None
    try:
        options, arguments = sshconfig.resolve(host, username, password, port)
        policy = _HostKeyPolicy(options)
        return _run(connect())
    except (ValueError, SSHError) as error:  # ValueError: such as from known_hosts
        if policy and policy.changed:
            raise SSHError(_('The key of the server is not the one in your known_hosts file. Someone may be ' +
                             'pretending to be the server, or it was installed again.')) from error
        if isinstance(error, SSHError):
            raise
        raise SSHError(str(error)) from error
