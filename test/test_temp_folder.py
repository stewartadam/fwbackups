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
Tests which folder is used for temporary files inside Flatpak. tar and rsync run on
the host there, so it must have the same path on the host. The host is a stand-in
here; test/flatpak.sh tries it in a real Flatpak.
"""
import os
import tempfile
import unittest
from unittest import mock

import fwbackups
from fwbackups import const as constants


class TempFolderTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.runtime = os.path.join(folder.name, 'run', 'app', 'com.example.App')
        self.cache = os.path.join(folder.name, 'cache')
        os.makedirs(self.runtime)
        self.environment = {'XDG_RUNTIME_DIR': os.path.join(folder.name, 'run'), 'XDG_CACHE_HOME': self.cache,
                            'FLATPAK_ID': 'com.example.App'}

    def tempFolder(self, flatpak=True, **execute):
        """Returns the TMPDIR that is set, or None"""
        with mock.patch.dict(os.environ, self.environment, clear=True), \
                mock.patch.object(constants, 'IS_FLATPAK', flatpak), \
                mock.patch.object(fwbackups, 'execute', **execute):
            fwbackups.useSharedTempFolder()
            return os.environ.get('TMPDIR')

    def test_runtime_folder_if_the_host_has_it_too(self):
        def execute(command):
            self.assertTrue(os.path.exists(command[-1]))
            return 0, None, None
        self.assertEqual(self.tempFolder(side_effect=execute), self.runtime)
        self.assertEqual(os.listdir(self.runtime), [])

    def test_cache_folder_if_the_host_does_not_find_the_file(self):
        self.assertEqual(self.tempFolder(return_value=(1, None, None)), os.path.join(self.cache, 'tmp'))
        self.assertTrue(os.path.isdir(os.path.join(self.cache, 'tmp')))

    def test_cache_folder_if_the_check_is_not_possible(self):
        self.assertEqual(self.tempFolder(side_effect=OSError('no flatpak-spawn')), os.path.join(self.cache, 'tmp'))
        os.rmdir(self.runtime)
        self.assertEqual(self.tempFolder(return_value=(0, None, None)), os.path.join(self.cache, 'tmp'))

    def test_nothing_changes_outside_flatpak(self):
        self.assertIsNone(self.tempFolder(flatpak=False))
