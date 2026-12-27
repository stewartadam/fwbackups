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
Tests that folder backups to a remote host (the rsync engine over SSH) follow
the options of the set, and keep permissions and dates. Also tests that other
users of the server can't read a backup, including an archive.

Needs rsync, to compare exclusions with a local backup. The SSH server runs
inside the test, on a free local port. Everything is written to a temporary
folder.
"""
import dataclasses
import itertools
import os
import shutil
import stat
import tempfile
import threading
import unittest
from unittest import mock

import asyncssh
import ssh_server

import fwbackups
from fwbackups import config, fwlogger, sftp, sshclient
from fwbackups import const as constants
from fwbackups.operations import Result, backup, destination
from fwbackups.operations.backup import BackupStatus
from fwbackups.operations.restore import (
    tarfile,  # it can read zstd on all versions of Python
)

SCRATCH = tempfile.mkdtemp(prefix='fwbackups-test-')
OLD = 1000000000  # 2001-09-09


def setUpModule():
    global server
    server = ssh_server.Server()


def tearDownModule():
    server.close()
    # The read-only folders in it can't be emptied
    for folder, _folders, _files in os.walk(SCRATCH):
        os.chmod(folder, 0o700)
    shutil.rmtree(SCRATCH, ignore_errors=True)


def write(path, mode=0o644):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as fh:
        fh.write(path)
    os.chmod(path, mode)
    os.utime(path, (OLD, OLD))


def tree(folder):
    """Returns the paths of everything in folder, relative to it"""
    return sorted(os.path.relpath(os.path.join(parent, name), folder)
                  for parent, folders, files in os.walk(folder) for name in folders + files)


def needsHostFolder(folder):
    """Skips the test in the Flatpak, which has a folder of its own there. fwbackups refuses to use it."""
    return unittest.skipIf(constants.IS_FLATPAK, "needs the host's %s" % folder)


class SSHFolderTests(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp(dir=SCRATCH)
        self.source = os.path.join(self.work, 'home', 'docs')
        self.remote = os.path.join(self.work, 'remote')
        os.mkdir(self.remote)
        for name in ['a.png', 'c.txt', '.hidden', '.config/app', 'sub/a.png', 'sub/d.txt', 'sub/deep/e.txt', 'sub/.f']:
            write(os.path.join(self.source, name))
        os.symlink('sub', os.path.join(self.source, 'link'))

    def prepare(self, paths=None, **changes):
        """Returns the operation for a backup to the server"""
        options = config.SetOptions(
            destination='', destinationType='remote (ssh)', engine='rsync', oldToKeep=0, pkgListsToFile=False,
            remoteFolder=self.remote, remoteHost='127.0.0.1', remotePassword='secret', remotePort=server.port,
            remoteUsername='user', singleFilesystem=False)
        path = os.path.join(constants.SETLOC, 'docs.conf')
        if os.path.exists(path):
            os.remove(path)
        config.BackupSetConf(path, create=True).save(
            paths or [self.source], dataclasses.replace(options, **changes), config.SetTimes(entry='0 0 * 1 0'))
        return backup.SetBackupOperation(path)

    def backup(self, paths=None, expected=True, **changes):
        """Backs up to the server and returns the folder there which stands
        for the root folder of this computer"""
        operation = self.prepare(paths, **changes)
        messages = []
        handler = fwlogger.CallbackHandler(lambda record: messages.append((record.levelname, record.getMessage())))
        operation.logger.addHandler(handler)
        self.addCleanup(operation.logger.removeHandler, handler)
        self.assertEqual(bool(operation.start()), expected, messages)
        self.messages = messages
        return os.path.join(self.remote, os.path.basename(operation.dest))

    def uploaded(self, folder):
        return tree(folder + self.source)

    def rsync(self, *args):
        """Runs rsync, on the host if this is in the Flatpak"""
        status, _stdout, stderr = fwbackups.execute(['rsync', *args])
        self.assertEqual(status, 0, stderr)

    def test_connects_once(self):
        for engine in ('rsync', 'tar'):
            with self.subTest(engine=engine):
                old = os.path.join(self.remote, 'Backup-docs-2001-01-01_00-00')
                os.makedirs(old)
                with mock.patch.object(sftp, 'connect', wraps=sftp.connect) as connect:
                    self.backup(engine=engine)
                self.assertFalse(os.path.exists(old))
                connect.assert_called_once()

    def test_when_to_connect_again(self):
        place = destination.RemoteDestination(config.BackupOptions(
            remoteHost='127.0.0.1', remoteUsername='user', remotePassword='secret', remotePort=server.port), self.remote)
        self.addCleanup(place.close)

        def connected():
            with place.connect() as folder:
                folder.listNames()
                return folder

        first = connected()
        self.assertIs(connected(), first)
        first.client.close()  # as if the server did
        second = connected()
        self.assertIsNot(second, first)
        with mock.patch.object(destination, 'MAX_IDLE', -1):
            third = connected()
        self.assertIsNot(third, second)
        self.assertTrue(second.client.isClosed)
        with self.assertRaises(OSError), place.connect() as folder:
            folder.sftpClient.listdir('/missing')
        self.assertTrue(third.client.isClosed)
        fourth = connected()
        place.close()
        self.assertTrue(fourth.client.isClosed)

    def update(self, sent, unchanged, **options):
        """Runs an incremental backup, and checks which files it sends and how many it
        finds unchanged. Returns the same folder as backup()."""
        uploads = []
        put = sshclient.SFTPClient.put

        def record(client, src, dst):
            uploads.append(os.path.relpath(src, self.source))
            return put(client, src, dst)

        with mock.patch.object(sshclient.SFTPClient, 'put', record):
            folder = self.backup(incremental=True, **options)
        self.assertEqual(sorted(uploads), sorted(sent))
        self.assertIn(('INFO', '%i files were on the server already and have not changed' % unchanged), self.messages)
        self.assertEqual(os.listdir(self.remote), [os.path.basename(folder)])
        return folder

    def test_incremental_sends_only_changed_files(self):
        everything = [name for name in tree(self.source) if os.path.isfile(os.path.join(self.source, name)) and name != 'link']
        first = self.update(everything, 0)
        # As if it was from another day
        os.rename(first, os.path.join(self.remote, 'Backup-docs-2026-01-01_10-00'))
        folder = self.update([], len(everything))
        self.assertEqual(self.uploaded(folder), tree(self.source))

        write(os.path.join(self.source, 'new.txt'))
        with open(os.path.join(self.source, 'c.txt'), 'a') as fh:
            fh.write('longer')
        os.utime(os.path.join(self.source, 'c.txt'), (OLD, OLD))  # only the size is different
        os.utime(os.path.join(self.source, 'sub/d.txt'), (OLD, OLD + 1))
        os.chmod(os.path.join(self.source, 'a.png'), 0o600)
        folder = self.update(['c.txt', 'new.txt', 'sub/d.txt'], len(everything) - 2)
        for name in tree(self.source):
            with self.subTest(name=name):
                local, remote = (os.lstat(root + os.path.join(self.source, name)) for root in ('', folder))
                self.assertEqual(oct(remote.st_mode), oct(local.st_mode))
                self.assertEqual(remote.st_size, local.st_size)
                if name != 'link':
                    self.assertEqual(int(remote.st_mtime), int(local.st_mtime))

    def test_incremental_follows_what_was_deleted_or_replaced(self):
        for name in ['sub/old/file', 'sub/old/keep.bak', 'was-folder/file', 'was-file', 'was-link', 'keep.bak']:
            write(os.path.join(self.source, name))
        os.symlink('c.txt', os.path.join(self.source, 'gone-link'))
        os.symlink('missing', os.path.join(self.source, 'broken-link'))
        os.remove(os.path.join(self.source, 'was-link'))
        os.symlink('c.txt', os.path.join(self.source, 'was-link'))
        folder = self.backup(incremental=True)

        for name in ['a.png', 'gone-link', 'broken-link', 'was-link', 'was-file', '.hidden', 'keep.bak', 'link']:
            os.remove(os.path.join(self.source, name))
        for name in ['was-folder', 'sub/deep']:
            shutil.rmtree(os.path.join(self.source, name))
        write(os.path.join(self.source, 'was-folder'))
        write(os.path.join(self.source, 'was-link'))
        write(os.path.join(self.source, 'was-file', 'inside'))
        os.symlink('sub/old', os.path.join(self.source, 'link'))
        folder = self.backup(incremental=True, backupHidden=False, excludes=['*.bak'])
        self.assertEqual(os.listdir(self.remote), [os.path.basename(folder)])
        # Like with rsync, what is left out now stays as it was
        self.assertEqual(self.uploaded(folder), sorted([*tree(self.source), '.hidden', 'keep.bak']))
        self.assertEqual(os.readlink(folder + os.path.join(self.source, 'link')), 'sub/old')
        for name in ['was-link', 'was-folder']:
            self.assertFalse(os.path.islink(folder + os.path.join(self.source, name)))
        with open(folder + os.path.join(self.source, 'c.txt')) as fh:  # was-link pointed there
            self.assertEqual(fh.read(), os.path.join(self.source, 'c.txt'))

    def compareWithRsync(self, change, expected=True, **options):
        """Makes an incremental backup over SSH and a local one, calls change(), updates
        both with the options and checks that they are the same. Returns what is there."""
        shutil.rmtree(self.work)
        self.setUp()
        local = os.path.join(self.work, 'local')
        os.mkdir(local)
        for name in ['old/keep.bak', 'old/deep/keep.bak', 'old/deep/file', 'old/.hidden', 'old/empty/file']:
            write(os.path.join(self.source, name))
        places = [(self.remote, {}), (local, {'destinationType': 'local', 'destination': local})]
        for _place, where in places:
            self.backup(incremental=True, **where)
        change()
        found = [self.uploaded(os.path.join(place, os.path.basename(self.backup(incremental=True, expected=expected, **where, **options))))
                 for place, where in places]
        self.assertEqual(*found)
        return found[0]

    def test_incremental_matches_rsync(self):
        """The same changes give the same result as in a local incremental backup"""
        def delete():
            for name in ['a.png', 'c.txt', '.hidden', 'sub/a.png', 'link']:
                os.remove(os.path.join(self.source, name))
            for name in ['sub/deep', 'old']:
                shutil.rmtree(os.path.join(self.source, name))

        for options, kept in [({}, None), ({'excludes': ['a.png', '/**/deep/']}, 'old/deep/file'),
                              ({'excludes': ['*.bak']}, 'old/deep/keep.bak'), ({'recursive': False}, 'old/deep/file'),
                              ({'backupHidden': False}, 'old/.hidden'), ({'followLinks': True}, None)]:
            with self.subTest(options=options):
                found = self.compareWithRsync(delete, **options)
                self.assertNotIn('old/empty', [] if not options.get('recursive', True) else found)
                if kept:
                    self.assertIn(kept, found)
                else:
                    self.assertNotIn('old', found)

    def test_incremental_replaces_a_folder(self):
        def replace():
            shutil.rmtree(os.path.join(self.source, 'old'))
            write(os.path.join(self.source, 'old'))
            os.utime(os.path.join(self.source, 'old'))  # rsync leaves a newer folder alone

        for options in [{}, {'excludes': ['old/']}, {'recursive': False}]:
            with self.subTest(options=options):
                self.assertNotIn('old/deep', self.compareWithRsync(replace, **options))
                [name] = os.listdir(self.remote)
                with open(os.path.join(self.remote, name) + self.source + '/old') as fh:
                    self.assertEqual(fh.read(), os.path.join(self.source, 'old'))
        # There is no place for the file, because the folder has files to keep
        for options, kept in [({'excludes': ['*.bak']}, 'old/deep/keep.bak'),
                               ({'excludes': ['old/', '*.bak']}, 'old/deep/keep.bak'),
                               ({'recursive': False, 'excludes': ['*.bak']}, 'old/deep/keep.bak'),
                               ({'backupHidden': False}, 'old/.hidden')]:
            with self.subTest(options=options):
                self.assertIn(kept, self.compareWithRsync(replace, expected=False, **options))

    def test_incremental_replaces_the_path_of_a_set(self):
        path = os.path.join(self.source, 'sub')
        self.backup(paths=[path], incremental=True)
        shutil.rmtree(path)
        write(path)
        self.assertEqual(self.uploaded(self.backup(paths=[path], incremental=True)), ['sub'])

    def test_incremental_into_read_only_folders(self):
        folders = [os.path.join(self.source, name) for name in ('sub/deep', 'sub', '')]
        self.addCleanup(lambda: [os.chmod(folder, 0o755) for folder in reversed(folders)])
        for name in ['', 'more']:
            for folder in reversed(folders):
                os.chmod(folder, 0o755)
            if name:
                write(os.path.join(self.source, 'sub', name))
                os.remove(os.path.join(self.source, 'sub/deep/e.txt'))
            for folder in folders:
                os.chmod(folder, 0o555)
            remote = self.backup(incremental=True)
        self.assertEqual(self.uploaded(remote), tree(self.source))
        for folder in folders:
            self.assertEqual(stat.S_IMODE(os.stat(remote + folder).st_mode), 0o555)

    def test_incremental_backup_that_is_cut_off(self):
        first = self.backup(incremental=True)
        write(os.path.join(self.source, 'new.txt'))
        old = os.path.join(self.remote, 'Backup-docs-2026-01-01_10-00')
        os.rename(first, old)
        with mock.patch.object(sshclient.SFTPClient, 'put', side_effect=sshclient.SSHError('Connection lost')):
            self.backup(incremental=True, expected=False)
        # It can still be restored, and the next backup goes on with it
        self.assertEqual(os.listdir(self.remote), [os.path.basename(old)])
        self.assertIn('c.txt', self.uploaded(old))
        self.update(['new.txt'], 8)

        shutil.rmtree(self.remote)
        os.makedirs(os.path.join(self.remote, 'Incomplete-Backup-docs-2026-01-01_10-00'))
        self.assertEqual(self.uploaded(self.backup(incremental=True)), tree(self.source))
        self.assertEqual(len(os.listdir(self.remote)), 1)

    def test_file_that_changes_during_the_upload(self):
        path = os.path.join(self.source, 'c.txt')
        put = sshclient.SFTPClient.put

        def change(client, src, dst):
            attributes = put(client, src, dst)
            if src == path:
                with open(path, 'r+') as fh:
                    fh.write('X')  # the same size
            return attributes

        with mock.patch.object(sshclient.SFTPClient, 'put', change):
            self.backup(incremental=True)
        self.update(['c.txt'], 7)

    def test_source_disappears_after_check(self):
        missing = os.path.join(self.source, 'a.png')
        kept = os.path.join(self.source, 'c.txt')
        old = os.path.join(self.remote, 'Backup-docs-2001-01-01_00-00')
        os.mkdir(old)
        check = backup.BackupOperation.checkPaths
        put = sftp.put

        def checked(operation, paths):
            self.assertTrue(check(operation, paths))
            os.remove(missing)
            return True

        def upload(client, src, *args, **kwargs):
            if src == missing:
                os.remove(missing)
            return put(client, src, *args, **kwargs)

        for step, patch in [('lookup', mock.patch.object(backup.BackupOperation, 'checkPaths', checked)),
                            ('upload', mock.patch.object(sftp, 'put', upload))]:
            with self.subTest(step=step), patch:
                write(missing)
                folder = self.backup(paths=[missing, kept], expected=False)
                self.assertTrue(os.path.basename(folder).startswith('Partial-Backup-'))
                self.assertTrue(os.path.isfile(folder + kept))
                self.assertTrue(os.path.isdir(old))
                self.assertTrue(any(missing in message for level, message in self.messages if level == 'ERROR'))
                shutil.rmtree(folder)

    def test_archive_scan_error(self):
        scan = os.scandir

        def denied(path):
            if path == self.source:
                raise PermissionError(path)
            return scan(path)

        for engine in ['tar', 'tar.gz', 'tar.bz2', 'tar.zst']:
            with self.subTest(engine=engine), mock.patch('os.scandir', denied):
                path = self.backup(expected=False, engine=engine, recursive=False)
                self.assertTrue(os.path.basename(path).startswith('Partial-Backup-'))
                with tarfile.open(path) as archive:
                    self.assertIn(self.source.lstrip('/'), archive.getnames())

    def test_everything_is_uploaded_by_default(self):
        self.assertEqual(self.uploaded(self.backup()), tree(self.source))

    def test_lists_are_at_the_top(self):
        lists = backup.LISTS_FOLDER
        for recursive in [1, 0]:
            with self.subTest(recursive=recursive):
                folder = self.backup(pkgListsToFile=True, diskInfoToFile=True, backupHidden=False, recursive=recursive)
                self.assertCountEqual(os.listdir(folder), [lists, self.source.split(os.sep)[1]])
                self.assertIn('Disk Information (lsblk).txt', os.listdir(os.path.join(folder, lists)))
                self.assertTrue([name for name in os.listdir(os.path.join(folder, lists)) if name.endswith('Package list.txt')])
                self.assertEqual(stat.S_IMODE(os.stat(os.path.join(folder, lists)).st_mode), 0o700)
                shutil.rmtree(folder)

    def test_flatpak_backup_fails_if_the_host_lacks_the_temporary_folder(self):
        # A stand-in for the host, which has none of the files
        with mock.patch.object(constants, 'IS_FLATPAK', True), \
                mock.patch.object(backup.fwbackups, 'execute', return_value=(1, None, None)) as execute, \
                mock.patch.object(backup.hostfiles, 'readableOnHost', return_value=[True]), \
                mock.patch.object(backup.BackupOperation, 'runBackupCommand') as run:
            self.backup(engine='tar.gz', expected=False)
        run.assert_not_called()
        staged = execute.call_args.args[0][-1]
        self.assertIn(('ERROR', "The temporary folder `%s' can't be used, because it is only visible inside the Flatpak. "
                       "Choose another one in the preferences, such as a folder in your home folder." % os.path.dirname(os.path.dirname(staged))), self.messages)
        self.assertFalse(os.path.exists(staged))
        self.assertEqual(os.listdir(self.remote), [])

    def stagingFolder(self, tempDir='', **environment):
        """Returns where archives are built if Python's own choice is /tmp"""
        operation = backup.BackupOperation()
        with mock.patch.dict(os.environ, environment), mock.patch.object(tempfile, 'tempdir', '/tmp'), \
                mock.patch.object(config, 'readPreferences', return_value=(config.Preferences(tempDir=tempDir), None)):
            for name in {'TMPDIR', 'TEMP', 'TMP'} - set(environment):
                os.environ.pop(name, None)
            return operation.getStagingFolder()

    @needsHostFolder('/tmp')
    def test_archives_are_not_built_in_tmp_by_default(self):
        large = os.path.join(self.work, 'large')
        with mock.patch.object(backup, 'LARGE_TEMP_FOLDER', large):
            self.assertEqual(self.stagingFolder(), '/tmp')  # it doesn't exist
            os.mkdir(large)
            self.assertEqual(self.stagingFolder(), large)
            self.assertEqual(self.stagingFolder(TMPDIR='/does/not/exist'), large)
            # What the user chose wins
            self.assertEqual(self.stagingFolder(tempDir='/chosen'), '/chosen')
            self.assertEqual(self.stagingFolder(TMPDIR='/tmp/'), '/tmp')
            with mock.patch.object(backup.os, 'access', return_value=False):
                self.assertEqual(self.stagingFolder(), '/tmp')
            with mock.patch.object(constants, 'IS_FLATPAK', True):
                self.assertEqual(self.stagingFolder(), '/tmp')

    @needsHostFolder('/tmp')
    def test_archive_in_the_large_temporary_folder(self):
        # Inside the source, like /var/tmp in a backup of /var
        large = os.path.join(self.source, 'large')
        os.mkdir(large)
        own = backup.createOwnTempFolder(large)
        leftover = os.path.join(own, 'Incomplete-Backup-docs-2020-01-01_00-00.tar.gz')
        staged = []
        upload = sftp._upload

        def recordingUpload(sftpClient, src, dst, stats=None):
            staged.append((os.path.dirname(src), stat.S_IMODE(os.stat(src).st_mode)))
            return upload(sftpClient, src, dst, stats)

        environment = {name: value for name, value in os.environ.items() if name not in ('TMPDIR', 'TEMP', 'TMP')}
        for engine in ['tar', 'tar.gz', 'tar.bz2', 'tar.zst']:
            write(leftover)
            with self.subTest(engine=engine), mock.patch.object(backup, 'LARGE_TEMP_FOLDER', large), \
                    mock.patch.object(tempfile, 'tempdir', '/tmp'), mock.patch.dict(os.environ, environment, clear=True), \
                    mock.patch.object(sftp, '_upload', recordingUpload):
                archive = self.backup(engine=engine)
                self.assertEqual(staged.pop(), (own, 0o600))
                self.assertEqual(os.listdir(own), [])
                self.assertEqual(stat.S_IMODE(os.stat(own).st_mode), 0o700)
                with tarfile.open(archive) as fh:
                    self.assertEqual([name for name in fh.getnames() if 'Incomplete-' in name], [])

    def smallFolder(self, folder):
        """Makes tar run out of space in folder after 100 KB or less. A limit on the
        file size stands in for a full disk, which would need root: writing
        fails halfway through the archive in the same way."""
        executeSub = backup.fwbackups.executeSub

        def limitedExecuteSub(command, **options):
            if any(argument.startswith('%s/%s/Incomplete-' % (folder, backup.OWN_TEMP_NAME)) for argument in command):
                command = ['sh', '-c', 'trap "" XFSZ; ulimit -f 100; exec "$@"', 'sh', *command]
            return executeSub(command, **options)

        return mock.patch.object(backup.fwbackups, 'executeSub', limitedExecuteSub)

    def writeLargeFile(self):
        """Adds a 1 MB file that can't be compressed. Returns (path, content)"""
        path, content = os.path.join(self.source, 'big'), os.urandom(1024 * 1024)
        with open(path, 'wb') as fh:
            fh.write(content)
        return path, content

    @needsHostFolder('/tmp')
    def test_backup_is_complete_if_tmp_is_too_small(self):
        path, content = self.writeLargeFile()
        large = os.path.join(self.work, 'large')
        os.mkdir(large)
        environment = {name: value for name, value in os.environ.items() if name not in ('TMPDIR', 'TEMP', 'TMP')}
        for engine in ['tar', 'tar.gz', 'tar.bz2', 'tar.zst']:
            with self.subTest(engine=engine), mock.patch.object(backup, 'LARGE_TEMP_FOLDER', large), \
                    mock.patch.object(tempfile, 'tempdir', '/tmp'), mock.patch.dict(os.environ, environment, clear=True), \
                    self.smallFolder('/tmp'):
                archive = self.backup(engine=engine)
                self.assertTrue(os.path.basename(archive).startswith('Backup-docs-'), archive)
                with tarfile.open(archive) as fh:
                    self.assertEqual(fh.extractfile(path.lstrip('/')).read(), content)

    def test_temporary_folder_runs_out_of_space(self):
        self.writeLargeFile()
        staging = os.path.join(self.work, 'staging')
        os.mkdir(staging)
        for engine in ['tar', 'tar.gz', 'tar.bz2', 'tar.zst']:
            with self.subTest(engine=engine), mock.patch.object(tempfile, 'tempdir', staging), self.smallFolder(staging):
                archive = self.backup(engine=engine, expected=False)
                self.assertIn('File too large', ''.join(message for level, message in self.messages if level == 'ERROR'))
                # Saved, but never as a complete backup
                self.assertTrue(os.path.basename(archive).startswith('Partial-Backup-docs-'), archive)
                self.assertEqual(os.listdir(self.remote), [os.path.basename(archive)])
                self.assertEqual(os.listdir(os.path.join(staging, backup.OWN_TEMP_NAME)), [])
                os.remove(archive)

    def test_backup_is_private_from_the_start(self):
        seen = []
        upload = sftp._upload

        def recordingUpload(sftpClient, src, dst, stats=None):
            backups = [os.path.join(self.remote, name) for name in os.listdir(self.remote)
                       if name.startswith('Incomplete-')]
            if src.endswith('.tar'):
                backups.append(src)  # the temporary archive on this computer
            seen.extend(stat.S_IMODE(os.stat(path).st_mode) for path in backups)
            return upload(sftpClient, src, dst, stats)

        self.addCleanup(os.umask, os.umask(0o022))
        for engine, mode in [('rsync', 0o700), ('tar', 0o600)]:
            with self.subTest(engine=engine), mock.patch.object(sftp, '_upload', recordingUpload):
                seen.clear()
                folder = self.backup(engine=engine)
                self.assertEqual(set(seen), {mode})
                self.assertEqual(stat.S_IMODE(os.stat(folder).st_mode), mode)
                self.assertEqual([message for level, message in self.messages if level in ('WARNING', 'ERROR')], [])

    def startOther(self, kind, staging):
        """Starts a backup of something else and stops in the middle of its upload.
        Returns a function that lets it finish"""
        uploading, finish = threading.Event(), threading.Event()
        path = os.path.join(self.work, 'other-file')
        write(path)
        options = {'engine': 'tar.gz', 'destinationType': 'remote (ssh)', 'remoteFolder': self.remote, 'remoteHost': '127.0.0.1',
                   'remotePassword': 'secret', 'remotePort': server.port, 'remoteUsername': 'user', 'pkgListsToFile': False, 'diskInfoToFile': True, 'singleFilesystem': False}
        if kind == 'one-time':
            settings = config.OneTimeSettings([path], config.BackupOptions(**options))
            operation = backup.OneTimeBackupOperation(settings)
        else:
            setPath = os.path.join(constants.SETLOC, 'other.conf')
            conf = config.BackupSetConf(setPath, create=True)
            self.addCleanup(os.remove, setPath)
            conf.save([path], dataclasses.replace(conf.getOptions(), **options), config.SetTimes())
            operation = backup.SetBackupOperation(setPath)
        createPrivateRemote = operation.createPrivateRemote

        def waitingCreate(*args):
            uploading.set()
            finish.wait(60)
            createPrivateRemote(*args)

        operation.createPrivateRemote = waitingCreate
        results = []
        thread = threading.Thread(target=lambda: results.append(operation.start()))
        thread.start()
        self.assertTrue(uploading.wait(60))
        own = os.path.join(staging, backup.OWN_TEMP_NAME)
        self.assertEqual(sorted(name.split('-')[0] for name in os.listdir(own)), ['Incomplete', 'lists'])

        def wait():
            finish.set()
            thread.join()
            self.assertEqual(results, [Result.SUCCESS])
            self.assertEqual(os.listdir(own), [])
        return wait

    def test_temporary_files_of_other_backups_are_left_out(self):
        staging = os.path.join(self.source, 'cache [1]')
        name = 'Incomplete-Backup-other-2026-01-01_10-00.tar.gz'
        for folder in [staging, os.path.join(self.source, 'sub')]:
            write(os.path.join(folder, name))  # there it is the user's own file
        expected = tree(self.source)
        local = os.path.join(self.work, 'local')
        link = os.path.join(self.work, 'link')
        os.symlink('home', link)
        for kind in ['set', 'one-time']:
            with mock.patch.object(tempfile, 'tempdir', staging):
                finish = self.startOther(kind, staging)
                try:
                    for engine in ['rsync', 'tar', 'tar.gz', 'tar.bz2', 'tar.zst']:
                        for place in [{}, {'destinationType': 'local', 'destination': local}]:
                            source = os.path.join(link, 'docs') if place else self.source
                            with self.subTest(other=kind, engine=engine, **place):
                                result = self.backup(paths=[source], engine=engine, diskInfoToFile=True, **place)
                                if place:
                                    result = os.path.join(local, os.path.basename(result))
                                if engine != 'rsync':
                                    archive, result = result, tempfile.mkdtemp(dir=self.work)
                                    with tarfile.open(archive) as fh:
                                        fh.extractall(result, filter='data')
                                    os.remove(archive)
                                self.assertEqual(tree(result + source), expected)
                                # Its own lists come from the same folder
                                self.assertIn('Disk Information (lsblk).txt', os.listdir(os.path.join(result, backup.LISTS_FOLDER)))
                                shutil.rmtree(result)
                finally:
                    finish()

    def test_temporary_folder_with_a_backslash(self):
        staging = os.path.join(self.source, 'a\\b')
        write(os.path.join(staging, backup.OWN_TEMP_NAME, 'file'))
        with mock.patch.object(tempfile, 'tempdir', staging):
            for place in [{}, {'destinationType': 'local', 'destination': os.path.join(self.work, 'local')}]:
                result = self.backup(**place)
                if place:
                    result = os.path.join(place['destination'], os.path.basename(result))
                self.assertEqual(os.listdir(result + staging), [])

    def test_temporary_folder_of_another_user_is_refused(self):
        staging = os.path.join(self.work, 'staging')
        own = os.path.join(staging, backup.OWN_TEMP_NAME)
        os.mkdir(staging)
        os.symlink(self.source, own)
        with mock.patch.object(tempfile, 'tempdir', staging):
            self.backup(engine='tar', expected=False)
            os.remove(own)
            os.mkdir(own)
            with mock.patch.object(backup, 'isOwnFolder', return_value=False):
                self.backup(engine='tar', expected=False)
        self.assertIn("The temporary folder `%s' can't be used" % staging, ''.join(message for level, message in self.messages if level == 'ERROR'))
        self.assertEqual(os.listdir(own), [])
        self.assertEqual(os.listdir(self.remote), [])

    def test_incremental_backup_drops_temporary_files(self):
        # Copied while the temporary folder was another one
        name = os.path.join('tmp', backup.OWN_TEMP_NAME, 'Incomplete-Backup-other-2026-01-01_10-00.tar')
        local = os.path.join(self.work, 'local')
        os.mkdir(local)
        write(os.path.join(self.source, name))
        options = {'destinationType': 'local', 'destination': local, 'incremental': True}
        folder = os.path.join(local, os.path.basename(self.backup(**options)))
        self.assertIn(name, self.uploaded(folder))
        with mock.patch.object(tempfile, 'tempdir', os.path.join(self.source, 'tmp')):
            folder = os.path.join(local, os.path.basename(self.backup(**options)))
        self.assertEqual(os.listdir(local), [os.path.basename(folder)])
        self.assertNotIn(name, self.uploaded(folder))

    def test_archive_does_not_contain_itself(self):
        # The temporary folder may be in a folder that is backed up
        staging = os.path.join(self.source, 'tmp [1]*')
        os.mkdir(staging)
        for engine in ['tar', 'tar.gz', 'tar.bz2', 'tar.zst']:
            with self.subTest(engine=engine), mock.patch.object(tempfile, 'tempdir', staging):
                archive = self.backup(engine=engine)
                with tarfile.open(archive) as fh:
                    names = [name for name in fh.getnames() if 'tmp [1]*' in name]
                self.assertEqual(names, [os.path.join(self.source, 'tmp [1]*').lstrip('/')])

    @needsHostFolder('/')
    def test_backup_of_the_root_folder_is_private(self):
        # Only / itself. The backup folder stands for it, but isn't as public.
        modes = []
        client = sshclient.SFTPClient
        chmod = client.chmod

        def record(connection, path, mode):
            if os.path.dirname(os.path.normpath(path)) == self.remote:
                modes.append(mode)
            return chmod(connection, path, mode)

        with mock.patch.object(client, 'chmod', record):
            folder = self.backup(paths=['/'], excludes=['/?*'])
        self.assertTrue(modes)
        self.assertEqual(set(modes), {0o700})
        self.assertEqual(stat.S_IMODE(os.stat(folder).st_mode), 0o700)

    def test_archive_on_a_server_without_permissions_is_only_a_warning(self):
        self.addCleanup(setattr, ssh_server.FileServer, 'refused', ())
        ssh_server.FileServer.refused = ('permissions',)
        archive = self.backup(engine='tar')
        self.assertGreater(os.path.getsize(archive), 0)
        warnings = [message for level, message in self.messages if level == 'WARNING']
        self.assertEqual(len(warnings), 1)
        self.assertIn('Could not restrict the permissions', warnings[0])

    def test_file_does_not_replace_a_folder(self):
        # In an interrupted backup or an earlier upload, c.txt was a folder
        client, connection = sftp.connect('127.0.0.1', 'user', 'secret', server.port)
        self.addCleanup(client.close)
        folder = os.path.join(self.remote, 'docs', 'c.txt')
        os.makedirs(folder, 0o755)
        with self.assertRaisesRegex(sftp.UploadError, 'c.txt.*Is a directory'):
            sftp.put(connection, self.source, self.remote, attributes=sftp.AttributeCopier(connection))
        self.assertEqual(os.listdir(folder), [])
        self.assertEqual(stat.S_IMODE(os.stat(folder).st_mode), 0o755)
        # Likewise for a download
        local = os.path.join(self.work, 'local')
        os.mkdir(local)
        with self.assertRaises(IsADirectoryError):
            connection.get(os.path.join(self.source, 'a.png'), local)
        self.assertEqual(os.listdir(local), [])

    def test_changed_key_of_the_server_fails_the_backup(self):
        folder = os.path.expanduser('~/.ssh')
        os.mkdir(folder)
        self.addCleanup(shutil.rmtree, folder)
        known = os.path.join(folder, 'known_hosts')
        for engine in ['rsync', 'tar']:
            with self.subTest(engine=engine):
                with open(known, 'w') as fh:
                    fh.write(server.knownHost(asyncssh.generate_private_key('ssh-ed25519')) + '\n')
                self.backup(expected=False, engine=engine)
                self.assertEqual(os.listdir(self.remote), [])
                errors = [message for level, message in self.messages if level == 'ERROR']
                self.assertTrue(any('known_hosts' in message for message in errors), errors)
                # The right key
                with open(known, 'w') as fh:
                    fh.write(server.knownHost() + '\n')
                self.backup(engine=engine)
                self.assertEqual(len(os.listdir(self.remote)), 1)
                shutil.rmtree(self.remote)
                os.mkdir(self.remote)

    def test_old_backups_are_removed(self):
        """A full backup replaces the oldest ones, first the partial ones"""
        full = ['Backup-docs-2020-01-0%i_10-00' % day for day in (1, 2, 3)]
        partial = 'Partial-Backup-docs-2020-01-04_10-00'
        others = ['Backup-other-2020-01-01_10-00', 'notes']
        for engine in ['rsync', 'tar']:
            with self.subTest(engine=engine):
                for name in [*full, partial, 'Incomplete-Backup-docs-2020-01-05_10-00', *others]:
                    write(os.path.join(self.remote, name, 'file'))
                new = self.backup(engine=engine, oldToKeep=2)
                self.assertCountEqual(os.listdir(self.remote), [os.path.basename(new), *full[1:], *others])
                shutil.rmtree(self.remote)
                os.mkdir(self.remote)

    def test_errors_make_a_partial_backup(self):
        """It has a name of its own, and full backups stay"""
        full = ['Backup-docs-2020-01-0%i_10-00' % day for day in (1, 2)]
        for engine in ['rsync', 'tar']:
            with self.subTest(engine=engine):
                for name in full:
                    os.mkdir(os.path.join(self.remote, name))
                new = self.backup([self.source, os.path.join(self.work, 'missing')], expected=False, engine=engine, oldToKeep=1)
                self.assertTrue(os.path.basename(new).startswith('Partial-Backup-docs-'), new)
                self.assertCountEqual(os.listdir(self.remote), [os.path.basename(new), *full])
                shutil.rmtree(self.remote)
                os.mkdir(self.remote)

    def test_progress(self):
        paths = [self.source, os.path.join(self.source, 'c.txt')]
        first, second = (BackupStatus.BACKING_UP, 1, 2), (BackupStatus.BACKING_UP, 2, 2)
        for changes, steps in [
                ({'engine': 'rsync'}, [first, second]),
                ({'engine': 'tar'}, [first, second, (BackupStatus.SENDING_TO_REMOTE, 2, 2)]),
                ({'engine': 'tar.gz'}, [(BackupStatus.BACKING_UP, 1, 1), (BackupStatus.SENDING_TO_REMOTE, 1, 1)]),
                ({'engine': 'rsync', 'destinationType': 'local', 'destination': self.remote, 'commandBefore': 'true'}, [first, second])]:
            with self.subTest(changes=changes):
                operation = self.prepare(paths, **changes)
                events = []
                operation.onProgress = lambda progress, events=events: events.append(progress)
                self.assertTrue(operation.start())
                before = [(BackupStatus.EXECING_USER_COMMAND, 0, 0)] if 'commandBefore' in changes else []
                changed = [(progress.status, progress.current, progress.total) for progress in events]
                changed = [step for step, _group in itertools.groupby(changed)]  # not each file
                self.assertEqual(changed, [*before, (BackupStatus.CLEANING_OLD, 0, 0), (BackupStatus.INITIALIZING, 0, 0), *steps])

    def test_current_file_is_reported(self):
        """Also if the path is a file, but not for the package lists"""
        paths = [self.source, os.path.join(self.source, 'c.txt')]
        operation = self.prepare(paths, pkgListsToFile=True, excludes=['*.png'])
        events = []
        operation.onProgress = events.append
        self.assertTrue(operation.start())
        names = [os.path.join(self.source, name) for name in tree(self.source) if not name.endswith('.png')]
        # Several files are uploaded at once, so the order varies
        self.assertEqual(sorted(progress.path for progress in events if progress.path), sorted([*paths, *names]))
        self.assertEqual({progress.status for progress in events if progress.path}, {BackupStatus.BACKING_UP})

    def test_cancelled_upload_is_removed(self):
        upload = sftp._upload
        for engine in ['rsync', 'tar']:
            with self.subTest(engine=engine):
                operation = self.prepare(engine=engine)
                incomplete = []

                def cancelDuring(*args, operation=operation, incomplete=incomplete):
                    incomplete.extend(os.listdir(self.remote))
                    operation.cancelOperation()
                    return upload(*args)
                with mock.patch.object(sftp, '_upload', cancelDuring):
                    self.assertIs(operation.start(), Result.CANCELLED)
                self.assertTrue(incomplete[0].startswith('Incomplete-Backup-docs-'), incomplete)
                self.assertEqual(os.listdir(self.remote), [])

    def test_what_is_not_a_file_is_logged(self):
        pipe = os.path.join(self.source, 'sub', 'pipe')
        os.mkfifo(pipe)
        os.symlink('missing', os.path.join(self.source, 'broken'))
        self.assertNotIn('sub/pipe', self.uploaded(self.backup()))
        self.assertIn(('INFO', 'Left out 1 sockets, pipes, devices or broken links. The first one: %s' % pipe), self.messages)
        self.assertIn(('DEBUG', "Left out `%s', because it is not a file or folder" % pipe), self.messages)
        # The pipe is found twice, because `link' is followed to `sub'
        self.backup(followLinks=True)
        self.assertTrue([text for level, text in self.messages if text.startswith('Left out 3 ')], self.messages)

    def test_hidden_files_are_left_out(self):
        self.assertEqual(self.uploaded(self.backup(backupHidden=False)), [
            'a.png', 'c.txt', 'link', 'sub', 'sub/a.png', 'sub/d.txt', 'sub/deep', 'sub/deep/e.txt'])

    def test_hidden_path_of_the_set_is_kept(self):
        folder = self.backup(paths=[os.path.join(self.source, '.config')], backupHidden=False)
        self.assertEqual(self.uploaded(folder), ['.config', '.config/app'])

    def test_subfolders_are_left_out(self):
        self.assertEqual(self.uploaded(self.backup(recursive=False)), ['.hidden', 'a.png', 'c.txt', 'link'])

    def test_exclusions_of_the_set(self):
        # The wildcard in the folder part used to raise a TypeError
        folder = self.backup(excludes=['', '%s/*/deep' % os.path.dirname(self.source), '  ', '*.png', '%s/*/d.txt' % self.source, ''])
        self.assertEqual(self.uploaded(folder), [
            '.config', '.config/app', '.hidden', 'c.txt', 'link', 'sub', 'sub/.f', 'sub/deep', 'sub/deep/e.txt'])

    def test_exclusions_match_like_local_rsync(self):
        write(os.path.join(self.source, 'we[ird]'))
        write(os.path.join(self.source, 'back\\slash'))
        home = os.path.dirname(self.source)
        client, sftpClient = sftp.connect('127.0.0.1', 'user', 'secret', server.port)
        self.addCleanup(client.close)
        for number, pattern in enumerate([
                '*.png', '*', '**', 'sub', 'sub/', 'link', 'link/', 'a.png/', '.*', 'app', 'docs', 'home',
                home, home + '/', self.source, self.source + '/', self.source + '/*', self.source + '/**',
                self.source + '/***', self.source + '/*/', home + '/*/sub', home + '/*/*.png', home + '/**/*.txt',
                'docs/*.png', 'sub/a.png', 'ub/a.png', '*/a.png', 'sub/**', 'sub/***', 'docs/**/e.txt', '**/deep',
                's**.txt', '?.txt', '??txt', '[ac].*', '[!a]*.txt', '[^a]*.txt', '[a-c].txt', '[]c].txt',
                'docs[/]sub', 'docs?sub', 'we[ird]', 'we\\[ird\\]', 'we[[]*', 'back\\slash', 'back\\\\*', '*.PNG',
                ' ', '/', 'c.txt ', '{a,c}.*', 'a+.png']):
            for symlinks in [True, False]:
                with self.subTest(pattern=pattern, symlinks=symlinks):
                    local = os.path.join(self.work, 'local-%i-%s' % (number, symlinks))
                    remote = os.path.join(self.remote, '%i-%s' % (number, symlinks))
                    os.mkdir(local)
                    self.rsync('-rptR', '-l' if symlinks else '-L', '--exclude=' + pattern, self.source, local)
                    sftp.put(sftpClient, self.source, remote + home, symlinks=symlinks, excludes=[pattern])
                    self.assertEqual(self.uploaded(remote), self.uploaded(local))

    @needsHostFolder('/dev/shm')
    def test_other_filesystems_are_left_out(self):
        # Mounting needs root, but a followed link leads to another filesystem too
        shm = '/dev/shm'
        if not os.access(shm, os.W_OK) or os.stat(shm).st_dev == os.stat(self.source).st_dev:
            self.skipTest('needs a second filesystem at %s' % shm)
        other = tempfile.mkdtemp(prefix='fwbackups-test-', dir=shm)
        self.addCleanup(shutil.rmtree, other)
        write(os.path.join(other, 'folder', 'file'))
        os.symlink(other, os.path.join(self.source, 'other'))
        os.symlink(os.path.join(other, 'folder', 'file'), os.path.join(self.source, 'otherfile'))
        contents = ['other/folder', 'other/folder/file']
        for option in [0, 1]:
            with self.subTest(option=option):
                folder = self.backup(followLinks=True, singleFilesystem=option)
                local = os.path.join(self.work, 'local-%i' % option)
                os.mkdir(local)
                self.rsync('-rptRL', *(['-x'] if option else []), self.source, local)
                self.assertEqual(self.uploaded(folder), self.uploaded(local))
                self.assertEqual([name for name in contents if name in self.uploaded(folder)], [] if option else contents)
                self.assertTrue(os.path.isdir(folder + self.source + '/other'))
                self.assertTrue(os.path.isfile(folder + self.source + '/otherfile'))
        # A path of the set may itself be on another filesystem
        folder = self.backup(paths=[other], singleFilesystem=True)
        self.assertEqual(tree(folder + other), ['folder', 'folder/file'])

    def test_permissions_and_dates_are_kept(self):
        write(os.path.join(self.source, 'script'), 0o750)
        write(os.path.join(self.source, 'sub', 'secret'), 0o400)
        ancient = os.path.join(self.source, 'ancient')
        write(ancient)
        os.utime(ancient, (-5, -5))  # before 1970, which SFTP can't store
        folders = {'sub/deep': 0o500, 'sub': 0o550, '': 0o700, '..': 0o711}
        for name, mode in folders.items():
            os.utime(os.path.join(self.source, name), (OLD, OLD))
            os.chmod(os.path.join(self.source, name), mode)
        # Overlapping paths upload the read-only files and folders twice
        paths = [self.source, os.path.join(self.source, 'sub', 'secret')]
        folder = self.backup(paths=paths)
        self.assertEqual([message for level, message in self.messages if level in ('WARNING', 'ERROR')], [])
        for name in ['script', 'c.txt', 'sub/secret', *folders]:
            with self.subTest(name=name):
                local = os.stat(os.path.join(self.source, name))
                remote = os.stat(folder + os.path.join(self.source, name))
                self.assertEqual(oct(remote.st_mode), oct(local.st_mode))
                self.assertEqual(remote.st_mtime, OLD)
        self.assertEqual(os.stat(folder + ancient).st_mtime, 0)

        # The next backup must be able to remove a read-only one
        older = os.path.join(self.remote, 'Backup-docs-2026-01-01_10-00')
        os.rename(folder, older)
        folder = self.backup(paths=paths)
        self.assertEqual(os.listdir(self.remote), [os.path.basename(folder)])

    def test_server_without_permissions_is_only_a_warning(self):
        script = os.path.join(self.source, 'script')
        write(script, 0o750)
        self.addCleanup(setattr, ssh_server.FileServer, 'refused', ())
        for refused in [('permissions',), ('mtime',), ('permissions', 'mtime')]:
            with self.subTest(refused=refused):
                ssh_server.FileServer.refused = refused
                folder = self.backup()
                self.assertEqual(self.uploaded(folder), tree(self.source))
                warnings = [message for level, message in self.messages if 'Could not keep the permissions or date' in message]
                self.assertEqual(len(warnings), 1)
                # What the server does support is still kept
                info = os.stat(folder + script)
                self.assertEqual(stat.S_IMODE(info.st_mode) == 0o750, 'permissions' not in refused)
                self.assertEqual(info.st_mtime == OLD, 'mtime' not in refused)
