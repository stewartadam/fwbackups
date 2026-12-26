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
import base64
import logging
import os
import shutil
import socket
import stat
import tarfile
import tempfile
import threading
import unittest
from unittest import mock

import paramiko

import fwbackups
from fwbackups import config, sftp
from fwbackups import const as constants
from fwbackups.operations import backup

SCRATCH = tempfile.mkdtemp(prefix='fwbackups-test-')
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


def reply(function, *args):
    """Runs function and returns the SFTP status for its result"""
    try:
        function(*args)
        return paramiko.SFTP_OK
    except OSError as error:
        return paramiko.SFTPServer.convert_errno(error.errno)


class FileServer(paramiko.SFTPServerInterface):
    """Serves the real filesystem"""
    refused = ()  # names of attributes that can't be set

    def list_folder(self, path):
        try:
            return [paramiko.SFTPAttributes.from_stat(os.lstat(os.path.join(path, name)), name)
                    for name in os.listdir(path)]
        except OSError as error:
            return paramiko.SFTPServer.convert_errno(error.errno)

    def _stat(self, function, path):
        try:
            return paramiko.SFTPAttributes.from_stat(function(path))
        except OSError as error:
            return paramiko.SFTPServer.convert_errno(error.errno)

    def stat(self, path):
        return self._stat(os.stat, path)

    def lstat(self, path):
        return self._stat(os.lstat, path)

    def open(self, path, flags, attr):
        # root may write to read-only files, but most servers aren't used as root
        if os.path.exists(path) and not os.stat(path).st_mode & stat.S_IWUSR:
            return paramiko.SFTP_PERMISSION_DENIED
        try:
            handle = paramiko.SFTPHandle(flags)
            handle.writefile = handle.readfile = os.fdopen(os.open(path, flags, 0o666), 'wb')
        except OSError as error:
            return paramiko.SFTPServer.convert_errno(error.errno)
        handle.stat = lambda: self.stat(path)
        return handle

    def mkdir(self, path, attr):
        return reply(os.mkdir, path)

    def rmdir(self, path):
        return reply(os.rmdir, path)

    def remove(self, path):
        if not os.stat(os.path.dirname(path)).st_mode & stat.S_IWUSR:
            return paramiko.SFTP_PERMISSION_DENIED
        return reply(os.remove, path)

    def rename(self, old, new):
        return reply(os.rename, old, new)

    def symlink(self, target, path):
        return reply(os.symlink, target, path)

    def chattr(self, path, attr):
        if any(getattr(attr, name) is not None for name in self.refused):
            return paramiko.SFTP_OP_UNSUPPORTED
        return reply(paramiko.SFTPServer.set_file_attr, path, attr)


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

    def backup(self, paths=None, expected=True, **changes):
        """Backs up to the server and returns the folder there which stands
        for the root folder of this computer"""
        options = {
            'BackupHidden': 1, 'CommandAfter': '', 'CommandBefore': '', 'Destination': '',
            'DestinationType': 'remote (ssh)', 'DiskInfoToFile': 0, 'Enabled': 1, 'Engine': 'rsync',
            'Excludes': '', 'FollowLinks': 0, 'Incremental': 0, 'Nice': 0, 'OldToKeep': 0,
            'PkgListsToFile': 0, 'Recursive': 1, 'RemoteFolder': self.remote, 'RemoteHost': '127.0.0.1',
            'RemotePassword': base64.b64encode(b'secret').decode('ascii'),
            'RemotePort': listener.getsockname()[1], 'RemoteUsername': 'user', 'Sparse': 0,
            'SingleFilesystem': 0}
        options.update(changes)
        path = os.path.join(constants.SETLOC, 'docs.conf')
        if os.path.exists(path):
            os.remove(path)
        config.BackupSetConf(path, create=True).save(
            paths or [self.source], options, {'Custom': 'False', 'Entry': '0 0 * 1 0'})
        operation = backup.SetBackupOperation(path)
        messages = []
        logmsg = operation.logger.logmsg
        operation.logger.logmsg = lambda level, message: (messages.append((level, message)), logmsg(level, message))
        self.assertEqual(operation.start(), expected, messages)
        self.messages = messages
        return os.path.join(self.remote, os.path.basename(operation.dest))

    def uploaded(self, folder):
        return tree(folder + self.source)

    def rsync(self, *args):
        """Runs rsync, on the host if this is in the Flatpak"""
        status, _stdout, stderr = fwbackups.execute(['rsync', *args])
        self.assertEqual(status, 0, stderr)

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

        for engine in ['tar', 'tar.gz', 'tar.bz2']:
            with self.subTest(engine=engine), mock.patch('os.scandir', denied):
                path = self.backup(expected=False, Engine=engine, Recursive=0)
                self.assertTrue(os.path.basename(path).startswith('Partial-Backup-'))
                with tarfile.open(path) as archive:
                    self.assertIn(self.source.lstrip('/'), archive.getnames())

    def test_everything_is_uploaded_by_default(self):
        self.assertEqual(self.uploaded(self.backup()), tree(self.source))

    def test_lists_are_at_the_top(self):
        lists = backup.LISTS_FOLDER
        for recursive in [1, 0]:
            with self.subTest(recursive=recursive):
                folder = self.backup(PkgListsToFile=1, DiskInfoToFile=1, BackupHidden=0, Recursive=recursive)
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
            self.backup(Engine='tar.gz', expected=False)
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
                mock.patch.object(config.PrefsConf, 'get', return_value=tempDir):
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
        for engine in ['tar', 'tar.gz', 'tar.bz2']:
            write(leftover)
            with self.subTest(engine=engine), mock.patch.object(backup, 'LARGE_TEMP_FOLDER', large), \
                    mock.patch.object(tempfile, 'tempdir', '/tmp'), mock.patch.dict(os.environ, environment, clear=True), \
                    mock.patch.object(sftp, '_upload', recordingUpload):
                archive = self.backup(Engine=engine)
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
            if "'%s/%s/Incomplete-" % (folder, backup.OWN_TEMP_NAME) in command:
                command = "trap '' XFSZ; ulimit -f 100; " + command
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
        for engine in ['tar', 'tar.gz', 'tar.bz2']:
            with self.subTest(engine=engine), mock.patch.object(backup, 'LARGE_TEMP_FOLDER', large), \
                    mock.patch.object(tempfile, 'tempdir', '/tmp'), mock.patch.dict(os.environ, environment, clear=True), \
                    self.smallFolder('/tmp'):
                archive = self.backup(Engine=engine)
                self.assertTrue(os.path.basename(archive).startswith('Backup-docs-'), archive)
                with tarfile.open(archive) as fh:
                    self.assertEqual(fh.extractfile(path.lstrip('/')).read(), content)

    def test_temporary_folder_runs_out_of_space(self):
        self.writeLargeFile()
        staging = os.path.join(self.work, 'staging')
        os.mkdir(staging)
        for engine in ['tar', 'tar.gz', 'tar.bz2']:
            with self.subTest(engine=engine), mock.patch.object(tempfile, 'tempdir', staging), self.smallFolder(staging):
                archive = self.backup(Engine=engine, expected=False)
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
                folder = self.backup(Engine=engine)
                self.assertEqual(set(seen), {mode})
                self.assertEqual(stat.S_IMODE(os.stat(folder).st_mode), mode)
                self.assertEqual([message for level, message in self.messages if level in ('WARNING', 'ERROR')], [])

    def startOther(self, kind, staging):
        """Starts a backup of something else and stops in the middle of its upload.
        Returns a function that lets it finish"""
        uploading, finish = threading.Event(), threading.Event()
        path = os.path.join(self.work, 'other-file')
        write(path)
        options = {'Engine': 'tar.gz', 'DestinationType': 'remote (ssh)', 'RemoteFolder': self.remote, 'RemoteHost': '127.0.0.1',
                   'RemotePassword': base64.b64encode(b'secret').decode('ascii'), 'RemotePort': listener.getsockname()[1],
                   'RemoteUsername': 'user', 'PkgListsToFile': 0, 'DiskInfoToFile': 1, 'SingleFilesystem': 0}
        if kind == 'one-time':
            conf = config.OneTimeConf(constants.ONETIMELOC, True)
            conf.save([path], {**conf.getOptions(), **options})
            operation = backup.OneTimeBackupOperation(constants.ONETIMELOC)
        else:
            setPath = os.path.join(constants.SETLOC, 'other.conf')
            conf = config.BackupSetConf(setPath, create=True)
            self.addCleanup(os.remove, setPath)
            conf.save([path], {**conf.getOptions(), **options}, {'Custom': False, 'Entry': '0 0 * * *'})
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
            self.assertEqual(results, [True])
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
                    for engine in ['rsync', 'tar', 'tar.gz', 'tar.bz2']:
                        for place in [{}, {'DestinationType': 'local', 'Destination': local}]:
                            source = os.path.join(link, 'docs') if place else self.source
                            with self.subTest(other=kind, engine=engine, **place):
                                result = self.backup(paths=[source], Engine=engine, DiskInfoToFile=1, **place)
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
            for place in [{}, {'DestinationType': 'local', 'Destination': os.path.join(self.work, 'local')}]:
                result = self.backup(**place)
                if place:
                    result = os.path.join(place['Destination'], os.path.basename(result))
                self.assertEqual(os.listdir(result + staging), [])

    def test_temporary_folder_of_another_user_is_refused(self):
        staging = os.path.join(self.work, 'staging')
        own = os.path.join(staging, backup.OWN_TEMP_NAME)
        os.mkdir(staging)
        os.symlink(self.source, own)
        with mock.patch.object(tempfile, 'tempdir', staging):
            self.backup(Engine='tar', expected=False)
            os.remove(own)
            os.mkdir(own)
            with mock.patch.object(backup, 'isOwnFolder', return_value=False):
                self.backup(Engine='tar', expected=False)
        self.assertIn("The temporary folder `%s' can't be used" % staging, ''.join(message for level, message in self.messages if level == 'ERROR'))
        self.assertEqual(os.listdir(own), [])
        self.assertEqual(os.listdir(self.remote), [])

    def test_incremental_backup_drops_temporary_files(self):
        # Copied while the temporary folder was another one
        name = os.path.join('tmp', backup.OWN_TEMP_NAME, 'Incomplete-Backup-other-2026-01-01_10-00.tar')
        local = os.path.join(self.work, 'local')
        os.mkdir(local)
        write(os.path.join(self.source, name))
        options = {'DestinationType': 'local', 'Destination': local, 'Incremental': 1}
        folder = os.path.join(local, os.path.basename(self.backup(**options)))
        self.assertIn(name, self.uploaded(folder))
        with mock.patch.object(tempfile, 'tempdir', os.path.join(self.source, 'tmp')):
            self.assertEqual(os.path.join(local, os.path.basename(self.backup(**options))), folder)
        self.assertNotIn(name, self.uploaded(folder))

    def test_archive_does_not_contain_itself(self):
        # The temporary folder may be in a folder that is backed up
        staging = os.path.join(self.source, 'tmp [1]*')
        os.mkdir(staging)
        for engine in ['tar', 'tar.gz', 'tar.bz2']:
            with self.subTest(engine=engine), mock.patch.object(tempfile, 'tempdir', staging):
                archive = self.backup(Engine=engine)
                with tarfile.open(archive) as fh:
                    names = [name for name in fh.getnames() if 'tmp [1]*' in name]
                self.assertEqual(names, [os.path.join(self.source, 'tmp [1]*').lstrip('/')])

    @needsHostFolder('/')
    def test_backup_of_the_root_folder_is_private(self):
        # Only / itself. The backup folder stands for it, but isn't as public.
        modes = []
        client = paramiko.SFTPClient
        chmod = client.chmod

        def record(connection, path, mode):
            if os.path.dirname(os.path.normpath(path)) == self.remote:
                modes.append(mode)
            return chmod(connection, path, mode)

        with mock.patch.object(client, 'chmod', record):
            folder = self.backup(paths=['/'], Excludes='/?*')
        self.assertTrue(modes)
        self.assertEqual(set(modes), {0o700})
        self.assertEqual(stat.S_IMODE(os.stat(folder).st_mode), 0o700)

    def test_archive_on_a_server_without_permissions_is_only_a_warning(self):
        self.addCleanup(setattr, FileServer, 'refused', ())
        FileServer.refused = ('st_mode',)
        archive = self.backup(Engine='tar')
        self.assertGreater(os.path.getsize(archive), 0)
        warnings = [message for level, message in self.messages if level == 'WARNING']
        self.assertEqual(len(warnings), 1)
        self.assertIn('Could not restrict the permissions', warnings[0])

    def test_hidden_files_are_left_out(self):
        self.assertEqual(self.uploaded(self.backup(BackupHidden=0)), [
            'a.png', 'c.txt', 'link', 'sub', 'sub/a.png', 'sub/d.txt', 'sub/deep', 'sub/deep/e.txt'])

    def test_hidden_path_of_the_set_is_kept(self):
        folder = self.backup(paths=[os.path.join(self.source, '.config')], BackupHidden=0)
        self.assertEqual(self.uploaded(folder), ['.config', '.config/app'])

    def test_subfolders_are_left_out(self):
        self.assertEqual(self.uploaded(self.backup(Recursive=0)), ['.hidden', 'a.png', 'c.txt', 'link'])

    def test_exclusions_of_the_set(self):
        # The wildcard in the folder part used to raise a TypeError
        folder = self.backup(Excludes='\n%s/*/deep\n  \n*.png\n' % os.path.dirname(self.source) +
                             '%s/*/d.txt\n' % self.source)
        self.assertEqual(self.uploaded(folder), [
            '.config', '.config/app', '.hidden', 'c.txt', 'link', 'sub', 'sub/.f', 'sub/deep', 'sub/deep/e.txt'])

    def test_exclusions_match_like_local_rsync(self):
        write(os.path.join(self.source, 'we[ird]'))
        write(os.path.join(self.source, 'back\\slash'))
        home = os.path.dirname(self.source)
        client, sftpClient = sftp.connect('127.0.0.1', 'user', 'secret', listener.getsockname()[1])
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
                folder = self.backup(FollowLinks=1, SingleFilesystem=option)
                local = os.path.join(self.work, 'local-%i' % option)
                os.mkdir(local)
                self.rsync('-rptRL', *(['-x'] if option else []), self.source, local)
                self.assertEqual(self.uploaded(folder), self.uploaded(local))
                self.assertEqual([name for name in contents if name in self.uploaded(folder)], [] if option else contents)
                self.assertTrue(os.path.isdir(folder + self.source + '/other'))
                self.assertTrue(os.path.isfile(folder + self.source + '/otherfile'))
        # A path of the set may itself be on another filesystem
        folder = self.backup(paths=[other], SingleFilesystem=1)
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
        self.addCleanup(setattr, FileServer, 'refused', ())
        for refused in [('st_mode',), ('st_mtime',), ('st_mode', 'st_mtime')]:
            with self.subTest(refused=refused):
                FileServer.refused = refused
                folder = self.backup()
                self.assertEqual(self.uploaded(folder), tree(self.source))
                warnings = [message for level, message in self.messages if 'Could not keep the permissions or date' in message]
                self.assertEqual(len(warnings), 1)
                # What the server does support is still kept
                info = os.stat(folder + script)
                self.assertEqual(stat.S_IMODE(info.st_mode) == 0o750, 'st_mode' not in refused)
                self.assertEqual(info.st_mtime == OLD, 'st_mtime' not in refused)
