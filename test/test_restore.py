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
Tests that a restore brings back everything in a backup, or else says that it
failed.

Needs no network and no SSH server.
"""
import io
import os
import shutil
import stat
import tempfile
import unittest
from unittest import mock

from fwbackups import config, filecopy, fwlogger
from fwbackups.operations import Result, restore
from fwbackups.operations.restore import (
    tarfile,  # it can read zstd on all versions of Python
)

OLD = 1000000000  # 2001-09-09


def write(path, content='new'):
    with open(path, 'w') as fh:
        fh.write(content)


def read(path):
    with open(path) as fh:
        return fh.read()


def removeTree(path):
    """Removes a folder, even if there are read-only folders in it"""
    for folder, _folders, _files in os.walk(path):
        os.chmod(folder, 0o700)
    shutil.rmtree(path)


class RestoreTestCase(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(removeTree, self.folder)
        self.source = os.path.join(self.folder, 'backup')
        self.destination = os.path.join(self.folder, 'restored')
        os.mkdir(self.source)
        os.mkdir(self.destination)
        self.errors = []
        self.warnings = []
        self.paths = []  # reported while restoring
        logger = fwlogger.getLogger()
        handler = fwlogger.CallbackHandler(self.onLog)
        logger.addHandler(handler)
        self.addCleanup(logger.removeHandler, handler)

    def onLog(self, record):
        if record.levelname == 'ERROR':
            self.errors.append(record.getMessage())
        elif record.levelname == 'WARNING':
            self.warnings.append(record.getMessage())

    def restored(self, *names):
        return os.path.join(self.destination, *names)

    def assertRestored(self, modes):
        for name, mode in modes.items():
            info = os.stat(self.restored(name))
            self.assertEqual((name, oct(stat.S_IMODE(info.st_mode)), info.st_mtime), (name, oct(mode), OLD))

    def restore(self, sourceType, source):
        """Runs a restore and returns whether it says that it succeeded"""
        settings = config.RestoreSettings(sourceType=sourceType, source=source, destination=self.destination)
        operation = restore.RestoreOperation(settings)
        operation.onProgress = lambda progress: self.paths.append(progress.path)
        return operation.start()


class FolderTests(RestoreTestCase):
    def testLinksStayLinks(self):
        os.mkdir(os.path.join(self.source, 'folder'))
        write(os.path.join(self.source, 'folder', 'file'))
        links = {'to-file': 'folder/file', 'to-folder': 'folder', 'absolute': self.folder + '/elsewhere', 'broken': 'missing'}
        write(os.path.join(self.folder, 'elsewhere'), 'old')
        for name, target in links.items():
            os.symlink(target, os.path.join(self.source, name))
        # Whatever has the name of a link is replaced, but not what that links to
        write(self.restored('to-file'), 'old')
        os.symlink('../elsewhere', self.restored('broken'))
        for sourceType in [config.SourceType.SET, config.SourceType.LOCAL_FOLDER]:
            with self.subTest(sourceType):
                self.assertTrue(self.restore(sourceType, self.source), self.errors)
                self.assertEqual({name: os.readlink(self.restored(name)) for name in links}, links)
                self.assertEqual(sorted(os.listdir(self.destination)), sorted([*links, 'folder']))
        self.assertEqual(read(self.restored('folder', 'file')), 'new')
        self.assertEqual(read(os.path.join(self.folder, 'elsewhere')), 'old')

    def testLinksInTheDestinationAreNotFollowed(self):
        outside = os.path.join(self.folder, 'outside')
        os.mkdir(outside)
        write(os.path.join(outside, 'victim'), 'old')
        os.mkdir(os.path.join(self.source, 'folder'))
        for name in ['file', 'broken', 'folder/victim', 'folder/new']:
            write(os.path.join(self.source, name))
        links = {'file': outside + '/victim', 'broken': outside + '/missing', 'folder': outside}
        for sourceType in [config.SourceType.SET, config.SourceType.LOCAL_FOLDER]:
            with self.subTest(sourceType):
                shutil.rmtree(self.destination)
                os.mkdir(self.destination)
                for name, target in links.items():
                    os.symlink(target, self.restored(name))
                self.assertTrue(self.restore(sourceType, self.source), self.errors)
                for name in links:
                    self.assertFalse(os.path.islink(self.restored(name)), name)
                for name in ['file', 'broken', 'folder/victim', 'folder/new']:
                    self.assertEqual(read(self.restored(name)), 'new')
                self.assertEqual(os.listdir(outside), ['victim'])
                self.assertEqual(read(os.path.join(outside, 'victim')), 'old')

    def testFolderLinkedToAnotherDriveIsReplaced(self):
        # Even if the link was made on purpose, nothing on the drive may change
        shm = '/dev/shm'
        if not os.access(shm, os.W_OK) or os.stat(shm).st_dev == os.stat(self.folder).st_dev:
            self.skipTest('needs a second filesystem at %s' % shm)
        drive = tempfile.mkdtemp(prefix='fwbackups-test-', dir=shm)
        self.addCleanup(shutil.rmtree, drive)
        write(os.path.join(drive, 'photo'), 'old')
        write(os.path.join(drive, 'only-on-drive'), 'old')
        os.symlink(drive, self.restored('photos'))
        os.mkdir(os.path.join(self.source, 'photos'))
        for name in ['photo', 'added']:
            write(os.path.join(self.source, 'photos', name))
        self.assertTrue(self.restore(config.SourceType.LOCAL_FOLDER, self.source), self.errors)
        self.assertFalse(os.path.islink(self.restored('photos')))
        self.assertEqual({name: read(self.restored('photos', name)) for name in os.listdir(self.restored('photos'))},
                         {'photo': 'new', 'added': 'new'})
        self.assertEqual({name: read(os.path.join(drive, name)) for name in os.listdir(drive)},
                         {'photo': 'old', 'only-on-drive': 'old'})

    def makePrivateFolders(self):
        """Adds files and folders to the source and returns their permissions"""
        modes = {'open/private/file': 0o644, 'open/private/secret': 0o400, 'open/private': 0o500, 'open': 0o755}
        os.makedirs(os.path.join(self.source, 'open', 'private'))
        for name, mode in modes.items():
            path = os.path.join(self.source, name)
            if not os.path.isdir(path):
                write(path)
            os.utime(path, (OLD, OLD))
            os.chmod(path, mode)
        return modes

    def testPermissionsAndDates(self):
        modes = self.makePrivateFolders()
        os.chmod(self.source, 0o700)
        os.chmod(self.destination, 0o755)
        # The second restore finds read-only files and folders in its place
        for sourceType in [config.SourceType.SET, config.SourceType.LOCAL_FOLDER]:
            with self.subTest(sourceType):
                self.assertTrue(self.restore(sourceType, self.source), self.errors)
                self.assertRestored(modes)
        # The folder that the user chose isn't part of the backup
        self.assertEqual(stat.S_IMODE(os.stat(self.destination).st_mode), 0o755)

    def testFilesArePrivateDuringTheRestore(self):
        modes = self.makePrivateFolders()
        copy = filecopy.copyfileobj
        access = {}

        def recordAccess(fsrc, fdst):
            path = fdst.name
            while path != self.destination:
                access.setdefault(os.path.relpath(path, self.destination), set()).add(stat.S_IMODE(os.stat(path).st_mode))
                path = os.path.dirname(path)
            copy(fsrc, fdst)

        with mock.patch.object(filecopy, 'copyfileobj', recordAccess):
            self.assertTrue(self.restore(config.SourceType.LOCAL_FOLDER, self.source), self.errors)
            self.assertEqual(access, {'open/private/file': {0o600}, 'open/private/secret': {0o600},
                                      'open/private': {0o700}, 'open': {0o700}})
            self.assertRestored(modes)
            # Whoever has access before and afterwards keeps it when restoring again
            access.clear()
            os.chmod(self.restored('open/private'), 0o755)
            os.chmod(self.restored('open/private/secret'), 0o644)
            self.assertTrue(self.restore(config.SourceType.LOCAL_FOLDER, self.source), self.errors)
            self.assertEqual(access, {'open/private/file': {0o644}, 'open/private/secret': {0o600},
                                      'open/private': {0o700}, 'open': {0o755}})
            self.assertRestored(modes)

    def testFolderPermissionsThatCannotBeSetAreOnlyAWarning(self):
        self.makePrivateFolders()
        copystat = filecopy.copystat

        def refuseFolders(src, dst):
            if os.path.isdir(dst):
                raise PermissionError(1, 'Operation not permitted')
            copystat(src, dst)

        with mock.patch.object(filecopy, 'copystat', refuseFolders):
            self.assertTrue(self.restore(config.SourceType.LOCAL_FOLDER, self.source), self.errors)
        self.assertEqual(len(self.warnings), 1, self.warnings)
        self.assertIn('Could not restore the permissions or date of 2 files or folders', self.warnings[0])

    def testPermissionsAreRestoredIfDatesCannotBeSet(self):
        modes = self.makePrivateFolders()
        with mock.patch('os.utime', side_effect=PermissionError(1, 'Operation not permitted')):
            self.assertFalse(self.restore(config.SourceType.LOCAL_FOLDER, self.source))
        for name, mode in modes.items():
            self.assertEqual((name, oct(stat.S_IMODE(os.stat(self.restored(name)).st_mode))), (name, oct(mode)))

    def testReportsTheCurrentFile(self):
        os.mkdir(os.path.join(self.source, 'folder'))
        write(os.path.join(self.source, 'folder', 'file'))
        self.assertTrue(self.restore(config.SourceType.LOCAL_FOLDER, self.source))
        self.assertEqual(self.paths, [None, self.restored('folder'), self.restored('folder', 'file')])

    def testLogsWhatIsLeftOut(self):
        os.mkfifo(os.path.join(self.source, 'pipe'))
        write(os.path.join(self.source, 'file'))
        with mock.patch.object(fwlogger.getLogger(), 'info') as info:
            self.assertTrue(self.restore(config.SourceType.LOCAL_FOLDER, self.source))
        self.assertEqual(os.listdir(self.destination), ['file'])
        info.assert_any_call('Left out 1 sockets, pipes, devices or broken links. The first one: %s/pipe' % self.source)

    def testReportsWhatCannotBeRestored(self):
        # Folders are in the way of these, which also fails when run as root
        os.mkdir(os.path.join(self.source, 'folder'))
        os.symlink('folder', os.path.join(self.source, 'link'))
        os.makedirs(self.restored('link'))
        blocked = os.fsdecode(b'blocked-\xff')  # not valid UTF-8
        os.makedirs(self.restored('folder', blocked, blocked))
        for name in [blocked, 'a', 'z']:
            write(os.path.join(self.source, 'folder', name))
        self.assertFalse(self.restore(config.SourceType.LOCAL_FOLDER, self.source))
        self.assertEqual(len(self.errors), 1, self.errors)
        self.assertIn(self.restored('link'), self.errors[0])
        self.assertIn(self.restored('folder', 'blocked-\ufffd'), self.errors[0])
        # The rest is still restored, and nothing is left behind
        self.assertEqual(read(self.restored('folder', 'a')), 'new')
        self.assertEqual(read(self.restored('folder', 'z')), 'new')
        self.assertEqual(sorted(os.listdir(self.destination)), ['folder', 'link'])


class CopyTreeCallerTests(RestoreTestCase):
    def setUp(self):
        RestoreTestCase.setUp(self)
        write(os.path.join(self.source, 'file'))


class ArchiveTests(RestoreTestCase):
    def setUp(self):
        RestoreTestCase.setUp(self)
        self.archive = os.path.join(self.folder, 'backup.tar.gz')
        # The default of Python 3.14, so that older versions test the same
        patcher = mock.patch.object(tarfile.TarFile, 'extraction_filter', staticmethod(tarfile.data_filter), create=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def addMember(self, fh, name, content=None, **attributes):
        member = tarfile.TarInfo(name)
        for attribute, value in attributes.items():
            setattr(member, attribute, value)
        if content is not None:
            member.size = len(content)
            content = io.BytesIO(content)
        fh.addfile(member, content)

    def testReportsTheCurrentFile(self):
        with tarfile.open(self.archive, 'w:gz') as fh:
            self.addMember(fh, 'folder', type=tarfile.DIRTYPE, mode=0o755)
            self.addMember(fh, 'folder/file', b'new')
        self.assertTrue(self.restore(config.SourceType.LOCAL_ARCHIVE, self.archive))
        # Python may come back to the folders at the end, to set their dates
        self.assertEqual(self.paths[:3], [None, self.restored('folder'), self.restored('folder', 'file')])

    def testLinksAndPermissions(self):
        links = {'absolute': '/usr', 'outside': '../../elsewhere', 'broken': 'missing'}
        with tarfile.open(self.archive, 'w:gz') as fh:
            for name, target in links.items():
                self.addMember(fh, name, type=tarfile.SYMTYPE, linkname=target)
            self.addMember(fh, 'file', b'new', mode=0o2664)
            self.addMember(fh, 'hard', type=tarfile.LNKTYPE, linkname='file', mode=0o2664)
        # The second restore finds the links from the first in its place
        for sourceType in [config.SourceType.SET, config.SourceType.LOCAL_ARCHIVE]:
            with self.subTest(sourceType):
                self.assertTrue(self.restore(sourceType, self.archive), self.errors)
                self.assertEqual({name: os.readlink(self.restored(name)) for name in links}, links)
                self.assertEqual(read(self.restored('file')), 'new')
                self.assertEqual(stat.S_IMODE(os.stat(self.restored('file')).st_mode), 0o2664)
                self.assertTrue(os.path.samefile(self.restored('file'), self.restored('hard')))

    def testReadOnlyFilesAreReplaced(self):
        # Such as from an earlier restore. Only root could write to these.
        modes = {'open': 0o755, 'open/secret': 0o400, 'locked': 0o500, 'locked/file': 0o444, 'last': 0o644}
        for name, mode in modes.items():
            path = os.path.join(self.source, name)
            if name in ('open', 'locked'):
                os.mkdir(path)
            else:
                write(path)
        for name, mode in reversed(modes.items()):
            os.utime(os.path.join(self.source, name), (OLD, OLD))
            os.chmod(os.path.join(self.source, name), mode)
        with tarfile.open(self.archive, 'w:gz') as fh:
            for name in modes:
                fh.add(os.path.join(self.source, name), name, recursive=False)
        for attempt in ['first', 'second']:
            with self.subTest(attempt):
                self.assertTrue(self.restore(config.SourceType.LOCAL_ARCHIVE, self.archive), self.errors)
                self.assertRestored(modes)
                for name in ['open/secret', 'locked/file', 'last']:
                    self.assertEqual(read(self.restored(name)), 'new')
                os.remove(self.restored('last'))

    def testReplacedFilesAreNotWrittenThrough(self):
        # A hard link to a file elsewhere, and a link to another restored file
        outside = os.path.join(self.folder, 'outside')
        write(outside, 'old')
        os.link(outside, self.restored('hard'))
        write(self.restored('other'), 'old')
        os.symlink('other', self.restored('link'))
        with tarfile.open(self.archive, 'w:gz') as fh:
            for name in ['hard', 'link']:
                self.addMember(fh, name, b'new', mode=0o644)
        self.assertTrue(self.restore(config.SourceType.LOCAL_ARCHIVE, self.archive), self.errors)
        self.assertEqual([read(self.restored(name)) for name in ['hard', 'link']], ['new', 'new'])
        self.assertEqual([read(outside), read(self.restored('other'))], ['old', 'old'])

    def testHardLinksWithoutSupportForThem(self):
        # Like on FAT: the file is extracted twice
        with tarfile.open(self.archive, 'w:gz') as fh:
            self.addMember(fh, 'file', b'new', mode=0o644)
            self.addMember(fh, 'hard', type=tarfile.LNKTYPE, linkname='file', mode=0o644)
        with mock.patch('os.link', side_effect=PermissionError(1, 'Operation not permitted')):
            self.assertTrue(self.restore(config.SourceType.LOCAL_ARCHIVE, self.archive), self.errors)
        self.assertEqual([read(self.restored(name)) for name in ['file', 'hard']], ['new', 'new'])

    def testNothingIsWrittenOutsideTheDestination(self):
        outside = os.path.join(self.folder, 'outside')
        write(outside, 'old')
        members = {
            'parent': [{'name': '../outside', 'content': b'new'}],
            'symlink': [{'name': 'link', 'type': tarfile.SYMTYPE, 'linkname': self.folder},
                        {'name': 'link/outside', 'content': b'new'}],
            'symlink in a symlink': [{'name': 'folder', 'type': tarfile.SYMTYPE, 'linkname': self.folder},
                                     {'name': 'folder/outside', 'type': tarfile.SYMTYPE, 'linkname': 'x'}],
            'hard link': [{'name': 'link', 'type': tarfile.LNKTYPE, 'linkname': '../outside'},
                          {'name': 'link', 'content': b'new'}]}
        for name, attributes in members.items():
            with self.subTest(name):
                with tarfile.open(self.archive, 'w:gz') as fh:
                    for member in attributes:
                        self.addMember(fh, **member)
                self.assertFalse(self.restore(config.SourceType.LOCAL_ARCHIVE, self.archive))
                self.assertEqual(read(outside), 'old')

    def testReplacedFolderLinksAreCheckedAgain(self):
        # The folder of the first file is fine, until the archive replaces the
        # link from an earlier restore with one that leads elsewhere
        outside = os.path.join(self.folder, 'outside')
        write(outside, 'old')
        os.mkdir(self.restored('folder'))
        os.symlink('folder', self.restored('link'))
        with tarfile.open(self.archive, 'w:gz') as fh:
            self.addMember(fh, 'link/file', b'new')
            self.addMember(fh, 'link', type=tarfile.SYMTYPE, linkname=self.folder)
            self.addMember(fh, 'link/outside', b'new')
        self.assertFalse(self.restore(config.SourceType.LOCAL_ARCHIVE, self.archive))
        self.assertEqual(read(self.restored('folder', 'file')), 'new')
        self.assertEqual(os.readlink(self.restored('link')), self.folder)
        self.assertEqual(read(outside), 'old')

    def testFoldersAreLookedUpOnce(self):
        # Doing it for each file took longer than extracting small files
        with tarfile.open(self.archive, 'w:gz') as fh:
            self.addMember(fh, 'folder', type=tarfile.DIRTYPE, mode=0o755)
            for number in range(20):
                self.addMember(fh, 'folder/%i' % number, b'new')
        with mock.patch.object(tarfile, 'tar_filter', wraps=tarfile.tar_filter) as tarFilter:
            self.assertTrue(self.restore(config.SourceType.LOCAL_ARCHIVE, self.archive), self.errors)
        self.assertEqual(tarFilter.call_count, 2)  # the destination, and the folder in it


class CancelTests(RestoreTestCase):
    def cancelAt(self, sourceType, source, call):
        """Runs a restore that is cancelled when it checks for that the given
        number of times. Returns the names that were restored"""
        settings = config.RestoreSettings(sourceType=sourceType, source=source, destination=self.destination)
        operation = restore.RestoreOperation(settings)
        ifCancel = operation.ifCancel
        calls = []

        def cancelLater():
            calls.append(1)
            if len(calls) == call:
                operation.cancelOperation()
            ifCancel()

        with mock.patch.object(operation, 'ifCancel', cancelLater):
            self.assertIs(operation.start(), Result.CANCELLED)
        self.assertEqual(self.errors, [])
        return sorted(os.listdir(self.destination))

    def testLocal(self):
        """It stops right away, and the files so far are complete"""
        names = ['a', 'b', 'c', 'd']
        for name in names:
            write(os.path.join(self.source, name))
        archive = os.path.join(self.folder, 'backup.tar.gz')
        with tarfile.open(archive, 'w:gz') as fh:
            for name in names:
                fh.add(os.path.join(self.source, name), name)
        for sourceType, source in [(config.SourceType.LOCAL_FOLDER, self.source), (config.SourceType.SET, self.source), (config.SourceType.LOCAL_ARCHIVE, archive), (config.SourceType.SET, archive)]:
            for call, count in [(1, 0), (2, 0), (4, 2)]:  # the first one is before any file
                with self.subTest(sourceType=sourceType, source=source, call=call):
                    shutil.rmtree(self.destination)
                    os.mkdir(self.destination)
                    restored = self.cancelAt(sourceType, source, call)
                    self.assertEqual(len(restored), count)
                    self.assertEqual({read(self.restored(name)) for name in restored} - {'new'}, set())
        self.assertEqual(sorted(os.listdir(self.source)), names)
        self.assertTrue(os.path.exists(archive))
