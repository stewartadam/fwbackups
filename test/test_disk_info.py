#!/usr/bin/python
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
Tests that a backup says so when it could not get the disk information.

Needs tar, but no root permissions: a stand-in replaces fdisk.
"""
import glob
import os
import shutil
import tarfile
import tempfile
import unittest
from unittest import mock

from fwbackups import config
from fwbackups import const as constants
from fwbackups.operations import backup

WARNING = 'Could not get the disk information'


class DiskInfoTests(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.mkdtemp(prefix='fwbackups-test-')
        self.addCleanup(shutil.rmtree, self.scratch)
        self.source = os.path.join(self.scratch, 'source')
        self.destination = os.path.join(self.scratch, 'destination')
        os.mkdir(self.source)
        os.mkdir(self.destination)

    def backUp(self, path):
        """Runs a backup with the given PATH. Returns the disk information in
        it, and the warnings that were logged."""
        options = {'BackupHidden': 1, 'CommandAfter': '', 'CommandBefore': '',
                   'Destination': self.destination, 'DestinationType': 'local', 'DiskInfoToFile': 1,
                   'Enabled': 1, 'Engine': 'tar', 'Excludes': '', 'FollowLinks': 0,
                   'Incremental': 0, 'Nice': 0, 'OldToKeep': 0, 'PkgListsToFile': 0,
                   'Recursive': 1, 'RemoteFolder': '', 'RemoteHost': '', 'RemotePassword': '',
                   'RemotePort': 22, 'RemoteUsername': '', 'Sparse': 0, 'SingleFilesystem': 0}
        setPath = os.path.join(constants.SETLOC, 'diskinfo.conf')
        config.BackupSetConf(setPath, create=True).save([self.source], options, {'Custom': 'False', 'Entry': '0 0 * 1 0'})
        self.addCleanup(os.remove, setPath)
        with mock.patch.dict(os.environ, {'PATH': path}):
            operation = backup.SetBackupOperation(setPath)
            with mock.patch.object(operation.logger, 'logmsg', wraps=operation.logger.logmsg) as logmsg:
                self.assertTrue(operation.start())  # the rest of the backup is fine
        warnings = [call.args[1] for call in logmsg.call_args_list if call.args[0] == 'WARNING']
        [archive] = glob.glob(os.path.join(self.destination, 'Backup-diskinfo-*.tar'))
        with tarfile.open(archive) as tar:
            [member] = [member for member in tar.getmembers() if 'Disk Information' in member.name]
            return tar.extractfile(member).read().decode(), warnings

    def fakeFdisk(self, script):
        """Returns a PATH on which fdisk is the given shell script"""
        path = os.path.join(self.scratch, 'fdisk')
        with open(path, 'w') as fh:
            fh.write('#!/bin/sh\n%s\n' % script)
        os.chmod(path, 0o755)
        return self.scratch + os.pathsep + os.environ['PATH']

    def test_saved(self):
        """An error for one disk, such as an empty card reader, is no reason to warn"""
        info, warnings = self.backUp(self.fakeFdisk('echo "Disk /dev/sda: 1 GiB"; echo "cannot open /dev/sdb" >&2'))
        self.assertEqual(info, 'Disk /dev/sda: 1 GiB\n')
        self.assertEqual(warnings, [])

    def test_not_permitted(self):
        """fdisk exits with status 0 even if it could not read any disk"""
        info, warnings = self.backUp(self.fakeFdisk('for i in a b; do echo "fdisk: cannot open /dev/sd$i: Permission denied" >&2; done'))
        self.assertEqual(info, '')
        self.assertEqual(len(warnings), 1)
        self.assertIn(WARNING, warnings[0])
        self.assertTrue(warnings[0].endswith('fdisk: cannot open /dev/sda: Permission denied'), warnings[0])

    def test_no_disks(self):
        info, warnings = self.backUp(self.fakeFdisk('exit 0'))
        self.assertEqual(info, '')
        self.assertEqual(len(warnings), 1)
        self.assertIn(WARNING, warnings[0])

    @unittest.skipUnless(os.path.exists('/usr/sbin/fdisk'), 'needs fdisk')
    def test_path_from_cron(self):
        """cron's PATH doesn't have the folder that fdisk is in"""
        warnings = self.backUp('/usr/bin:/bin')[1]
        self.assertNotIn('not found', ''.join(warnings))


if __name__ == '__main__':
    unittest.main()
