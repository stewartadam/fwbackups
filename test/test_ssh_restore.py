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
Tests that restoring a folder from a remote host brings back permissions, dates
and symbolic links, and doesn't stop at the first error.

The SSH server runs inside the test, on a free local port.
"""
import io
import logging
import os
import shutil
import socket
import stat
import tarfile
import tempfile
import threading
import unittest
from typing import ClassVar
from unittest import mock

import paramiko

from fwbackups import config, fwlogger
from fwbackups.operations import restore

OLD = 1000000000  # 2001-09-09

# The server logs each connection that fwbackups closes as an error
logging.getLogger('paramiko').addHandler(logging.NullHandler())


class SSHServer(paramiko.ServerInterface):
    """Lets anyone in"""

    def check_auth_password(self, username, password):
        return paramiko.AUTH_SUCCESSFUL

    def get_allowed_auths(self, username):
        return 'password'

    def check_channel_request(self, kind, chanid):
        return paramiko.OPEN_SUCCEEDED


class FileServer(paramiko.SFTPServerInterface):
    """Serves the real filesystem, read-only"""
    onOpen = None  # called with the path of each file before it is sent
    unsafeNames: ClassVar = {}  # names to add to the list of files, by folder

    def list_folder(self, path):
        return [paramiko.SFTPAttributes.from_stat(os.lstat(os.path.join(path, name)), name)
                for name in self.unsafeNames.get(path, []) + os.listdir(path)]

    def _stat(self, function, path):
        try:
            return paramiko.SFTPAttributes.from_stat(function(path))
        except OSError as error:
            return paramiko.SFTPServer.convert_errno(error.errno)

    def stat(self, path):
        return self._stat(os.stat, path)

    def lstat(self, path):
        return self._stat(os.lstat, path)

    def readlink(self, path):
        return os.readlink(path)

    def open(self, path, flags, attr):
        if os.path.basename(path) == 'forbidden':
            return paramiko.SFTP_PERMISSION_DENIED
        if self.onOpen:
            self.onOpen(path)
        handle = paramiko.SFTPHandle(flags)
        handle.readfile = open(path, 'rb')
        handle.stat = lambda: self.stat(path)
        return handle


def serve(listener, key):
    while True:
        try:
            connection = listener.accept()[0]
        except OSError:  # closed
            return
        transport = paramiko.Transport(connection)
        transport.add_server_key(key)
        transport.set_subsystem_handler('sftp', paramiko.SFTPServer, FileServer)
        # With an event, it neither waits for the client nor raises its errors here
        transport.start_server(threading.Event(), SSHServer())


def setUpModule():
    global listener
    listener = socket.create_server(('127.0.0.1', 0))
    threading.Thread(target=serve, args=(listener, paramiko.ECDSAKey.generate()), daemon=True).start()


def tearDownModule():
    listener.close()


def removeTree(path):
    """Removes a folder, even if there are read-only folders in it"""
    for folder, _folders, _files in os.walk(path):
        os.chmod(folder, 0o700)
    shutil.rmtree(path)


class SSHRestoreTests(unittest.TestCase):
    # Each file and folder in the backup, with its permissions
    MODES: ClassVar = {
        'home/docs/plain': 0o644, 'home/docs/script': 0o750, 'home/docs/sub/secret': 0o400,
        'home/docs/sub': 0o500, 'home/docs': 0o700, 'home': 0o711}

    def setUp(self):
        self.work = tempfile.mkdtemp()
        self.addCleanup(removeTree, self.work)
        self.remote = os.path.join(self.work, 'remote')
        self.destination = os.path.join(self.work, 'restored')
        os.makedirs(os.path.join(self.remote, 'home', 'docs', 'sub'))
        os.mkdir(self.destination, 0o755)
        for name, mode in self.MODES.items():
            path = os.path.join(self.remote, name)
            if not os.path.isdir(path):
                with open(path, 'w') as fh:
                    fh.write(name)
            os.utime(path, (OLD, OLD))
            os.chmod(path, mode)
        os.chmod(self.remote, 0o500)
        self.messages = []
        logger = fwlogger.getLogger()
        logger.connect(self.onLog)
        self.addCleanup(logger.unconnect, self.onLog)

    def onLog(self, severity, message):
        if severity in ('WARNING', 'ERROR'):
            self.messages.append((severity, message))

    def prepare(self, **changes):
        """Saves the settings of a restore and returns the operation for it"""
        path = os.path.join(self.work, 'restore.conf')
        options = {
            'SourceType': 'remote folder (SSH)', 'Source': '', 'Destination': self.destination,
            'RemoteHost': '127.0.0.1', 'RemotePort': listener.getsockname()[1], 'RemoteUsername': 'user',
            'RemotePassword': 'c2VjcmV0', 'RemoteSource': self.remote}
        config.RestoreConf(path, create=True).save({**options, **changes})
        return restore.RestoreOperation(path)

    def restore(self):
        """Runs a restore and returns whether it says that it succeeded"""
        return self.prepare().start()

    def assertRestored(self, permissions=True, dates=True):
        for name, mode in self.MODES.items():
            with self.subTest(name=name):
                info = os.stat(os.path.join(self.destination, name))
                if permissions:
                    self.assertEqual(oct(stat.S_IMODE(info.st_mode)), oct(mode))
                if dates:
                    self.assertEqual(info.st_mtime, OLD)

    def test_permissions_and_dates_are_restored(self):
        self.assertTrue(self.restore(), self.messages)
        self.assertRestored()
        # The folder that the user chose isn't part of the backup
        self.assertEqual(stat.S_IMODE(os.stat(self.destination).st_mode), 0o755)

        # A second restore has to replace what is read-only by now
        secret = os.path.join(self.destination, 'home/docs/sub/secret')
        os.chmod(secret, 0o600)
        with open(secret, 'w') as fh:
            fh.write('changed')
        os.chmod(secret, 0o400)
        self.assertTrue(self.restore(), self.messages)
        self.assertRestored()
        with open(secret) as fh:
            self.assertEqual(fh.read(), 'home/docs/sub/secret')
        self.assertEqual(self.messages, [])

    def test_unsupported_attributes_are_only_a_warning(self):
        # What the destination does support is still restored
        for function, supported in [('os.chmod', {'permissions': False}), ('os.utime', {'dates': False})]:
            with self.subTest(function):
                self.messages.clear()
                operation = self.prepare()  # saving the settings uses chmod too
                with mock.patch(function, side_effect=PermissionError(1, 'Operation not permitted')):
                    self.assertTrue(operation.start(), self.messages)
                self.assertRestored(**supported)
                self.assertEqual([severity for severity, message in self.messages], ['WARNING'])
                self.assertIn('Could not restore the permissions or date of 6 files or folders', self.messages[0][1])

    def test_links_are_restored_as_links(self):
        docs = os.path.join(self.remote, 'home', 'docs')
        links = {'folder': 'sub', 'file': 'plain', 'absolute': '/etc', 'broken': 'missing'}
        for name, target in links.items():
            os.symlink(target, os.path.join(docs, name))
        os.utime(docs, (OLD, OLD))
        # The second restore has to replace the links of the first one
        for attempt in ['first', 'second']:
            with self.subTest(attempt=attempt):
                self.assertTrue(self.restore(), self.messages)
                self.assertRestored()
                for name, target in links.items():
                    self.assertEqual(os.readlink(os.path.join(self.destination, 'home', 'docs', name)), target)
        self.assertEqual(self.messages, [])

    def test_links_in_the_destination_are_not_followed(self):
        # Such as from an older backup, in which these were links
        outside = os.path.join(self.work, 'outside')
        os.mkdir(outside, 0o755)
        victim = os.path.join(outside, 'victim')
        with open(victim, 'w') as fh:
            fh.write('original')
        docs = os.path.join(self.destination, 'home', 'docs')
        os.makedirs(docs)
        os.symlink(victim, os.path.join(docs, 'plain'))
        os.symlink(os.path.join(outside, 'new'), os.path.join(docs, 'script'))  # broken
        os.symlink(outside, os.path.join(docs, 'sub'))
        self.assertTrue(self.restore(), self.messages)
        self.assertRestored()
        for name in ['plain', 'script', 'sub']:
            self.assertFalse(os.path.islink(os.path.join(docs, name)), name)
        self.assertEqual(os.listdir(outside), ['victim'])
        self.assertEqual(stat.S_IMODE(os.stat(outside).st_mode), 0o755)
        with open(victim) as fh:
            self.assertEqual(fh.read(), 'original')
        self.assertEqual(self.messages, [])

    def test_folder_linked_to_another_drive_is_replaced(self):
        # Even if the link was made on purpose, nothing on the drive may change
        shm = '/dev/shm'
        if not os.access(shm, os.W_OK) or os.stat(shm).st_dev == os.stat(self.work).st_dev:
            self.skipTest('needs a second filesystem at %s' % shm)
        drive = tempfile.mkdtemp(prefix='fwbackups-test-', dir=shm)
        self.addCleanup(shutil.rmtree, drive)
        os.chmod(drive, 0o755)
        for name in ['plain', 'only-on-drive']:
            with open(os.path.join(drive, name), 'w') as fh:
                fh.write('old')
        docs = os.path.join(self.destination, 'home', 'docs')
        os.mkdir(os.path.dirname(docs))
        os.symlink(drive, docs)
        self.assertTrue(self.restore(), self.messages)
        self.assertRestored()
        self.assertFalse(os.path.islink(docs))
        self.assertEqual(sorted(os.listdir(docs)), ['plain', 'script', 'sub'])
        self.assertEqual(sorted(os.listdir(drive)), ['only-on-drive', 'plain'])
        with open(os.path.join(drive, 'plain')) as fh:
            self.assertEqual(fh.read(), 'old')
        self.assertEqual(stat.S_IMODE(os.stat(drive).st_mode), 0o755)

    def test_names_from_the_server_cannot_leave_the_destination(self):
        absolute = os.path.join(self.work, 'absolute')
        docs = os.path.join(self.remote, 'home', 'docs')
        names = {self.remote: ['../escaped', '../folder', 'home/docs/plain'], docs: ['../../../escaped', absolute]}
        os.mkdir(os.path.join(self.work, 'folder'))
        for name in ['escaped', 'folder/file', 'absolute']:
            with open(os.path.join(self.work, name), 'w') as fh:
                fh.write('from the server')
        # Restore to a folder of its own: only there would the names lead to new files
        self.destination = os.path.join(self.work, 'user', 'restored')
        os.makedirs(self.destination)
        with mock.patch.object(FileServer, 'unsafeNames', names):
            self.assertFalse(self.restore())
        self.assertRestored()
        self.assertEqual(os.listdir(os.path.join(self.work, 'user')), ['restored'])
        self.assertEqual(os.listdir(self.destination), ['home'])
        self.assertEqual(sorted(os.listdir(os.path.join(self.destination, 'home'))), ['docs'])
        self.assertEqual([severity for severity, message in self.messages], ['ERROR'])
        for folder, unsafe in names.items():
            for name in unsafe:
                self.assertIn("`%s' for folder `%s'" % (name, folder), self.messages[0][1])

    def test_rest_is_restored_after_errors(self):
        docs = os.path.join(self.remote, 'home', 'docs')
        for folder in [os.path.join(self.remote, 'home'), docs]:
            with open(os.path.join(folder, 'forbidden'), 'w'):
                pass
        os.symlink('plain', os.path.join(docs, 'link'))
        with mock.patch('os.symlink', side_effect=PermissionError(1, 'Operation not permitted')):  # like on FAT
            self.assertFalse(self.restore())
        for name in self.MODES:
            self.assertTrue(os.path.exists(os.path.join(self.destination, name)), name)
        self.assertEqual([severity for severity, message in self.messages], ['ERROR'])
        for name in ['home/forbidden', 'home/docs/forbidden', 'home/docs/link']:
            self.assertIn(os.path.join(self.remote, name) + ' --> ', self.messages[0][1])

    def recordAccess(self):
        """Returns a dictionary that gets the permissions of all that is in the
        destination, from just before the content of each file arrives"""
        access = {}

        def record(source):
            name = os.path.relpath(source, self.remote)
            access[name] = {
                os.path.relpath(path, self.destination): stat.S_IMODE(os.stat(path).st_mode)
                for parent, folders, files in os.walk(self.destination)
                for path in [os.path.join(parent, child) for child in folders + files]}

        patch = mock.patch.object(FileServer, 'onOpen', staticmethod(record))
        patch.start()
        self.addCleanup(patch.stop)
        return access

    def test_files_are_private_during_the_restore(self):
        access = self.recordAccess()
        self.assertTrue(self.restore(), self.messages)
        for name in ['home/docs/plain', 'home/docs/script', 'home/docs/sub/secret']:
            with self.subTest(name=name):
                self.assertEqual(oct(access[name][name]), oct(0o600))
                for folder in ['home', 'home/docs']:
                    self.assertEqual(oct(access[name][folder]), oct(0o700))
        self.assertRestored()

    def test_existing_files_get_no_extra_access_during_the_restore(self):
        for name in ['home', 'home/docs', 'home/docs/sub']:
            os.mkdir(os.path.join(self.destination, name))
            os.chmod(os.path.join(self.destination, name), 0o755)
        for name in ['home/docs/plain', 'home/docs/sub/secret']:
            path = os.path.join(self.destination, name)
            with open(path, 'w'):
                pass
            os.chmod(path, 0o644)
        access = self.recordAccess()
        self.assertTrue(self.restore(), self.messages)
        # Whoever could use these before and can afterwards isn't disturbed
        self.assertEqual(oct(access['home/docs/plain']['home']), oct(0o711))
        self.assertEqual(oct(access['home/docs/plain']['home/docs/plain']), oct(0o644))
        self.assertEqual(oct(access['home/docs/sub/secret']['home/docs/sub']), oct(0o700))
        self.assertEqual(oct(access['home/docs/sub/secret']['home/docs/sub/secret']), oct(0o600))
        self.assertRestored()

    def test_failed_download_stays_private(self):
        forbidden = os.path.join(self.remote, 'home', 'forbidden')
        with open(forbidden, 'w'):
            pass
        os.chmod(forbidden, 0o644)
        self.assertFalse(self.restore())
        self.assertEqual(oct(stat.S_IMODE(os.stat(os.path.join(self.destination, 'home', 'forbidden')).st_mode)), oct(0o600))

    def test_archive_is_private(self):
        archive = os.path.join(self.remote, 'home', 'backup.tar')
        with tarfile.open(archive, 'w') as fh:
            fh.add(os.path.join(self.remote, 'home', 'docs'), 'docs')
        os.chmod(archive, 0o644)
        local = os.path.join(self.destination, 'backup.tar')
        operation = self.prepare(SourceType='remote archive (SSH)', Source=local, RemoteSource=archive)
        modes = []
        extract = restore.ArchiveFile.open

        def recordingOpen(path, *args):
            modes.append(oct(stat.S_IMODE(os.stat(path).st_mode)))
            return extract(path, *args)

        with mock.patch.object(restore.ArchiveFile, 'open', recordingOpen):
            self.assertTrue(operation.start(), self.messages)
        self.assertEqual(modes, [oct(0o600)])
        self.assertEqual(os.listdir(self.destination), ['docs'])

    def cancel(self, operation, when):
        """Runs the restore and cancels it at the first check for that at which
        when() is true"""
        ifCancel = operation.ifCancel

        def cancelLater():
            if when() and not operation.toCancel:
                operation.cancelOperation()
            ifCancel()

        with mock.patch.object(operation, 'ifCancel', cancelLater):
            self.assertRaises(SystemExit, operation.start)
        self.assertEqual(self.messages, [])

    def test_cancel_a_folder(self):
        secret = os.path.join(self.destination, 'home', 'docs')
        self.cancel(self.prepare(), lambda: os.path.isdir(secret))
        self.assertEqual(os.listdir(secret), [])

    def test_cancel_a_download(self):
        """Neither a file that is cut off nor the archive is left behind"""
        archive = os.path.join(self.work, 'backup.tar')
        with tarfile.open(archive, 'w') as fh:
            for name in ['a', 'b']:
                member = tarfile.TarInfo(name)
                member.size = 1000000
                fh.addfile(member, io.BytesIO(bytes(member.size)))
        local = os.path.join(self.destination, 'backup.tar')
        for when, left in [
                (lambda: os.path.exists(local) and os.path.getsize(local) > 0, []),
                (lambda: os.path.exists(os.path.join(self.destination, 'a')), ['a'])]:
            with self.subTest(left=left):
                self.cancel(self.prepare(SourceType='remote archive (SSH)', Source=local, RemoteSource=archive), when)
                self.assertEqual(os.listdir(self.destination), left)
                self.assertTrue(os.path.exists(archive))
