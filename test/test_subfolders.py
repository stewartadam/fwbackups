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
Tests that a backup without subfolders has the files directly in each folder.

Needs tar and rsync, but no network and no SSH server. Everything is written to
a temporary folder.
"""
import os
import shutil
import tarfile
import tempfile
import unittest

from fwbackups import config
from fwbackups import const as constants
from fwbackups.operations import backup

SCRATCH = tempfile.mkdtemp(prefix='fwbackups-test-')
ENGINES = ['rsync', 'tar', 'tar.gz', 'tar.bz2']


def create(folder, *names):
    """Creates files in the folder, and the folders they are in"""
    for name in names:
        path = os.path.join(folder, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w') as fh:
            fh.write(name)


def tearDownModule():
    shutil.rmtree(SCRATCH)


class SubfolderTests(unittest.TestCase):
    def setUp(self):
        self.source = tempfile.mkdtemp(dir=SCRATCH)
        self.destination = tempfile.mkdtemp(dir=SCRATCH)

    def backUp(self, engine, paths=None, **options):
        """Runs a backup, of the source folder by default. Returns the relative
        paths of everything in it that comes from the source folder"""
        shutil.rmtree(self.destination)
        os.mkdir(self.destination)
        return self.backUpAgain(engine, paths, **options)

    def backUpAgain(self, engine, paths=None, **options):
        """Like backUp(), but keeps the earlier backups"""
        options = {'BackupHidden': 1, 'CommandAfter': '', 'CommandBefore': '',
                   'Destination': self.destination, 'DestinationType': 'local', 'DiskInfoToFile': 0,
                   'Enabled': 1, 'Engine': engine, 'Excludes': '', 'FollowLinks': 0,
                   'Incremental': 0, 'Nice': 0, 'OldToKeep': 0, 'PkgListsToFile': 0,
                   'Recursive': 0, 'RemoteFolder': '', 'RemoteHost': '', 'RemotePassword': '',
                   'RemotePort': 22, 'RemoteUsername': '', 'Sparse': 0, 'SingleFilesystem': 0, **options}
        path = os.path.join(constants.SETLOC, 'docs.conf')
        config.BackupSetConf(path, create=True).save(paths or [self.source], options, {'Custom': 'False', 'Entry': '0 0 * 1 0'})
        self.assertTrue(backup.SetBackupOperation(path).start())
        [name] = os.listdir(self.destination)
        self.assertTrue(name.startswith('Backup-docs-'), name)
        result = os.path.join(self.destination, name)
        if engine == 'rsync':
            found = [os.path.join(folder, item)[len(result):] for folder, folders, files in os.walk(result)
                     for item in folders + files]
        else:
            with tarfile.open(result) as archive:
                found = ['/' + member.name for member in archive]
            self.assertEqual(len(found), len(set(found)), 'files are in the archive twice')
        return {os.path.relpath(item, self.source) for item in found if item.startswith(self.source + '/')}

    def check(self, expected, **options):
        for engine in ENGINES:
            with self.subTest(engine=engine):
                self.assertEqual(self.backUp(engine, **options), expected)

    def test_files_directly_in_folder(self):
        create(self.source, 'a.txt', '.hidden', 'sub/b.txt', 'sub/deep/c.txt', '.config/d')
        self.check({'a.txt', '.hidden'})
        self.check({'a.txt'}, BackupHidden=0)
        self.check({'.hidden'}, Excludes='*.txt')

    def test_with_subfolders(self):
        create(self.source, 'a.txt', 'sub/b.txt')
        self.check({'a.txt', 'sub', 'sub/b.txt'}, Recursive=1)

    def test_several_paths(self):
        """Files and folders inside another chosen folder can be chosen too"""
        create(self.source, 'a.txt', 'one/b.txt', 'one/no/c.txt', 'two/d.txt', 'two/no.txt')
        for paths in [['', 'one', 'two/d.txt'], ['two/d.txt', 'one', '']]:
            # rsync also creates the folder that a chosen file is in
            paths = [os.path.join(self.source, path).rstrip('/') for path in paths]
            for engine in ENGINES:
                with self.subTest(engine=engine, paths=paths):
                    self.assertEqual(self.backUp(engine, paths) - {'two'},
                                     {'a.txt', 'one', 'one/b.txt', 'two/d.txt'})

    def test_special_characters(self):
        """In file names as well as in the name of the chosen folder"""
        names = {"it's", 'two words', 'new\nline', '$HOME', '-v', 'back\\slash', '[x]*?', 'caf\u00e9'}
        folders = names - {'new\nline'}  # a set can't have such a path
        for folder in folders:
            create(os.path.join(self.source, folder), *names, 'sub/no.txt')
        self.check(folders | {folder + '/' + name for folder in folders for name in names},
                   paths=[os.path.join(self.source, folder) for folder in sorted(folders)])

    def test_unusual_rsync_paths(self):
        """rsync only uses the part after /./ as the name in the backup"""
        create(self.source, 'a.txt', 'sub/b.txt')
        parent, name = os.path.split(self.source)
        for path in [parent + '/./' + name, self.source + '/./', self.source + '/', self.source + '/.']:
            with self.subTest(path=path):
                self.backUp('rsync', [path])
                files = [file for _, _, files in os.walk(self.destination) for file in files]
                self.assertEqual(files, ['a.txt'])

    def test_links(self):
        """A link to a folder is a file, unless links are followed"""
        create(self.source, 'a.txt', 'sub/b.txt')
        os.symlink('a.txt', os.path.join(self.source, 'file link'))
        os.symlink('sub', os.path.join(self.source, 'folder link'))
        self.check({'a.txt', 'file link', 'folder link'})
        self.check({'a.txt', 'file link'}, FollowLinks=1)

    def test_many_files(self):
        """More files than fit on a command line"""
        names = {'%s%i' % ('x' * 200, number) for number in range(1000)}
        create(self.source, *names)
        self.check(names)

    def test_incremental(self):
        """Files that were deleted disappear from an incremental backup"""
        create(self.source, 'a.txt', 'b.txt', 'sub/c.txt')
        self.assertEqual(self.backUp('rsync', Incremental=1), {'a.txt', 'b.txt'})
        os.remove(os.path.join(self.source, 'b.txt'))
        create(self.source, 'new.txt')
        self.assertEqual(self.backUpAgain('rsync', Incremental=1), {'a.txt', 'new.txt'})
