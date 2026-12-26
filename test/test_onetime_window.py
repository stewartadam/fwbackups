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
Tests that the window is usable again after a one-time backup is cancelled.

Needs GTK 4 and libadwaita, but no display: the window's widgets and the backup
itself are stand-ins.
"""
import threading
import unittest
from unittest import mock

from fwbackups import config, ui
from fwbackups.operations import Result
from fwbackups.operations.backup import BackupStatus
from fwbackups.ui.one_time_page import OneTimePage


def setUpModule():
    config.PrefsConf(create=True)


class EndlessBackup:
    """Stands in for OneTimeBackupOperation: runs until it is cancelled."""

    def __init__(self, path, logger):
        self.cancelled = threading.Event()

    def start(self):
        if not self.cancelled.wait(30):
            raise AssertionError('the backup was not cancelled')
        return Result.CANCELLED

    def cancelOperation(self):
        self.cancelled.set()

    def getProgress(self):
        return BackupStatus.INITIALIZING, 0, 0, ''


class CancelTests(unittest.TestCase):
    def test_window_is_usable_after_cancelling(self):
        app = mock.MagicMock()
        page = OneTimePage(app)
        page.backupProgress = mock.Mock()
        page.saveConfiguration = mock.Mock()

        with mock.patch.object(ui.backup, 'OneTimeBackupOperation', EndlessBackup), \
                mock.patch.object(ui.GLib, 'timeout_add'), \
                mock.patch.object(ui.widgets, 'doGtkEvents', side_effect=page.cancelBackup):
            page.startBackup()

        self.assertIs(app.operationInProgress, False)
        app.ui.main3FinishButton.set_sensitive.assert_called_with(True)
        app.ui.main3CancelBackupButton.set_sensitive.assert_called_with(False)
        page.backupProgress.set_text.assert_called_with('Operation cancelled')
        notifications = [call.args[0] for call in app.sendNotification.call_args_list]
        self.assertEqual(notifications, ['BACKUP_STARTED', 'BACKUP_CANCELLED'])


class FinishTests(unittest.TestCase):
    def test_package_list_can_be_chosen_again(self):
        app = mock.MagicMock()
        page = OneTimePage(app)
        page.port = mock.Mock()
        page.on_main3FinishButton_clicked(None)
        self.assertNotIn(mock.call(False), app.ui.main3PkgListsToFileCheck.set_sensitive.call_args_list)
