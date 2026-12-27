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
Tests how the window follows a set backup, a one-time backup and a restore: progress,
result, notifications, errors, and that it is usable again afterwards.

Needs GTK 4 and libadwaita, but no display: the window's widgets and the operations
themselves are stand-ins.
"""
import functools
import os
import threading
import unittest
from unittest import mock

import main_loop

from fwbackups import config, ui
from fwbackups.operations import Progress, Result, restore
from fwbackups.operations.backup import BackupStatus
from fwbackups.operations.restore import RestoreStatus
from fwbackups.ui.one_time_page import OneTimePage
from fwbackups.ui.restore import RestoreWindow
from fwbackups.ui.sets_page import SetsPage

COMPLETE = '<span color="dark green">Operation complete</span>'
ERROR = '<span color="Red">Error</span>'
CANCELLED = '<span color="red">Operation cancelled</span>'


def setUpModule():
    config.PrefsConf(create=True)


class FakeOperation:
    """Stands in for an operation: ends with the given result, or fails with it"""

    def __init__(self, result, progress):
        self.result = result
        self.progress = progress
        self.mayEnd = threading.Event()
        self.cancelOperation = mock.Mock(side_effect=self.mayEnd.set)

    def start(self):
        self.onProgress(self.progress)
        if not self.mayEnd.wait(30):
            raise AssertionError('the operation was not told to end')
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


class OperationTestCase:
    """The tests for each operation. The subclasses say which one."""

    def setUp(self):
        self.app = mock.MagicMock()
        view = self.app.ui.main2Iconview
        view.get_model.return_value.get_selected_item.return_value.get_string.return_value = 'docs'
        self.page = self.makePage()
        self.bar = getattr(self.page, self.BAR)

    def makePage(self):
        """Returns the page or window with the methods for the operation"""
        page = self.CLASS(self.app)
        setattr(page, self.BAR, mock.MagicMock())
        return page

    def call(self, method):
        getattr(self.page, method)()

    def runOperation(self, result=Result.SUCCESS, cancel=None, createError=None):
        """Runs the operation in the window and returns the stand-in for it. cancel is
        called while it runs."""
        operation = FakeOperation(result, self.PROGRESS)
        with mock.patch.object(self.MODULE, self.OPERATION, return_value=operation, side_effect=createError):
            self.call(self.START)
        if createError is None:
            # Starting it didn't wait for the end
            self.assertIs(self.app.operationInProgress, True)
            if cancel:
                cancel()
            operation.mayEnd.set()
            # The app may not quit before the end
            self.app.hold.assert_called_once_with()
            main_loop.runUntil(lambda: self.app.release.called)
        self.assertIs(self.app.operationInProgress, False)
        self.assertTrue(self.app._toggleLocked.call_args.args[0])
        return operation

    def statuses(self):
        return [call.args[0] for call in self.app.setStatus.call_args_list]

    def notifications(self):
        return [call.args[1] for call in self.app.sendNotification.call_args_list]

    def logged(self, severity):
        return [call.args[0] for call in getattr(self.app.logger, severity.lower()).call_args_list]

    def test_complete(self):
        self.runOperation()
        self.assertEqual(self.statuses(), ['Initializing', 'Working', COMPLETE])
        self.assertEqual(self.notifications(), [self.STARTED, self.FINISHED])
        self.bar.set_text.assert_any_call(self.PROGRESS_TEXT)
        self.bar.set_fraction.assert_called_with(1.0)
        self.assertFinished()

    def test_progress_is_shown_when_it_changes(self):
        """By the main thread, and only while the operation runs"""
        threads = set()
        self.bar.set_text.side_effect = lambda _text: threads.add(threading.current_thread())
        operation = self.runOperation()
        self.assertEqual(threads, {threading.main_thread()})
        self.bar.set_text.reset_mock()
        operation.onProgress(self.PROGRESS)
        self.assertTrue(self.app.runner.updatePending)
        main_loop.runUntil(lambda: not self.app.runner.updatePending)
        self.bar.set_text.assert_not_called()

    def test_many_changes_are_shown_at_once(self):
        """A restore reports each file, which must not keep the window busy"""
        self.runOperation()
        runner = self.app.runner
        with mock.patch.object(ui.GLib, 'timeout_add') as later:
            runner._updateProgress()
            for _number in range(100):
                runner._onProgress(self.PROGRESS)
            later.assert_called_once()
            runner._updateProgress()
            runner._onProgress(self.PROGRESS)
            self.assertEqual(later.call_count, 2)

    def test_failed(self):
        operation = self.runOperation(result=Result.FAILED)
        self.assertEqual(self.statuses()[-1], ERROR)
        self.assertEqual(self.notifications(), [self.STARTED, self.FAILED])
        self.assertEqual(operation.cancelOperation.called, self.CANCELLED_AFTER_FAILURE)
        self.assertFinished()

    def test_partial(self):
        self.runOperation(result=Result.PARTIAL)
        self.assertEqual(self.statuses()[-1], ERROR)
        self.assertEqual(self.notifications(), [self.STARTED, self.FAILED])

    def test_crashed(self):
        self.runOperation(result=ValueError('broken'))
        self.assertEqual(self.statuses()[-1], ERROR)
        self.assertEqual(self.notifications(), [self.STARTED, self.FAILED])
        self.assertIn('ValueError: broken', '\n'.join(self.logged('ERROR')))
        self.assertFinished()

    def test_cancelled(self):
        operation = self.runOperation(result=Result.CANCELLED, cancel=lambda: self.call(self.CANCEL))
        operation.cancelOperation.assert_called_once_with()
        self.assertEqual(self.statuses(), ['Initializing', 'Working', 'Cancelling...', CANCELLED])
        self.assertEqual(self.notifications(), [self.STARTED, self.WAS_CANCELLED])
        self.bar.set_text.assert_called_with('Operation cancelled')
        self.assertFinished()

    def test_quit(self):
        self.app.isQuitting = False
        self.app.displayConfirm.side_effect = lambda *args, onYes, onNo: onYes()
        self.app.messages.whenClosed.side_effect = lambda function: function()
        for name in ('_cancelAndQuit', '_quit', '_closeWindow'):
            setattr(self.app, name, functools.partial(getattr(ui.fwbackupsApp, name), self.app))
        # The real sshclient.shutdown() would stop later tests from connecting
        with mock.patch.object(ui.fwlogger, 'shutdown'), mock.patch.object(ui, 'sshclient'):
            operation = self.runOperation(result=Result.CANCELLED, cancel=lambda: ui.fwbackupsApp.main_close(self.app))
        operation.cancelOperation.assert_called_once_with()
        self.app.ui.main.destroy.assert_called_once_with()

    def test_cannot_start(self):
        self.runOperation(createError=OSError('no such set'))
        self.assertEqual(self.statuses(), ['Initializing', ERROR])
        self.app.displayInfo.assert_called_once()
        self.assertIn('no such set', self.app.displayInfo.call_args.args[2])
        self.assertIn('no such set', self.logged('ERROR')[0])
        self.assertIn('Traceback', self.logged('ERROR')[-1])
        self.assertFinished()

    def test_no_notifications(self):
        config.PrefsConf().update(showNotifications=False)
        self.addCleanup(lambda: config.PrefsConf().update(showNotifications=True))
        self.runOperation()
        self.assertEqual(self.notifications(), [])


class SetBackupTests(OperationTestCase, unittest.TestCase):
    CLASS = SetsPage
    MODULE, OPERATION = ui.backup, 'SetBackupOperation'
    START, CANCEL = 'startBackup', 'cancelBackup'
    BAR = 'backupProgress'
    PROGRESS = Progress(BackupStatus.BACKING_UP, 2, 4)
    PROGRESS_TEXT = '[2/4] Backing up files... Please wait'
    STARTED, FINISHED = 'Backup started', 'Backup complete'
    FAILED, WAS_CANCELLED = 'Error during backup', 'Backup cancelled'
    CANCELLED_AFTER_FAILURE = False

    def assertFinished(self):
        self.app.ui.main2CancelBackupButton.hide.assert_called_once_with()
        self.app.ui.main2FinishBackupButton.show.assert_called_once_with()

    def test_nothing_selected(self):
        self.app.ui.main2Iconview.get_model.return_value.get_selected_item.return_value = None
        self.page.startBackup()
        self.app.displayWarning.assert_called_once()
        self.app._toggleLocked.assert_not_called()

    def test_progress(self):
        for progress, fraction, text in (
                (Progress(BackupStatus.INITIALIZING, 0, 0), None, None),
                (Progress(BackupStatus.BACKING_UP, 1, 4), 0, '[1/4] Backing up files... Please wait'),
                (Progress(BackupStatus.BACKING_UP, 3, 4), 0.5, '[3/4] Backing up files... Please wait'),
                (Progress(BackupStatus.BACKING_UP, 3, 4, '/home/me/a.txt'), 0.5, '[3/4] Backing up: /home/me/a.txt'),
                (Progress(BackupStatus.BACKING_UP, 3, 4, os.fsdecode(b'/\xff')), 0.5, '[3/4] Backing up: /\ufffd'),
                (Progress(BackupStatus.CLEANING_OLD, 4, 4), None, 'Cleaning old backups'),
                (Progress(BackupStatus.SENDING_TO_REMOTE, 1, 4), 0, 'Sending files to remote server'),
                (Progress(BackupStatus.EXECING_USER_COMMAND, 1, 4), None, 'Executing user command')):
            with self.subTest(progress=progress):
                self.setUp()
                self.PROGRESS = progress
                self.runOperation()
                fractions = [call.args[0] for call in self.bar.set_fraction.call_args_list]
                self.assertEqual(set(fractions[:-1]), set() if fraction is None else {fraction})
                texts = [call.args[0] for call in self.bar.set_text.call_args_list]
                self.assertEqual(set(texts), {'Please wait...'} if text is None else {'Please wait...', text})


class OneTimeBackupTests(OperationTestCase, unittest.TestCase):
    CLASS = OneTimePage
    MODULE, OPERATION = ui.backup, 'OneTimeBackupOperation'
    START, CANCEL = 'startBackup', 'cancelBackup'
    BAR = 'backupProgress'
    PROGRESS = SetBackupTests.PROGRESS
    PROGRESS_TEXT = SetBackupTests.PROGRESS_TEXT
    STARTED, FINISHED = 'Backup started', 'Backup complete'
    FAILED, WAS_CANCELLED = 'Error during backup', 'Backup cancelled'
    CANCELLED_AFTER_FAILURE = True

    def makePage(self):
        page = super().makePage()
        page.makeSettings = mock.Mock()
        return page

    def assertFinished(self):
        self.app.ui.main3FinishButton.set_sensitive.assert_called_with(True)
        self.app.ui.main3CancelBackupButton.set_sensitive.assert_called_with(False)


class RestoreTests(OperationTestCase, unittest.TestCase):
    CLASS = RestoreWindow
    MODULE, OPERATION = restore, 'RestoreOperation'
    START, CANCEL = 'startRestore', 'cancelRestore'
    BAR = 'progress'
    PROGRESS = Progress(RestoreStatus.RESTORING)
    PROGRESS_TEXT = 'Restoring files... Please wait'
    STARTED, FINISHED = 'Restore started', 'Restore finished'
    FAILED, WAS_CANCELLED = 'Error during restore', 'Restore cancelled'
    CANCELLED_AFTER_FAILURE = True

    def call(self, method):
        arguments = [mock.Mock()] if method == self.START else []
        getattr(self.page, method)(*arguments)

    def assertFinished(self):
        self.app.ui.restoreFinishButton.set_sensitive.assert_called_with(True)
        self.app.ui.restore2CancelRestoreButton.set_sensitive.assert_called_with(False)

    def test_current_file(self):
        for path, text in (('/home/me/letter.txt', 'Restoring: /home/me/letter.txt'),
                           (os.fsdecode(b'/home/me/\xff.txt'), 'Restoring: /home/me/\ufffd.txt')):
            for status in RestoreStatus.RECEIVING_FROM_REMOTE, RestoreStatus.RESTORING:
                with self.subTest(text=text, status=status):
                    self.setUp()
                    self.PROGRESS = Progress(status, path=path)
                    self.runOperation()
                    self.bar.set_text.assert_any_call(text)


if __name__ == '__main__':
    unittest.main()
