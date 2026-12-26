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
Tests that archives which interrupted backups left in the temporary folder are
removed, but not those of backups that are still running.
"""
import errno
import fcntl
import os
import tempfile
import unittest
from unittest import mock

from fwbackups import config
from fwbackups import const as constants
from fwbackups.operations import backup

DATE = '2026-01-01_10-00'


class LeftoverTests(unittest.TestCase):
    def setUp(self):
        config._setupConf()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        otherFolder = os.path.join(folder.name, 'other')
        os.mkdir(otherFolder)
        self.folder = backup.createOwnTempFolder(folder.name)
        self.other = backup.createOwnTempFolder(otherFolder)
        for patcher in [mock.patch.object(backup.BackupOperation, 'getStagingFolder', return_value=folder.name),
                        mock.patch.object(tempfile, 'tempdir', folder.name),
                        mock.patch.object(backup, 'LARGE_TEMP_FOLDER', otherFolder)]:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.logger = mock.MagicMock()

    def add(self, *names):
        for name in names:
            with open(os.path.join(self.folder, name), 'w') as fh:
                fh.write('data')

    def clean(self):
        """Removes the leftovers and returns the names of the files that stay"""
        backup.removeLeftoverArchives(self.logger)
        return sorted(os.listdir(self.folder))

    def levels(self):
        return [call.args[0] for call in self.logger.logmsg.call_args_list]

    def lock(self, path, kind=fcntl.LOCK_EX):
        lockFile = open(path, 'w')
        self.addCleanup(lockFile.close)
        fcntl.flock(lockFile, kind)

    def test_removes_leftovers_of_sets_and_one_time_backups(self):
        self.add('Incomplete-Backup-docs-%s.tar' % DATE, 'Incomplete-Backup-my - set-%s.tar.gz' % DATE,
                 'Incomplete-Backup-OneTime-%s.tar.bz2' % DATE)
        self.assertEqual(self.clean(), [])
        self.assertEqual(self.levels(), ['INFO'] * 3)

    def test_looks_in_every_folder_that_backups_use(self):
        self.add('Incomplete-Backup-docs-%s.tar' % DATE, os.path.join(self.other, 'Incomplete-Backup-docs-%s.tar' % DATE))
        self.assertEqual(self.clean(), [])
        self.assertEqual(os.listdir(self.other), [])

    def test_keeps_everything_else(self):
        # Without an extension it is a folder of an rsync backup, which can be continued
        others = ['Backup-docs-%s.tar' % DATE, 'Partial-Backup-docs-%s.tar' % DATE, 'Incomplete-Backup-docs-%s' % DATE,
                  'Incomplete-Backup-docs.tar', 'Incomplete-Backup-docs-%s.tar.xz' % DATE, 'notes.tar']
        self.add(*others)
        folder = 'Incomplete-Backup-folder-%s.tar' % DATE
        link = 'Incomplete-Backup-link-%s.tar' % DATE
        os.mkdir(os.path.join(self.folder, folder))
        os.symlink('notes.tar', os.path.join(self.folder, link))
        self.assertEqual(self.clean(), sorted([*others, folder, link]))

    def test_keeps_files_of_other_users(self):
        name = 'Incomplete-Backup-docs-%s.tar' % DATE
        self.add(name)
        with mock.patch.object(constants, 'UID', constants.UID + 1):
            self.assertEqual(self.clean(), [name])

    def test_keeps_files_outside_of_its_own_folder(self):
        # They are the user's own, also if the folder is a link to them
        name = 'Incomplete-Backup-docs-%s.tar' % DATE
        documents = os.path.join(os.path.dirname(self.other), 'documents')
        os.mkdir(documents)
        paths = [os.path.join(folder, name) for folder in [os.path.dirname(self.folder), documents]]
        self.add(*paths)
        os.rmdir(self.other)
        os.symlink(documents, self.other)
        self.clean()
        self.assertEqual([path for path in paths if not os.path.exists(path)], [])

    def test_keeps_archives_of_running_sets(self):
        running = 'Incomplete-Backup-docs-%s.tar' % DATE
        self.add(running, 'Incomplete-Backup-docs-old-%s.tar' % DATE)
        self.lock(constants.LOC / '.docs.lock')
        self.assertEqual(self.clean(), [running])

    def test_keeps_archives_while_a_one_time_backup_runs(self):
        name = 'Incomplete-Backup-OneTime-%s.tar' % DATE
        self.add(name)
        onetime = config.OneTimeConf(constants.ONETIMELOC, True)
        onetime.save([], {**onetime.getOptions(), 'SingleFilesystem': 0})
        operations = [backup.OneTimeBackupOperation(constants.ONETIMELOC, mock.MagicMock()) for _i in range(2)]
        remaining = []

        def makeBackup():
            if len(operations) > 1:  # start another one during the first
                operations.pop().start()
            remaining.append(self.clean())
            return True

        with mock.patch.object(backup.OneTimeBackupOperation, 'makeBackup', side_effect=makeBackup):
            operations[0].start()
        self.assertEqual(remaining, [[name], [name]])
        self.assertEqual(self.clean(), [])

    def test_removes_nothing_without_lock_support(self):
        name = 'Incomplete-Backup-docs-%s.tar' % DATE
        self.add(name)
        with mock.patch('fcntl.flock', side_effect=OSError(errno.ENOLCK, 'No locks available')):
            self.assertEqual(self.clean(), [name])

    def test_errors_are_only_logged(self):
        name = 'Incomplete-Backup-docs-%s.tar' % DATE
        self.add(name)
        with mock.patch.object(backup.os, 'remove', side_effect=PermissionError(errno.EACCES, 'Permission denied')):
            self.assertEqual(self.clean(), [name])
        self.assertEqual(self.levels(), ['WARNING'])
        with mock.patch.object(backup.os, 'listdir', side_effect=FileNotFoundError(errno.ENOENT, 'No such file')):
            backup.removeLeftoverArchives(self.logger)
