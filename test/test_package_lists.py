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
Tests which package lists are added to a backup. Stand-ins replace the package
managers and flatpak-spawn; test_flatpak.py does the same in a real Flatpak.

Needs tar.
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

# Runs the command with the host's programs, which the sandbox doesn't have
FLATPAK_SPAWN = """
while [ "${1#--}" != "$1" ]; do shift; done
PATH='%s' exec "$@"
"""


@unittest.skipIf(constants.IS_FLATPAK, 'replaces programs that run on the host')
class PackageListTests(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.mkdtemp(prefix='fwbackups-test-')
        self.addCleanup(shutil.rmtree, self.scratch)
        self.host = os.path.join(self.scratch, 'host')
        self.sandbox = os.path.join(self.scratch, 'sandbox')
        os.mkdir(self.host)
        os.mkdir(self.sandbox)

    def fake(self, folder, tool, script):
        path = os.path.join(folder, tool)
        with open(path, 'w') as fh:
            fh.write('#!/bin/sh\n%s\n' % script)
        os.chmod(path, 0o755)

    def packageLists(self, path):
        """Returns the lists that are created with the given PATH, as {start of
        the name: content}, and what was logged as [(severity, message)]"""
        lists = {}
        with mock.patch.dict(os.environ, PATH=path):
            operation = backup.BackupOperation()
            with mock.patch.object(operation.logger, 'logmsg') as logmsg:
                for file in operation.createPkgLists():
                    self.addCleanup(os.remove, file)
                    with open(file, encoding='utf-8') as fh:
                        lists[os.path.basename(file).split(' - ')[0]] = fh.read()
        return lists, [call.args for call in logmsg.call_args_list]

    def test_installed_package_managers(self):
        self.fake(self.host, 'rpm', 'echo "rpm $*"')
        self.fake(self.host, 'pacman', 'echo "pacman $*"')
        self.fake(self.host, 'dpkg', 'echo "dpkg $*"')
        self.assertEqual(self.packageLists(self.host), (
            {'rpm': 'rpm -qa\n', 'Pacman': 'pacman -Qq\n', 'dpkg': 'dpkg -l\n'}, []))

    def test_no_package_manager(self):
        lists, [(severity, message)] = self.packageLists(self.host)
        self.assertEqual(lists, {'Package list': 'fwbackups could not get this information from rpm, pacman, dpkg:\n\n'
                                                 'No supported package manager was found.\n'})
        self.assertEqual(severity, 'WARNING')
        self.assertIn('No supported package manager was found.', message)

    def test_failures(self):
        """The file has the error, after any packages that were listed before it"""
        notice = 'fwbackups could not get this information from rpm:\n\n'
        for script, content in [
                ('echo "error: one" >&2; echo two >&2; exit 1', notice + 'error: one\ntwo\n'),
                ('echo a-package; echo "error: one" >&2; exit 1', 'a-package\n\n' + notice + 'error: one\n'),
                ('exit 0', notice + 'It printed no packages (exit status 0).\n')]:
            with self.subTest(script=script):
                self.fake(self.host, 'rpm', script)
                lists, [(severity, message)] = self.packageLists(self.host)
                self.assertEqual(lists, {'rpm': content})
                self.assertEqual(severity, 'WARNING')
                self.assertIn('rpm: ', message)
                self.assertNotIn('two', message)

    def test_no_warning_if_another_package_manager_has_a_list(self):
        """Such as dpkg on Fedora, where it is only used to build packages"""
        self.fake(self.host, 'rpm', 'echo a-package')
        self.fake(self.host, 'dpkg', 'echo "no packages found" >&2; exit 1')
        lists, [(severity, _message)] = self.packageLists(self.host)
        self.assertEqual(lists['rpm'], 'a-package\n')
        self.assertIn('no packages found', lists['dpkg'])
        self.assertEqual(severity, 'INFO')

    def test_full_disk(self):
        with mock.patch('tempfile.mkstemp', side_effect=OSError(28, 'No space left on device')):
            lists, [(severity, message)] = self.packageLists(self.host)
        self.assertEqual((lists, severity), ({}, 'WARNING'))
        self.assertIn('No space left on device', message)

    def test_flatpak_lists_the_packages_of_the_host(self):
        self.fake(self.host, 'dpkg', 'echo "dpkg $*"')
        self.fake(self.sandbox, 'rpm', 'echo sandbox')
        self.fake(self.sandbox, 'flatpak-spawn', FLATPAK_SPAWN % self.host)
        # exec looks for sh on the host
        os.symlink('/bin/sh', os.path.join(self.host, 'sh'))
        with mock.patch.object(constants, 'IS_FLATPAK', True):
            self.assertEqual(self.packageLists(self.sandbox), ({'dpkg': 'dpkg -l\n'}, []))

    def test_flatpak_without_access_to_the_host(self):
        self.fake(self.sandbox, 'flatpak-spawn', 'echo "Portal call failed" >&2; exit 1')
        with mock.patch.object(constants, 'IS_FLATPAK', True):
            lists = self.packageLists(self.sandbox)[0]
            self.assertIn('Portal call failed', lists['Package list'])
            os.remove(os.path.join(self.sandbox, 'flatpak-spawn'))
            self.assertIn('flatpak-spawn', self.packageLists(self.sandbox)[0]['Package list'])

    def test_failure_does_not_make_the_backup_partial(self):
        source = os.path.join(self.scratch, 'source')
        destination = os.path.join(self.scratch, 'destination')
        os.mkdir(source)
        os.mkdir(destination)
        for tool in ['rpm', 'pacman', 'dpkg']:
            self.fake(self.host, tool, 'echo "%s is broken" >&2; exit 1' % tool)
        setPath = os.path.join(constants.SETLOC, 'lists.conf')
        conf = config.BackupSetConf(setPath, create=True)
        self.addCleanup(os.remove, setPath)
        conf.save([source], {**conf.getOptions(), 'Destination': destination, 'Engine': 'tar', 'PkgListsToFile': 1},
                  {'Custom': False, 'Entry': '0 0 * * *'})
        with mock.patch.dict(os.environ, PATH=self.host + os.pathsep + os.environ['PATH']):
            operation = backup.SetBackupOperation(setPath)
            self.assertTrue(operation.start())
        self.assertFalse(operation.partial)
        [path] = glob.glob(destination + '/Backup-lists-*.tar')
        with tarfile.open(path) as tar:
            [member] = [member for member in tar.getmembers() if 'rpm - Package list' in member.name]
            self.assertIn(b'rpm is broken', tar.extractfile(member).read())


if __name__ == '__main__':
    unittest.main()
