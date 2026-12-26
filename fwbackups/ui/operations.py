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
Runs a backup or restore operation from the window: starts it in a thread, shows its
progress and its result.
"""
import os
import traceback
from dataclasses import dataclass

from gi.repository import GLib

from fwbackups import config
from fwbackups.const import EventType
from fwbackups.i18n import _
from fwbackups.operations import Result
from fwbackups.operations.backup import BackupStatus
from fwbackups.operations.restore import RestoreStatus

from .background import runInBackground

PROGRESS_INTERVAL = 100  # milliseconds between two updates of the progress


def displayPath(path):
    """Returns path as text that GTK can show. It may not be valid UTF-8."""
    return os.fsencode(path).decode('utf-8', 'replace')


@dataclass(frozen=True)
class Notification:
    """The arguments for fwbackupsApp.sendNotification()"""
    event: EventType
    title: str
    body: str
    category: str = 'transfer'


class OperationRunner:
    """
    Runs one operation. The subclasses say how to show the progress of a backup or a
    restore; the pages of the window say what to run and what to tell the user.
    """

    def __init__(self, app, progressBar, createOperation, started, ended, cancelAfterFailure=True):
        """
        app: The fwbackupsApp
        progressBar: The widgets.ProgressBar that shows the progress
        createOperation: Function that returns the operation to run
        started: The Notification to send at the start
        ended: Dictionary with the Notification to send for each Result. PARTIAL is
            shown as FAILED.
        cancelAfterFailure: Whether to stop what a failed operation may have left running
        """
        self.app = app
        self.progressBar = progressBar
        self.createOperation = createOperation
        self.started = started
        self.ended = ended
        self.cancelAfterFailure = cancelAfterFailure
        self.operation = None
        self.followProgress = False
        self.updatePending = False

    # What differs between backups and restores

    def onRunning(self):
        """Called when the operation was started"""
        raise NotImplementedError

    def showProgress(self, progress):
        """Shows a fwbackups.operations.Progress"""
        raise NotImplementedError

    def onEnded(self):
        """Called when the operation has ended, before its result is shown"""
        raise NotImplementedError

    def logCrash(self, threadTraceback):
        """Called when the operation ended with an unexpected exception"""
        raise NotImplementedError

    def showInitError(self, error):
        """Shows the user that the operation could not run. Returns the message to log."""
        raise NotImplementedError

    # What is the same

    def run(self, lock, onFinished, onStarted=None):
        """Starts the operation, and returns without waiting for its end. lock is called to
        disable what can't be used until then, onStarted once the operation has started, and
        onFinished when it has ended or could not be started."""
        app = self.app
        self.onFinished = onFinished
        prefs = config.PrefsConf()
        self.notify = prefs.getboolean('Preferences', 'ShowNotifications')
        app.operationInProgress = True
        app.setStatus(_('Initializing'))
        if self.notify:
            self._sendNotification(self.started)
        lock()
        self.progressBar.startPulse()
        self.progressBar.set_text(_('Please wait...'))
        try:
            self.operation = self.createOperation()
        except Exception as error:
            tracebackText = traceback.format_exc()
            app.operationInProgress = False
            app.setStatus(_('<span color="Red">Error</span>'))
            self.progressBar.stopPulse()
            app.logger.logmsg('ERROR', self.showInitError(error))
            app.logger.logmsg('ERROR', tracebackText)
            onFinished()
            return
        # In the main thread, because only that one may use the window
        self.operation.onProgress = self._onProgress
        app.hold()  # after quitting, until the operation has been cancelled
        runInBackground(self.operation.start, onEnd=self._end)
        if onStarted is not None:
            onStarted()
        app.setStatus(_('Working'))
        self.followProgress = True
        self.onRunning()
        self._updateProgress()

    def _end(self, thread):
        """Shows the result of the operation, which ran in this thread"""
        app = self.app
        try:
            app.logger.logmsg('DEBUG', _('Thread returned with retval %s') % thread.retval)
            if thread.retval == -1:
                self.logCrash(thread.traceback)
            self._updateProgress()
            self.followProgress = False
            self.onEnded()
            self.progressBar.set_fraction(1.0)
            self._showResult(thread.retval)
            app.operationInProgress = False
            self.onFinished()
        finally:
            app.release()

    def _showResult(self, result):
        """Tells the user how the operation ended"""
        app = self.app
        # -1 indicates a syntax error or other bug in the operation's code. After a
        # detectable problem, the error has already been logged.
        if result in (-1, Result.PARTIAL):
            result = Result.FAILED
        if self.notify:
            self._sendNotification(self.ended[result])
        if result is Result.SUCCESS:
            app.setStatus(_('<span color="dark green">Operation complete</span>'))
        elif result is Result.FAILED:
            app.setStatus(_('<span color="Red">Error</span>'))
            if self.cancelAfterFailure:
                # just incase we have leftover stuff running
                self.operation.cancelOperation()
        else:
            app.setStatus(_('<span color="red">Operation cancelled</span>'))
            self.progressBar.set_text(_('Operation cancelled'))

    def cancel(self):
        """Asks the operation to stop. onFinished is called once it has."""
        self.followProgress = False
        self.operation.cancelOperation()
        self.progressBar.set_text(_('Please wait...'))
        self.app.setStatus(_('Cancelling...'))

    def _sendNotification(self, notification):
        self.app.sendNotification(notification.event.name, notification.title, notification.body,
                                  category=notification.category)

    def _onProgress(self, _progress):
        """Called in the thread of the operation when its progress changes. That can
        be thousands of times per second, so the window only shows the latest one."""
        if not self.updatePending:
            self.updatePending = True
            GLib.timeout_add(PROGRESS_INTERVAL, self._updateProgress)

    def _updateProgress(self):
        """Shows the latest progress"""
        self.updatePending = False  # first, so that no later change is missed
        if self.followProgress:
            self.showProgress(self.operation.progress)
        return GLib.SOURCE_REMOVE


class BackupRunner(OperationRunner):
    """Runs a set backup or a one-time backup"""

    def onRunning(self):
        self.progressBar.stopPulse()

    def showProgress(self, progress):
        status = progress.status
        if status in [BackupStatus.BACKING_UP, BackupStatus.SENDING_TO_REMOTE]:
            self.progressBar.set_fraction((progress.current - 1) / progress.total)
        if status == BackupStatus.BACKING_UP and progress.path is not None:
            self.progressBar.set_text(_('[%(a)i/%(b)i] Backing up: %(c)s') % {
                'a': progress.current, 'b': progress.total, 'c': displayPath(progress.path)})
        elif status == BackupStatus.BACKING_UP:
            self.progressBar.set_text(_('[%(a)i/%(b)i] Backing up files... Please wait') % {'a': progress.current, 'b': progress.total})
        elif status == BackupStatus.CLEANING_OLD:
            self.progressBar.set_text(_('Cleaning old backups'))
        elif status == BackupStatus.SENDING_TO_REMOTE:
            self.progressBar.set_text(_('Sending files to remote server'))
        elif status == BackupStatus.EXECING_USER_COMMAND:
            self.progressBar.set_text(_('Executing user command'))

    def onEnded(self):
        pass  # keep the last progress text

    def logCrash(self, threadTraceback):
        self.app.logger.logmsg('WARNING', _('There was an error while performing the backup!'))
        self.app.logger.logmsg('ERROR', threadTraceback)

    def showInitError(self, error):
        message = _("An error occurred while initializing the backup operation: %s") % error
        self.progressBar.set_text('')
        self.app.displayInfo(self.app.ui.main, _("Error initializing backup"), message)
        return message


class RestoreRunner(OperationRunner):
    """Runs a restore"""

    def onRunning(self):
        self.progressBar.startPulse()

    def showProgress(self, progress):
        if progress.path is not None:
            self.progressBar.set_text(_('Restoring: %s') % displayPath(progress.path))
        elif progress.status == RestoreStatus.RECEIVING_FROM_REMOTE:
            self.progressBar.set_text(_('Receiving files from remote server'))
        elif progress.status == RestoreStatus.RESTORING:
            self.progressBar.set_text(_('Restoring files... Please wait'))

    def onEnded(self):
        self.progressBar.set_text('')
        self.progressBar.stopPulse()

    def logCrash(self, threadTraceback):
        self.app.logger.logmsg('WARNING', _('There was an error while performing the restore!'))
        self.app.logger.logmsg('ERROR', threadTraceback)

    def showInitError(self, error):
        message = _("An error occurred while initializing the restore operation: %s") % error
        self.app.displayInfo(self.app.ui.main, _("Error initializing restore operation"), message)
        return message
