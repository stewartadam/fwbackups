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
Tests file names that aren't plain ASCII, including ones that aren't valid UTF-8,
which Linux allows. Python keeps the odd bytes of those in a str as surrogates.

Run with: uv run pytest test/test_file_names.py
Needs tar and rsync, but no network and no SSH server. Everything is written to
a temporary folder.
"""
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

import fwbackups
from fwbackups import config, fwlogger, operations
from fwbackups import const as constants
from fwbackups.operations import backup, restore

NAMES = [os.fsdecode(name) for name in [b'plain', 'caf\u00e9'.encode(), 'cafe\u0301'.encode(), b'caf\xe9', b"it's \xff"]]


def canCreate(name):
    """Some filesystems, such as those of macOS, refuse names that aren't valid UTF-8"""
    with tempfile.TemporaryDirectory() as folder:
        try:
            os.mkdir(os.path.join(folder, name))
        except OSError:
            return False
    return True


@unittest.skipUnless(all(canCreate(name) for name in NAMES), 'the filesystem refuses these names')
class FileNameTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder)

    def test_commands(self):
        for name in NAMES:
            quoted = "'%s'" % fwbackups.escapeQuotes(name, 1)
            for command, shell in [(['printf', '%s', name], False), ("printf %s " + quoted, True)]:
                with self.subTest(name=ascii(name), shell=shell):
                    sub = fwbackups.executeSub(command, shell=shell, stdoutfd=subprocess.PIPE, text=False)
                    output, errors = sub.communicate()
                    self.assertEqual((sub.returncode, output, errors), (0, os.fsencode(name), b''))

    def test_missing_flatpak_spawn(self):
        """A program that isn't installed is an OSError, also for the one that
        runs commands outside of the Flatpak sandbox"""
        with mock.patch.object(constants, 'IS_FLATPAK', True), mock.patch('shutil.which', return_value=None), \
                mock.patch.dict(os.environ, PATH=self.folder):
            with self.assertRaises(OSError):
                fwbackups.executeSub(['true'])

    def test_destination_folder(self):
        operation = operations.Common(fwlogger.getLogger())
        for name in NAMES:
            with self.subTest(name=ascii(name)):
                path = os.path.join(self.folder, name)
                self.assertFalse(fwbackups.CheckPerms(path, mustExist=True))
                self.assertTrue(fwbackups.CheckPerms(path))
                with self.assertLogs(operation.logger, 'DEBUG'):  # keeps the names out of the log file
                    self.assertTrue(operation.prepareDestinationFolder(path))
                    self.assertTrue(os.path.isdir(path))
                    self.assertTrue(operation.prepareDestinationFolder(path))
                self.assertTrue(fwbackups.CheckPerms(path, mustExist=True))

    def test_backup_and_restore(self):
        source = os.path.join(self.folder, 'source')
        for folder in ['', *NAMES]:
            os.mkdir(os.path.join(source, folder))
            for name in NAMES:
                with open(os.path.join(source, folder, name + '.txt'), 'wb') as fh:
                    fh.write(os.fsencode(name))
        for engine in ['rsync', 'tar', 'tar.gz', 'tar.bz2']:
            for recursive in [0, 1]:
                with self.subTest(engine=engine, recursive=recursive):
                    expected = self.contents(source)
                    if not recursive:
                        expected = {path: text for path, text in expected.items() if '/' not in path}
                    self.assertEqual(self.backUpAndRestore(source, engine, recursive), expected)

    def contents(self, folder):
        """Returns what is in each file below the folder, by its relative path"""
        result = {}
        for parent, _folders, files in os.walk(folder):
            for name in files:
                path = os.path.join(parent, name)
                with open(path, 'rb') as fh:
                    result[os.path.relpath(path, folder)] = fh.read()
        return result

    def backUpAndRestore(self, source, engine, recursive):
        """Backs up the source folder, and returns the contents of the restored one"""
        folder = tempfile.mkdtemp(dir=self.folder)
        destination, restored = os.path.join(folder, 'backups'), os.path.join(folder, 'restored')
        path = os.path.join(constants.SETLOC, 'names.conf')
        conf = config.BackupSetConf(path, create=True)
        conf.save([source], {**conf.getOptions(), 'Destination': destination, 'Engine': engine, 'Recursive': recursive,
                             'PkgListsToFile': 0, 'DiskInfoToFile': 0}, {'Custom': 'False', 'Entry': '0 0 * * *'})
        self.assertTrue(backup.SetBackupOperation(path).start())
        [name] = os.listdir(destination)
        path = os.path.join(folder, 'restore.conf')
        config.RestoreConf(path, create=True).save({
            'SourceType': 'set', 'Source': os.path.join(destination, name), 'Destination': restored,
            'RemoteHost': '', 'RemotePort': 22, 'RemoteUsername': '', 'RemotePassword': '', 'RemoteSource': ''})
        self.assertTrue(restore.RestoreOperation(path).start())
        return self.contents(os.path.join(restored, source.lstrip('/')))


if __name__ == '__main__':
    unittest.main()
