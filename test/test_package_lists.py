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
"""
import os
import shutil
import tempfile
import unittest
from unittest import mock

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
        """Returns the lists that are created with the given PATH, as {start of the name: content}"""
        lists = {}
        with mock.patch.dict(os.environ, PATH=path):
            for file in backup.BackupOperation().createPkgLists():
                self.addCleanup(os.remove, file)
                with open(file) as fh:
                    lists[os.path.basename(file).split(' - ')[0]] = fh.read()
        return lists

    def test_installed_package_managers(self):
        self.fake(self.host, 'rpm', 'echo "rpm $*"')
        self.fake(self.host, 'pacman', 'echo "pacman $*"')
        self.assertEqual(self.packageLists(self.host), {'rpm': 'rpm -qa\n', 'Pacman': 'pacman -Qq\n'})
        self.fake(self.host, 'dpkg', 'echo "dpkg $*"')
        self.assertEqual(self.packageLists(self.host)['dpkg'], 'dpkg -l\n')

    def test_no_package_manager(self):
        self.assertEqual(self.packageLists(self.host), {})

    def test_flatpak_lists_the_packages_of_the_host(self):
        self.fake(self.host, 'dpkg', 'echo "dpkg $*"')
        self.fake(self.sandbox, 'rpm', 'echo sandbox')
        self.fake(self.sandbox, 'flatpak-spawn', FLATPAK_SPAWN % self.host)
        # exec looks for sh on the host
        os.symlink('/bin/sh', os.path.join(self.host, 'sh'))
        with mock.patch.object(constants, 'IS_FLATPAK', True):
            self.assertEqual(self.packageLists(self.sandbox), {'dpkg': 'dpkg -l\n'})


if __name__ == '__main__':
    unittest.main()
