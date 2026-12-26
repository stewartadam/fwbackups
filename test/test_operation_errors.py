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
Tests that the log says what went wrong, without debug messages, when a backup or restore
started from the window can't start or fails unexpectedly.

Needs GTK 4 and libadwaita, but no display: the window's widgets and the operations
themselves are stand-ins.
"""
import unittest
from unittest import mock

from fwbackups import config, ui
from fwbackups.operations import restore
from fwbackups.ui.one_time_page import OneTimePage
from fwbackups.ui.restore import RestoreWindow
from fwbackups.ui.sets_page import SetsPage


def setUpModule():
    config.PrefsConf(create=True)


class LoggedErrorTests(unittest.TestCase):
    def loggedErrors(self, module, operation, start, **behaviour):
        """Returns the text of the errors logged when the operation behaves like that"""
        app = mock.MagicMock()
        with mock.patch.object(module, operation, **behaviour), \
                mock.patch.object(ui.GLib, 'timeout_add'), \
                mock.patch.object(ui.widgets, 'doGtkEvents'):
            start(app)
        return '\n'.join(call.args[1] for call in app.logger.logmsg.call_args_list if call.args[0] == 'ERROR')

    @staticmethod
    def startSetBackup(app):
        page = SetsPage(app)
        page.backupProgress = mock.Mock()
        page.startBackup()

    @staticmethod
    def startOneTimeBackup(app):
        page = OneTimePage(app)
        page.backupProgress = mock.Mock()
        page.saveConfiguration = mock.Mock()
        page.startBackup()

    @staticmethod
    def startRestore(app):
        window = RestoreWindow(app)
        window.progress = mock.Mock()
        window.startRestore(mock.Mock())

    def test_errors(self):
        crashing = mock.MagicMock()
        crashing.start.side_effect = ValueError('broken')
        crashing.getProgress.return_value = [0, 0, 0, '']
        for operation in ((ui.backup, 'SetBackupOperation', self.startSetBackup),
                          (ui.backup, 'OneTimeBackupOperation', self.startOneTimeBackup),
                          (restore, 'RestoreOperation', self.startRestore)):
            for case, behaviour in (('cannot start', {'side_effect': ValueError('broken')}),
                                    ('crashes', {'return_value': crashing})):
                with self.subTest(operation=operation[1], case=case):
                    errors = self.loggedErrors(*operation, **behaviour)
                    self.assertIn('Traceback (most recent call last)', errors)
                    self.assertIn('ValueError: broken', errors)


if __name__ == '__main__':
    unittest.main()
