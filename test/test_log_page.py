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
Tests that fwbackups offers to empty the log file when it starts, if the file is over 1 MB:
"Yes" empties it, "No" keeps it, and a smaller file is kept without asking. The rest of the
log page is tested in the real window, by window_smoke.py.
"""
import os
import unittest
from unittest import mock

from fwbackups import const as constants
from fwbackups.ui import log_page


class LargeLogTests(unittest.TestCase):
    def setUp(self):
        self.app = mock.MagicMock()
        patcher = mock.patch.object(log_page.widgets, 'TextViewConsole')
        patcher.start()
        self.addCleanup(patcher.stop)

    def sizeAfterCheck(self, size, answer=None):
        with open(constants.LOGLOC, 'w') as fh:
            fh.write('x' * size)
        self.app.displayConfirm.side_effect = lambda *args, onYes: answer and onYes()
        page = log_page.LogPage(self.app)
        page.setup()
        page.checkSize()
        return os.path.getsize(constants.LOGLOC)

    def test_small_log(self):
        self.assertEqual(self.sizeAfterCheck(1024 * 1024), 1024 * 1024)
        self.app.displayConfirm.assert_not_called()

    def test_clear(self):
        self.assertEqual(self.sizeAfterCheck(1024 * 1024 + 1, True), 0)

    def test_keep(self):
        self.assertEqual(self.sizeAfterCheck(1024 * 1024 + 1, False), 1024 * 1024 + 1)
        self.app.displayConfirm.assert_called_once()


if __name__ == '__main__':
    unittest.main()
