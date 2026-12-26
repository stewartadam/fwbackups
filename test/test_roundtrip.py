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
Tests that a backup can be restored to exactly what was backed up, with every
engine, on this computer and over SSH. Also tests that a restore which can't
finish says so, and that no restore changes the backup it reads.

Needs tar and rsync. The SSH server runs inside the test, on a free local port.
Everything is written to a temporary folder.
"""
import dataclasses
import os
import shutil
import socket
import stat
import tempfile
import unittest
from unittest import mock

import ssh_server

from fwbackups import config, fwlogger
from fwbackups import const as constants
from fwbackups.operations import backup, restore
from fwbackups.operations.restore import (
    tarfile,  # it can read zstd on all versions of Python
)

OLD = 1000000000  # 2001-09-09

# Everything in the folder that is backed up. The names are ones that a shell, tar
# or rsync could trip over. A mode for a file or folder, a target for a link.
CONTENTS = {
    'plain': 0o644, 'private': 0o600, 'script': 0o755, 'shared': 0o666, 'read only': 0o444, '.hidden': 0o640,
    'it\'s "quoted"': 0o644, '$HOME `date` $(date)': 0o644, 'back\\slash': 0o644, '*': 0o644, '-n': 0o644,
    ' spaces ': 0o644, 'äöü 日本語 Ελλ 🎄': 0o644, 'new\nline': 0o644,
    'empty folder': 0o777, 'folder': 0o750, 'folder/.hidden folder': 0o700, 'folder/.hidden folder/file': 0o644,
    'locked': 0o500, 'locked/file': 0o400,
    'relative link': 'folder/.hidden folder/file', 'folder link': 'folder', 'folder/up': '../plain',
    'absolute link': '/etc', 'broken link': 'missing/file'}
FOLDERS = ['empty folder', 'folder', 'folder/.hidden folder', 'locked']


def setUpModule():
    global server
    server = ssh_server.Server()


def tearDownModule():
    server.close()


def removeTree(path):
    """Removes a folder, even if there are read-only folders in it"""
    for folder, _folders, _files in os.walk(path):
        os.chmod(folder, 0o700)
    shutil.rmtree(path)


def describe(path):
    """Returns all that has to survive a backup of a file, folder or link"""
    info = os.lstat(path)
    if stat.S_ISLNK(info.st_mode):
        return 'link', os.readlink(path)
    details = oct(stat.S_IMODE(info.st_mode)), info.st_mtime
    if stat.S_ISDIR(info.st_mode):
        return 'folder', *details
    with open(path, 'rb') as fh:
        return 'file', *details, fh.read()


def snapshot(path):
    """Describes a file, or a folder and everything in it, by relative path"""
    return {'.': describe(path)} | {
        os.path.relpath(os.path.join(parent, name), path): describe(os.path.join(parent, name))
        for parent, folders, files in os.walk(path) for name in folders + files}


class RoundTripTestCase(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp()
        self.addCleanup(removeTree, self.work)
        # The path itself also has to get through the shell
        self.source = os.path.join(self.work, 'my "$HOME" & Bob\'s – 文')
        self.backups = os.path.join(self.work, 'backups')
        self.destination = os.path.join(self.work, 'restored')
        os.mkdir(self.source)
        os.mkdir(self.backups)
        for name, value in CONTENTS.items():
            path = os.path.join(self.source, name)
            if isinstance(value, str):
                os.symlink(value, path)
            elif name in FOLDERS:
                os.mkdir(path)
            else:
                with open(path, 'wb') as fh:
                    fh.write(name.encode('utf-8') + bytes(range(256)))
        # The last ones first, so that setting these doesn't change a folder again
        for name, mode in reversed([('.', 0o711), *CONTENTS.items()]):
            if not isinstance(mode, str):
                os.utime(os.path.join(self.source, name), (OLD + len(name), OLD + len(name)))
                os.chmod(os.path.join(self.source, name), mode)
        self.errors = []
        logger = fwlogger.getLogger()
        handler = fwlogger.CallbackHandler(self.onLog)
        logger.addHandler(handler)
        self.addCleanup(logger.removeHandler, handler)

    def onLog(self, record):
        if record.levelname in ('WARNING', 'ERROR'):
            self.errors.append(record.getMessage())

    def login(self):
        return {'remoteHost': '127.0.0.1', 'remotePort': server.port,
                'remoteUsername': 'user', 'remotePassword': 'secret'}

    def restore(self, **options):
        """Runs a restore and returns whether it says that it succeeded"""
        settings = config.RestoreSettings(destination=self.destination, **options)
        return restore.RestoreOperation(settings).start()


class LocalTests(RoundTripTestCase):
    remote = False

    def backup(self, engine, **options):
        """Backs up the source and returns the path of the backup"""
        path = os.path.join(constants.SETLOC, 'docs.conf')
        if os.path.exists(path):
            os.remove(path)
        conf = config.BackupSetConf(path, create=True)
        place = {'destination': self.backups}
        if self.remote:
            place = {'destinationType': 'remote (ssh)', 'remoteFolder': self.backups, **self.login()}
        conf.save([self.source], dataclasses.replace(conf.getOptions(), engine=engine, pkgListsToFile=False, **place, **options),
                  config.SetTimes())
        operation = backup.SetBackupOperation(path)
        self.assertTrue(operation.start(), self.errors)
        self.assertEqual(os.listdir(self.backups), [os.path.basename(operation.dest)])
        return os.path.join(self.backups, os.path.basename(operation.dest))

    def restoreSet(self, path):
        """Restores a backup like the window does for a set"""
        if self.remote:
            return self.restore(sourceType=config.SourceType.SET, remoteSource=path, **self.login(),
                                source=os.path.join(self.destination, os.path.basename(path)))
        return self.restore(sourceType=config.SourceType.SET, source=path)

    def assertRoundTrip(self, engine):
        expected = snapshot(self.source)
        self.assertEqual(sorted(expected), sorted(['.', *CONTENTS]))
        path = self.backup(engine)
        self.assertEqual(snapshot(self.source), expected, 'the backup changed the source')
        before = snapshot(path)
        # The second restore finds the files of the first one in its place, some of
        # them read-only
        for attempt in ['first', 'second']:
            with self.subTest(attempt=attempt):
                self.assertTrue(self.restoreSet(path), self.errors)
                self.assertEqual(snapshot(self.destination + self.source), expected)
                self.assertEqual(snapshot(path), before, 'the restore changed the backup')
                # Nothing else is left there, such as a downloaded archive
                self.assertEqual(os.listdir(self.destination), [self.work.split(os.sep)[1]])
        self.assertEqual(self.errors, [])

    def assertListsAreOnlyRestoredToOtherFolders(self, engine):
        lists = os.path.join(self.destination, backup.LISTS_FOLDER)
        path = self.backup(engine, diskInfoToFile=True)
        realpath = os.path.realpath
        # A stand-in for /, which the tests must not write to
        with mock.patch.object(os.path, 'realpath', lambda path, **options: '/' if path == self.destination else realpath(path, **options)):
            self.assertTrue(self.restoreSet(path), self.errors)
        self.assertFalse(os.path.exists(lists))
        self.assertTrue(os.path.exists(self.destination + self.source))
        self.assertTrue(self.restoreSet(path), self.errors)
        self.assertIn('Disk Information (lsblk).txt', os.listdir(lists))

    def test_lists_in_a_folder(self):
        self.assertListsAreOnlyRestoredToOtherFolders('rsync')

    def test_lists_in_an_archive(self):
        self.assertListsAreOnlyRestoredToOtherFolders('tar.gz')

    def test_rsync(self):
        self.assertRoundTrip('rsync')

    def test_tar(self):
        self.assertRoundTrip('tar')

    def test_tar_gz(self):
        self.assertRoundTrip('tar.gz')

    def test_tar_bz2(self):
        self.assertRoundTrip('tar.bz2')

    def test_tar_zst(self):
        self.assertRoundTrip('tar.zst')


class SSHTests(LocalTests):
    remote = True


class FailedRestoreTests(RoundTripTestCase):
    """A restore that can't finish. Each backup has to be left as it was."""

    def assertFails(self, path, **options):
        before = snapshot(path)
        self.errors.clear()
        self.assertFalse(self.restore(**options))
        self.assertTrue(self.errors)
        self.assertEqual(snapshot(path), before)

    def makeArchive(self, engine):
        path = os.path.join(self.backups, 'backup.' + engine)
        with tarfile.open(path, 'w:' + engine[4:]) as fh:
            fh.add(self.source, 'docs')
        return path

    def remoteArchive(self, path):
        return {'sourceType': config.SourceType.REMOTE_ARCHIVE, 'remoteSource': path, **self.login(),
                'source': os.path.join(self.destination, os.path.basename(path))}

    def test_truncated_archive(self):
        with open(os.path.join(self.source, 'big'), 'wb') as fh:
            fh.write(os.urandom(100000))  # doesn't compress, so it is most of the archive
        for engine in ['tar', 'tar.gz', 'tar.bz2', 'tar.zst']:
            path = self.makeArchive(engine)
            os.truncate(path, os.path.getsize(path) // 2)
            for options in [{'sourceType': config.SourceType.SET, 'source': path}, {'sourceType': config.SourceType.LOCAL_ARCHIVE, 'source': path},
                            self.remoteArchive(path)]:
                with self.subTest(engine=engine, sourceType=options['sourceType']):
                    self.assertFails(path, **options)

    def test_not_an_archive(self):
        path = os.path.join(self.backups, 'backup.tar.gz')
        for content in [b'', b'not an archive']:
            with open(path, 'wb') as fh:
                fh.write(content)
            for options in [{'sourceType': config.SourceType.LOCAL_ARCHIVE, 'source': path}, self.remoteArchive(path)]:
                with self.subTest(content=content, sourceType=options['sourceType']):
                    self.assertFails(path, **options)

    def test_missing_source(self):
        missing = os.path.join(self.backups, 'missing')
        for options in [{'sourceType': config.SourceType.SET, 'source': missing}, {'sourceType': config.SourceType.LOCAL_ARCHIVE, 'source': missing},
                        {'sourceType': config.SourceType.LOCAL_FOLDER, 'source': missing}, self.remoteArchive(missing),
                        {**self.remoteArchive(missing), 'sourceType': config.SourceType.REMOTE_FOLDER}]:
            with self.subTest(sourceType=options['sourceType']):
                self.assertFails(self.backups, **options)
                self.assertEqual(os.listdir(self.destination) if os.path.exists(self.destination) else [], [])

    def loseConnection(self, name):
        """Makes the server drop the connection when the file name is opened"""
        def onOpen(fileServer, path):
            if os.fsdecode(os.path.basename(path)) == name:
                fileServer.channel.get_connection().abort()

        return mock.patch.object(ssh_server.FileServer, 'onOpen', onOpen)

    def test_lost_connection(self):
        archive = self.makeArchive('tar')
        for name, path, options in [
                ('plain', self.source, {**self.remoteArchive(self.source), 'sourceType': config.SourceType.REMOTE_FOLDER}),
                ('backup.tar', archive, self.remoteArchive(archive))]:
            with self.subTest(sourceType=options['sourceType']):
                with self.loseConnection(name):
                    self.assertFails(path, **options)
                self.assertIn('Could not receive file from server', ''.join(self.errors))

    def test_server_cannot_be_reached(self):
        with socket.create_server(('127.0.0.1', 0)) as unused:
            port = unused.getsockname()[1]
        path = self.makeArchive('tar')
        self.assertFails(path, **{**self.remoteArchive(path), 'remotePort': port})
