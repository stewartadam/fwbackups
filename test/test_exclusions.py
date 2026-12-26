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
    def backUp(self, engine, excludes, recursive=True):
        """Runs a backup of SOURCE. Returns the names of the files in it"""
        destination = tempfile.mkdtemp(dir=SCRATCH)
        options = config.SetOptions(
            destination=destination, engine=engine, excludes=excludes.split('\n'), oldToKeep=0, pkgListsToFile=False,
            singleFilesystem=False, recursive=recursive)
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

    def test_mixed_wildcards(self):
        self.check('%s/*/**.log' % SOURCE, {'sub/b.log'})
        self.check('%s/**/s?b/*.log' % os.path.dirname(SOURCE), {'sub/b.log'})
        self.check('%s/**/sub?b.log' % os.path.dirname(SOURCE), set())
        self.check('%s/*/sub/**' % os.path.dirname(os.path.dirname(SOURCE)), set())
        self.check('%s/*/**.log\ncache\nsub' % SOURCE, {'cache/d', 'sub/b.log', 'sub/c.txt'})

    def test_mixed_without_subfolders(self):
        for engine in ENGINES:
            with self.subTest(engine=engine):
                found = self.backUp(engine, '%s/**/a.lo?' % os.path.dirname(SOURCE), recursive=False)
                self.assertEqual(found, {name for name in FILES if '/' not in name and name != 'a.log'})

    def test_failed_listing_is_not_a_success(self):
        operation = backup.BackupOperation(logger=mock.Mock())
        operation.options = config.SetOptions()
        operation.commandStatuses = []

        def run(command, **kwargs):
            if command[0] == 'find':
                kwargs['stdoutfd'].write(b'/readable\0')
                return 1, 'Permission denied'
            self.assertEqual(kwargs['stdinfd'].read(), b'/readable\0')
            return 0, ''

        with mock.patch.object(operation, 'runCommand', side_effect=run):
            self.assertFalse(operation.runBackupCommand(['tar'], SOURCE, ['find']))
        self.assertEqual(operation.commandStatuses, [0])

    def test_tar_of_macos(self):
        """It doesn't know the options about slashes"""
        with mock.patch.object(constants, 'DARWIN', True):
            self.assertEqual(backup.tarExcludes(['*.log', '**.txt']), ['--exclude=*.log', '--exclude=**.txt'])

    def test_shell_characters(self):
        """The shell doesn't expand, run or unquote anything in a pattern"""
        self.check('$HOME\nit\'s\nsay "hi"\ntwo words\n`touch canary`\n$(touch %s)' % CANARY,
                   {'$HOME', "it's", 'say "hi"', 'two words', '`touch canary`'})
        self.assertFalse(os.path.exists(CANARY))
