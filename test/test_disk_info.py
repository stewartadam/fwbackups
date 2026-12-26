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
Tests that a backup has the disk layout, also without root permissions, and that
the log says so if it could not be saved.

Needs tar and rsync, but no root permissions: stand-ins replace lsblk and fdisk.
"""
import glob
import json
import os
import shutil
import stat
import tarfile
import tempfile
import unittest
from unittest import mock

from fwbackups import config, diskinfo, fwlogger
from fwbackups import const as constants
from fwbackups.operations import backup

# Prints one partition, with the requested columns. Exits like the real one does if
# it doesn't have a column: older versions also print those that follow it.
LSBLK = """
case "$*" in *--json*) json=1;; esac
for columns; do :; done
for missing in %s; do
    case ",$columns," in
        *,$missing,*) rest=",$columns"; echo "lsblk: unknown column: $missing${rest#*,$missing}" >&2; exit 1;;
    esac
done
if [ -z "$json" ]; then echo "$columns"; exit; fi
case ",$columns," in *,START,*) start='"start": 2048,';; esac
echo '{"blockdevices": [{"name": "sda", "kname": "sda", "size": 9, '"$start"'
      "children": [{"name": "sda1", '"$start"' "kname": "sda1", "label": "Büro"}]}]}'
"""
FDISK = 'echo "Disk /dev/sda: 1 GiB"; echo "cannot open /dev/sdb" >&2'
NOT_PERMITTED = 'for i in a b; do echo "fdisk: cannot open /dev/sd$i: Permission denied" >&2; done'


class DiskInfoTestCase(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.mkdtemp(prefix='fwbackups-test-')
        self.addCleanup(shutil.rmtree, self.scratch)
        self.path = self.scratch + os.pathsep + os.environ['PATH']

    def fake(self, tool, script):
        """Replaces a tool with the given shell script"""
        path = os.path.join(self.scratch, tool)
        with open(path, 'w') as fh:
            fh.write('#!/bin/sh\n%s\n' % script)
        os.chmod(path, 0o755)

    def asUser(self, uid):
        patcher = mock.patch.object(constants, 'UID', uid)
        patcher.start()
        self.addCleanup(patcher.stop)


class SaveTests(DiskInfoTestCase):
    def save(self):
        """Returns the saved files as {name: content}, and the problems"""
        folder = tempfile.mkdtemp(dir=self.scratch)
        paths, problems, self.saved = diskinfo.save(folder, {'PATH': self.path})
        self.assertCountEqual(paths, [os.path.join(folder, name) for name in os.listdir(folder)])
        files = {}
        for path in paths:
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
            with open(path, encoding='utf-8') as fh:
                files[os.path.basename(path)] = fh.read()
        return files, problems

    def test_normal_user(self):
        self.asUser(1000)
        self.fake('lsblk', LSBLK % '')
        self.fake('fdisk', FDISK)
        files, problems = self.save()
        self.assertCountEqual(files, ['Disk Information (lsblk).json', 'Disk Information (lsblk).txt'])
        self.assertEqual(problems, [])
        [disk] = json.loads(files['Disk Information (lsblk).json'])['blockdevices']
        self.assertEqual(disk['children'][0]['start'], 2048)
        self.assertIn('Büro', files['Disk Information (lsblk).json'])
        self.assertEqual(files['Disk Information (lsblk).txt'], ','.join(diskinfo.TEXT_COLUMNS) + '\n')

    def test_root_also_gets_fdisk(self):
        """An error for one disk, such as an empty card reader, is not a problem"""
        self.asUser(0)
        self.fake('lsblk', LSBLK % '')
        self.fake('fdisk', FDISK)
        files, problems = self.save()
        self.assertCountEqual(files, ['Disk Information (lsblk).json', 'Disk Information (lsblk).txt', 'Disk Information (fdisk).txt'])
        self.assertEqual(files['Disk Information (fdisk).txt'], 'Disk /dev/sda: 1 GiB\n')
        self.assertEqual(problems, [])

    def test_older_lsblk(self):
        """Without START, the start of a partition comes from /sys"""
        self.asUser(1000)
        self.fake('lsblk', LSBLK % 'START MOUNTPOINTS PARTTYPENAME')
        sysfs = {'/sys/class/block/sda1/start': '4096\n'}
        realOpen = open

        def fakeOpen(path, *args, **kwargs):
            if str(path).startswith('/sys/'):
                if path not in sysfs:
                    raise FileNotFoundError(path)
                return mock.mock_open(read_data=sysfs[path])()
            return realOpen(path, *args, **kwargs)

        with mock.patch.object(diskinfo, 'open', fakeOpen, create=True):
            files, problems = self.save()
        self.assertEqual(problems, [])
        [disk] = json.loads(files['Disk Information (lsblk).json'])['blockdevices']
        self.assertIsNone(disk['start'])
        self.assertEqual(disk['children'][0]['start'], 4096)
        self.assertEqual(files['Disk Information (lsblk).txt'], 'NAME,SIZE,TYPE,FSTYPE,LABEL,UUID,MOUNTPOINT\n')

    def test_nothing_found(self):
        self.asUser(0)
        self.fake('lsblk', 'case "$*" in *--json*) echo \'{"blockdevices": []}\';; esac')
        self.fake('fdisk', NOT_PERMITTED)
        files, problems = self.save()
        self.assertFalse(self.saved)
        layout = json.loads(files['Disk Information (lsblk).json'])
        self.assertEqual(layout, {'blockdevices': [], 'error': 'fwbackups could not get this information from lsblk: no disks were found'})
        self.assertEqual(files['Disk Information (lsblk).txt'], 'fwbackups could not get this information from lsblk:\n\nno disks were found\n')
        # The file has all errors, but the log only the first
        self.assertEqual(files['Disk Information (fdisk).txt'], 'fwbackups could not get this information from fdisk:\n\n'
                         'fdisk: cannot open /dev/sda: Permission denied\nfdisk: cannot open /dev/sdb: Permission denied\n')
        self.assertEqual(problems, ['Disk Information (lsblk).json: no disks were found', 'Disk Information (lsblk).txt: no disks were found',
                                    'Disk Information (fdisk).txt: fdisk: cannot open /dev/sda: Permission denied'])

    def test_missing_lsblk(self):
        self.asUser(1000)
        self.path = self.scratch
        os.symlink(shutil.which('sh'), os.path.join(self.scratch, 'sh'))
        files = self.save()[0]
        self.assertFalse(self.saved)
        self.assertCountEqual(files, ['Disk Information (lsblk).json', 'Disk Information (lsblk).txt'])
        self.assertIn('not found', files['Disk Information (lsblk).txt'])
        self.assertIn('not found', json.loads(files['Disk Information (lsblk).json'])['error'])

    @unittest.skipUnless(os.path.exists('/usr/sbin/fdisk'), 'needs fdisk')
    def test_path_from_cron(self):
        """cron's PATH doesn't have the folder that fdisk is in"""
        self.asUser(0)
        self.path = '/usr/bin:/bin'
        self.assertNotIn('not found', ' '.join(self.save()[1]).replace('no disks were found', ''))


class BackupTests(DiskInfoTestCase):
    def backUp(self, engine='tar'):
        """Runs a backup of a set. Returns the path of the backup, and what was
        logged about the disk information as [(severity, message)]."""
        source = os.path.join(self.scratch, 'source')
        destination = os.path.join(self.scratch, 'destination')
        os.mkdir(source)
        os.mkdir(destination)
        options = {'BackupHidden': 1, 'CommandAfter': '', 'CommandBefore': '',
                   'Destination': destination, 'DestinationType': 'local', 'DiskInfoToFile': 1,
                   'Enabled': 1, 'Engine': engine, 'Excludes': '', 'FollowLinks': 0,
                   'Incremental': 0, 'Nice': 0, 'OldToKeep': 0, 'PkgListsToFile': 0,
                   'Recursive': 0, 'RemoteFolder': '', 'RemoteHost': '', 'RemotePassword': '',
                   'RemotePort': 22, 'RemoteUsername': '', 'Sparse': 0, 'SingleFilesystem': 0}
        setPath = os.path.join(constants.SETLOC, 'diskinfo.conf')
        config.BackupSetConf(setPath, create=True).save([source], options, {'Custom': 'False', 'Entry': '0 0 * 1 0'})
        self.addCleanup(os.remove, setPath)
        with mock.patch.dict(os.environ, {'PATH': self.path}):
            operation = backup.SetBackupOperation(setPath)
            messages = []
            handler = fwlogger.CallbackHandler(lambda record: messages.append((record.levelname, record.getMessage())))
            operation.logger.addHandler(handler)
            self.addCleanup(operation.logger.removeHandler, handler)
            self.assertTrue(operation.start())  # also if there is no disk information
        self.assertFalse(operation.listsPath and os.path.exists(operation.listsPath.split('/./')[0]))
        [path] = glob.glob(os.path.join(destination, 'Backup-diskinfo-*'))
        return path, [(severity, message) for severity, message in messages if 'disk information' in message]

    def test_archive(self):
        self.asUser(1000)
        self.fake('lsblk', LSBLK % '')
        path, messages = self.backUp()
        with tarfile.open(path) as tar:
            names = [name for name in tar.getnames() if 'Disk Information' in name]
        self.assertCountEqual(map(os.path.basename, names), ['Disk Information (lsblk).json', 'Disk Information (lsblk).txt'])
        self.assertEqual(messages, [])

    def test_folder(self):
        """Also without subfolders, although the files are in one"""
        self.asUser(1000)
        self.fake('lsblk', LSBLK % '')
        path, messages = self.backUp('rsync')
        files = glob.glob(path + '/Disk and Package Information (fwbackups)/*')
        self.assertCountEqual(map(os.path.basename, files), ['Disk Information (lsblk).json', 'Disk Information (lsblk).txt'])
        self.assertEqual(messages, [])

    def test_warning_if_nothing_was_saved(self):
        self.asUser(1000)
        self.fake('lsblk', 'echo "lsblk: broken" >&2; exit 1')
        path, [(severity, message)] = self.backUp()
        self.assertEqual(severity, 'WARNING')
        self.assertIn('Disk Information (lsblk).json: lsblk: broken', message)
        with tarfile.open(path) as tar:
            [member] = [member for member in tar.getmembers() if member.name.endswith('(lsblk).txt')]
            self.assertIn(b'lsblk: broken', tar.extractfile(member).read())

    def test_backup_succeeds_if_the_files_cannot_be_written(self):
        self.asUser(1000)
        self.fake('lsblk', LSBLK % '')
        full = OSError(28, 'No space left on device')
        with mock.patch.object(diskinfo.os, 'open', side_effect=full), self.subTest('files'):
            files, problems, saved = diskinfo.save(self.scratch, {'PATH': self.path})
            self.assertEqual((files, saved), ([], False))
            self.assertEqual(len(problems), 2)
        with mock.patch.object(backup.tempfile, 'mkdtemp', side_effect=full), self.subTest('folder'):
            path, [(severity, message)] = self.backUp()
            self.assertEqual(severity, 'WARNING')
            self.assertIn('No space left', message)
            self.assertTrue(os.path.basename(path).startswith('Backup-'))

    def test_no_warning_if_only_fdisk_failed(self):
        self.asUser(0)
        self.fake('lsblk', LSBLK % '')
        self.fake('fdisk', NOT_PERMITTED)
        [(severity, message)] = self.backUp()[1]
        self.assertEqual(severity, 'INFO')
        self.assertIn('Permission denied', message)


if __name__ == '__main__':
    unittest.main()
