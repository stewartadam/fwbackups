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
Tests that the window doesn't keep a CPU core busy while it waits for a backup, a
restore or a connection test.

Needs GTK 4 and libadwaita, but no display: the window's widgets and the operations
themselves are stand-ins.
"""
import os
import threading
import time
import unittest
from unittest import mock

import main_loop

from fwbackups import config, sftp, ui
from fwbackups import const as constants
from fwbackups.operations import Progress, Result, restore
from fwbackups.ui.one_time_page import OneTimePage
from fwbackups.ui.restore import RestoreWindow
from fwbackups.ui.sets_page import SetsPage

DURATION = 0.3  # seconds that each operation takes
MAX_CHECKS = 100  # a loop that doesn't wait gets to thousands


def setUpModule():
    config.PrefsConf(create=True)


def finishLater(*args):
    time.sleep(DURATION)
    return True


def succeedLater():
    time.sleep(DURATION)
    return Result.SUCCESS


class WaitingTests(unittest.TestCase):
    def setUp(self):
        self.app = mock.MagicMock()
        patcher = mock.patch.object(ui.widgets, 'doGtkEvents')
        self.doGtkEvents = patcher.start()
        self.addCleanup(patcher.stop)

    def assertWaited(self):
        # The window still has to react to clicks in the meantime
        self.assertGreater(self.doGtkEvents.call_count, 3)
        self.assertLess(self.doGtkEvents.call_count, MAX_CHECKS)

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

    def test_operations(self):
        for module, operation, start in (
                (ui.backup, 'SetBackupOperation', self.startSetBackup),
                (ui.backup, 'OneTimeBackupOperation', self.startOneTimeBackup),
                (restore, 'RestoreOperation', self.startRestore)):
            with self.subTest(operation=operation), \
                    mock.patch.object(module, operation) as standIn:
                self.doGtkEvents.reset_mock()
                standIn.return_value.start = succeedLater
                standIn.return_value.progress = Progress()
                start(self.app)
                self.app.setStatus.assert_called_with('<span color="dark green">Operation complete</span>')
                self.assertWaited()

    def test_connection_test(self):
        with mock.patch.object(sftp, 'testConnection', finishLater):
            ui.fwbackupsApp.testConnection(self.app, None, mock.Mock(), 'server', 'me', '', 22, '/backups')
            self.app.displayInfo.assert_not_called()  # it returned before the end
            checks = main_loop.runUntil(lambda: self.app.displayInfo.called)
        self.assertEqual(self.app.displayInfo.call_args.args[1], 'Success!')
        self.assertLess(checks, MAX_CHECKS)


class BackupDatesTests(unittest.TestCase):
    """The restore window asks the server for the backups of a set"""

    def setUp(self):
        self.app = mock.MagicMock()
        self.window = RestoreWindow(self.app)
        self.dates = self.app.ui.restore1SetDateCombobox
        self.mayAnswer = {'first': threading.Event(), 'second': threading.Event()}
        self.addCleanup(lambda: [event.set() for event in self.mayAnswer.values()])
        for name in self.mayAnswer:
            path = os.path.join(constants.SETLOC, name + '.conf')
            conf = config.BackupSetConf(path, create=True)
            self.addCleanup(os.remove, path)
            conf.save(['/etc'], {**conf.getOptions(), 'DestinationType': 'remote (ssh)', 'RemoteFolder': name},
                      {'Custom': 'False', 'Entry': '0 0 * * *'})
        patcher = mock.patch.object(self.window, 'getRemoteBackupDates', side_effect=self.answer)
        self.ask = patcher.start()
        self.addCleanup(patcher.stop)

    def answer(self, conf):
        name = conf.get('Options', 'RemoteFolder')
        self.mayAnswer[name].wait(30)
        return ['Backup-%s-2026-01-02_03-04.tar' % name]

    def test_can_restore_after_the_answer(self):
        self.window._populateDates('first')
        self.app.ui.restoreStartButton.set_sensitive.assert_called_with(False)
        self.mayAnswer['first'].set()
        main_loop.runUntil(lambda: self.window.awaitedSet is None)
        self.app.ui.restoreStartButton.set_sensitive.assert_called_with(True)
        self.assertEqual(self.window.backupNames, ['Backup-first-2026-01-02_03-04.tar'])

    def test_choosing_another_set_meanwhile(self):
        self.window._populateDates('first')
        self.window._populateDates('second')
        self.mayAnswer['second'].set()
        main_loop.runUntil(lambda: self.window.awaitedSet is None)
        self.mayAnswer['first'].set()
        with mock.patch.object(self.window, '_onRemoteBackupDates', wraps=self.window._onRemoteBackupDates) as late:
            main_loop.runUntil(lambda: late.called)
        self.assertEqual(self.window.backupNames, ['Backup-second-2026-01-02_03-04.tar'])

    def test_asks_once_for_the_same_set(self):
        self.window._populateDates('first')
        self.window._populateDates('first')
        self.mayAnswer['first'].set()
        main_loop.runUntil(lambda: self.window.awaitedSet is None)
        self.ask.assert_called_once()


if __name__ == '__main__':
    unittest.main()
