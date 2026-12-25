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
the host there, so it must have the same path on the host. test/flatpak.sh tries it
in a real Flatpak.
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
        self.cache = os.path.join(folder.name, 'cache')

    def tempFolder(self, flatpak):
        """Returns the TMPDIR that is set, or None"""
        environment = {'XDG_RUNTIME_DIR': '/run/user/1000', 'XDG_CACHE_HOME': self.cache, 'FLATPAK_ID': 'com.example.App'}
        with mock.patch.dict(os.environ, environment, clear=True), mock.patch.object(constants, 'IS_FLATPAK', flatpak):
            fwbackups.useSharedTempFolder()
            return os.environ.get('TMPDIR')

    def test_cache_folder_inside_flatpak(self):
        self.assertEqual(self.tempFolder(flatpak=True), os.path.join(self.cache, 'tmp'))
        self.assertTrue(os.path.isdir(os.path.join(self.cache, 'tmp')))
        self.tempFolder(flatpak=True)  # it may exist already

    def test_nothing_changes_outside_flatpak(self):
        self.assertIsNone(self.tempFolder(flatpak=False))
        self.assertFalse(os.path.exists(self.cache))
