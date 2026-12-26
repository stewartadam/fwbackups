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
Tests that exclusions leave out what they match, and nothing else.

Needs tar and rsync, but no network and no SSH server.
"""
import os
import shutil
import tarfile
import tempfile
import unittest
from unittest import mock

from fwbackups import config
from fwbackups import const as constants
from fwbackups.operations import backup

SCRATCH = tempfile.mkdtemp(prefix='fwbackups-test-')
SOURCE = os.path.join(SCRATCH, 'source')
CANARY = os.path.join(SCRATCH, 'canary')
ENGINES = ['rsync', 'tar', 'tar.gz', 'tar.bz2']
FILES = {'keep.txt', 'a.log', 'sub/b.log', 'sub/c.txt', 'cache/d', '$HOME', "it's", 'say "hi"',
         'two words', '`touch canary`'}


def setUpModule():
    for name in FILES:
        path = os.path.join(SOURCE, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w') as fh:
            fh.write(name)


def tearDownModule():
    shutil.rmtree(SCRATCH)


class ExclusionTests(unittest.TestCase):
    def backUp(self, engine, excludes):
        """Runs a backup of SOURCE. Returns the names of the files in it"""
        destination = tempfile.mkdtemp(dir=SCRATCH)
        options = {'BackupHidden': 1, 'CommandAfter': '', 'CommandBefore': '',
                   'Destination': destination, 'DestinationType': 'local', 'DiskInfoToFile': 0,
                   'Enabled': 1, 'Engine': engine, 'Excludes': excludes, 'FollowLinks': 0,
                   'Incremental': 0, 'Nice': 0, 'OldToKeep': 0, 'PkgListsToFile': 0,
                   'Recursive': 1, 'RemoteFolder': '', 'RemoteHost': '', 'RemotePassword': '',
                   'RemotePort': 22, 'RemoteUsername': '', 'Sparse': 0, 'SingleFilesystem': 0}
        path = os.path.join(constants.SETLOC, 'docs.conf')
        config.BackupSetConf(path, create=True).save([SOURCE], options, {'Custom': 'False', 'Entry': '0 0 * 1 0'})
        self.assertTrue(backup.SetBackupOperation(path).start())
        [name] = os.listdir(destination)
        self.assertTrue(name.startswith('Backup-docs-'), name)
        result = os.path.join(destination, name)
        if engine == 'rsync':
            files = [os.path.join(folder, file) for folder, _, names in os.walk(result) for file in names]
            return {os.path.relpath(file, result + SOURCE) for file in files}
        with tarfile.open(result) as archive:
            return {os.path.relpath('/' + member.name, SOURCE) for member in archive if member.isfile()}

    def check(self, excludes, excluded):
        for engine in ENGINES:
            with self.subTest(engine=engine):
                self.assertEqual(self.backUp(engine, excludes), FILES - excluded)

    def test_blank_lines(self):
        """Blank lines exclude nothing, and the other lines still count"""
        self.check('\n*.log\n\n  \ncache\n', {'a.log', 'sub/b.log', 'cache/d'})

    def test_wildcards_and_paths(self):
        self.check('[ab].lo?\n%s/sub/*' % SOURCE, {'a.log', 'sub/b.log', 'sub/c.txt'})

    def test_wildcards_and_slashes(self):
        """Only ** goes into subfolders"""
        self.check('%s/*.log' % SOURCE, {'a.log'})
        self.check('%s/**.log' % SOURCE, {'a.log', 'sub/b.log'})
        self.check('%s/**.log\n%s/*.txt' % (SOURCE, SOURCE), {'a.log', 'sub/b.log', 'keep.txt'})
        self.check('%s/sub?b.log' % SOURCE, set())

    def test_tar_of_macos(self):
        """It doesn't know the options about slashes"""
        with mock.patch.object(constants, 'DARWIN', True):
            self.assertEqual(backup.tarExcludes(['*.log', '**.txt']), ['--exclude=*.log', '--exclude=**.txt'])

    def test_shell_characters(self):
        """The shell doesn't expand, run or unquote anything in a pattern"""
        self.check('$HOME\nit\'s\nsay "hi"\ntwo words\n`touch canary`\n$(touch %s)' % CANARY,
                   {'$HOME', "it's", 'say "hi"', 'two words', '`touch canary`'})
        self.assertFalse(os.path.exists(CANARY))
