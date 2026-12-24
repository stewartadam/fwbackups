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
Tests that the window is usable again after a one-time backup is cancelled.

Run with: python test/test_onetime_window.py
Needs GTK 4 and libadwaita, but no display: the window's widgets and the backup
itself are stand-ins. Uses a temporary home folder.
"""
import os
import shutil
import sys
import tempfile
import threading
import unittest
from unittest import mock

# Use a throwaway home so the real configuration and log are left alone. This
# must happen before fwbackups is imported: it reads the home folder on import.
SCRATCH = tempfile.mkdtemp(prefix='fwbackups-test-')
os.environ['HOME'] = SCRATCH
os.makedirs(os.path.join(SCRATCH, '.fwbackups', 'Sets'))
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir)
sys.path.insert(0, ROOT)

from fwbackups import config  # noqa: E402
from fwbackups import ui  # noqa: E402


def setUpModule():
    config.PrefsConf(create=True)


def tearDownModule():
    shutil.rmtree(SCRATCH, ignore_errors=True)


class EndlessBackup:
    """Stands in for OneTimeBackupOperation: runs until it is cancelled."""

    def __init__(self, path, logger):
        self.cancelled = threading.Event()

    def start(self):
        if not self.cancelled.wait(30):
            raise AssertionError('the backup was not cancelled')
        raise SystemExit  # as Operation.ifCancel() does

    def cancelOperation(self):
        self.cancelled.set()

    def getProgress(self):
        return ui.BackupStatus.INITIALIZING, 0, 0, ''


class CancelTests(unittest.TestCase):
    def test_window_is_usable_after_cancelling(self):
        app = mock.MagicMock()

        def clickCancel():
            ui.fwbackupsApp.cancelOneTimeBackup(app)

        with mock.patch.object(ui.backup, 'OneTimeBackupOperation', EndlessBackup), \
                mock.patch.object(ui.GLib, 'timeout_add'), \
                mock.patch.object(ui.widgets, 'doGtkEvents', side_effect=clickCancel):
            ui.fwbackupsApp.startOneTimeBackup(app)

        self.assertIs(app.operationInProgress, False)
        app.ui.main3FinishButton.set_sensitive.assert_called_with(True)
        app.ui.main3CancelBackupButton.set_sensitive.assert_called_with(False)
        app.main3BackupProgress.set_text.assert_called_with('Operation cancelled')
        notifications = [call.args[0] for call in app.sendNotification.call_args_list]
        self.assertEqual(notifications, ['BACKUP_STARTED', 'BACKUP_CANCELLED'])


if __name__ == '__main__':
    unittest.main()
