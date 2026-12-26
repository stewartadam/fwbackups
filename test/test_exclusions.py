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
import tempfile
import unittest
from unittest import mock

from fwbackups import config
from fwbackups import const as constants
from fwbackups.operations import backup
from fwbackups.operations.restore import (
    tarfile,  # it can read zstd on all versions of Python
)

SCRATCH = tempfile.mkdtemp(prefix='fwbackups-test-')
SOURCE = os.path.join(SCRATCH, 'source')
CANARY = os.path.join(SCRATCH, 'canary')
ENGINES = ['rsync', 'tar', 'tar.gz', 'tar.bz2', 'tar.zst']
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
        options = config.SetOptions(
            destination=destination, engine=engine, excludes=excludes.split('\n'), oldToKeep=0, pkgListsToFile=False,
            singleFilesystem=False)
        path = os.path.join(constants.SETLOC, 'docs.conf')
        config.BackupSetConf(path, create=True).save([SOURCE], options, config.SetTimes(entry='0 0 * 1 0'))
        self.assertTrue(backup.SetBackupOperation(path).start())
        [name] = os.listdir(destination)
        self.assertTrue(name.startswith('Backup-docs-'), name)
        result = os.path.join(destination, name)
        if engine == 'rsync':
            files = [os.path.join(folder, file) for folder, _, names in os.walk(result) for file in names]
            return {os.path.relpath(file, result + SOURCE) for file in files}
        with tarfile.open(result) as archive:
            return {os.path.relpath('/' + member.name, SOURCE) for member in archive if member.isfile()}

    def check(self, excludes, excluded, extraInArchive=()):
        for engine in ENGINES:
            with self.subTest(engine=engine):
                expected = FILES - excluded
                if engine != 'rsync':
                    expected = expected.difference(extraInArchive)
                self.assertEqual(self.backUp(engine, excludes), expected)

    def test_blank_lines(self):
        """Blank lines exclude nothing, and the other lines still count"""
        self.check('\n*.log\n\n  \ncache\n', {'a.log', 'sub/b.log', 'cache/d'})

    def test_wildcards_and_paths(self):
        self.check('[ab].lo?\n%s/sub/*' % SOURCE, {'a.log', 'sub/b.log', 'sub/c.txt'})

    def test_wildcards_and_slashes(self):
        """The system tar of macOS always lets wildcards match slashes."""
        self.check('%s/*.log' % SOURCE, {'a.log'}, {'sub/b.log'} if constants.DARWIN else ())
        self.check('%s/**.log' % SOURCE, {'a.log', 'sub/b.log'})
        self.check('%s/**.log\n%s/*.txt' % (SOURCE, SOURCE), {'a.log', 'sub/b.log', 'keep.txt'},
                   {'sub/c.txt'} if constants.DARWIN else ())
        self.check('%s/sub?b.log' % SOURCE, set(), {'sub/b.log'} if constants.DARWIN else ())

    def test_mixed_wildcards_in_archives(self):
        """With ** on the same line, tar lets the other wildcards cross slashes too."""
        parent = os.path.dirname(SOURCE)
        self.check('%s/*/**.log' % parent, {'a.log', 'sub/b.log'})
        self.check('%s/*/sub/**.log' % os.path.dirname(parent), set(), {'sub/b.log'})
        self.check('%s/**/sub?b.log' % parent, set(), {'sub/b.log'})

    def test_tar_of_macos(self):
        """It doesn't know the options about slashes"""
        with mock.patch.object(constants, 'DARWIN', True):
            self.assertEqual(backup.tarExcludes(['*.log', '**.txt']), ['--exclude=*.log', '--exclude=**.txt'])

    def test_shell_characters(self):
        """The shell doesn't expand, run or unquote anything in a pattern"""
        self.check('$HOME\nit\'s\nsay "hi"\ntwo words\n`touch canary`\n$(touch %s)' % CANARY,
                   {'$HOME', "it's", 'say "hi"', 'two words', '`touch canary`'})
        self.assertFalse(os.path.exists(CANARY))
