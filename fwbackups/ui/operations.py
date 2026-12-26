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
from enum import Enum, auto

from gi.repository import GLib

import fwbackups
from fwbackups import config, widgets
from fwbackups.const import EventType
from fwbackups.i18n import _
from fwbackups.operations.backup import BackupStatus
from fwbackups.operations.restore import RestoreStatus


class Outcome(Enum):
    """How an operation ended"""
    COMPLETE = auto()
    FAILED = auto()
    CANCELLED = auto()


def getOutcome(retval):
    """Converts the return value of an operation's thread"""
    if retval is True:
        return Outcome.COMPLETE
    # -1 indicates a syntax error or other bug in the operation's code
    # False indicates a detectable problem during the operation. In this case,
    # the error has already been logged.
    if retval == -1 or retval is False:
        return Outcome.FAILED
    return Outcome.CANCELLED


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
        ended: Dictionary with the Notification to send for each Outcome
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

    # What differs between backups and restores

    def onRunning(self):
        """Called when the operation was started"""
        raise NotImplementedError

    def showProgress(self, status, current, total, currentName):
        """Shows what the operation's getProgress() returned"""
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

    def run(self, lock, onStarted=None):
        """Runs the operation, and returns when it has ended. The window handles events
        in the meantime: lock is called to disable what can't be used until then, and
        onStarted once the operation has started. Returns False if the operation could
        not be run."""
        app = self.app
        prefs = config.PrefsConf()
        notify = prefs.getboolean('Preferences', 'ShowNotifications')
        app.operationInProgress = True
        app.setStatus(_('Initializing'))
        if notify:
            self._sendNotification(self.started)
        lock()
        self.progressBar.startPulse()
        self.progressBar.set_text(_('Please wait...'))
        try:
            self.operation = self.createOperation()
            thread = fwbackups.runFuncAsThread(self.operation.start)
            if onStarted is not None:
                onStarted()
            app.setStatus(_('Working'))
            self.followProgress = True
            self.onRunning()
            self._updateProgress()
            GLib.timeout_add(1000, self._updateProgress)
            while thread.retval is None:
                widgets.doGtkEvents()
                thread.join(0.01)  # without this, the loop keeps a CPU core busy
            # thread returned
            app.logger.logmsg('DEBUG', _('Thread returned with retval %s') % thread.retval)
            if thread.retval == -1:
                self.logCrash(thread.traceback)
        except Exception as error:
            tracebackText = traceback.format_exc()
            app.operationInProgress = False
            app.setStatus(_('<span color="Red">Error</span>'))
            self.followProgress = False
            self.progressBar.stopPulse()
            app.logger.logmsg('ERROR', self.showInitError(error))
            app.logger.logmsg('ERROR', tracebackText)
            return False
        self._updateProgress()
        self.followProgress = False
        self.onEnded()
        self.progressBar.set_fraction(1.0)
        outcome = getOutcome(thread.retval)
        if notify:
            self._sendNotification(self.ended[outcome])
        if outcome is Outcome.COMPLETE:
            app.setStatus(_('<span color="dark green">Operation complete</span>'))
        elif outcome is Outcome.FAILED:
            app.setStatus(_('<span color="Red">Error</span>'))
            if self.cancelAfterFailure:
                # just incase we have leftover stuff running
                self.operation.cancelOperation()
        else:
            app.setStatus(_('<span color="red">Operation cancelled</span>'))
            self.progressBar.set_text(_('Operation cancelled'))
        app.operationInProgress = False
        return True

    def cancel(self):
        """Asks the operation to stop. run() returns once it has."""
        self.followProgress = False
        self.operation.cancelOperation()
        self.progressBar.set_text(_('Please wait...'))
        self.app.setStatus(_('Cancelling...'))

    def _sendNotification(self, notification):
        self.app.sendNotification(notification.event.name, notification.title, notification.body,
                                  category=notification.category)

    def _updateProgress(self):
        """Shows the progress. Returns whether to call it again."""
        if self.followProgress:
            self.showProgress(*self.operation.getProgress())
        return self.followProgress


class BackupRunner(OperationRunner):
    """Runs a set backup or a one-time backup"""

    def onRunning(self):
        self.progressBar.stopPulse()

    def showProgress(self, status, current, total, currentName):
        if status not in [BackupStatus.INITIALIZING, BackupStatus.EXECING_USER_COMMAND, BackupStatus.CLEANING_OLD]:
            self.progressBar.set_fraction(0 if not total else float(current - 1) / float(total))
        # There is a current filename
        if status == BackupStatus.BACKING_UP and currentName not in [None, '', '\n']:
            self.progressBar.set_text(_('[%(a)i/%(b)i] Backing up: %(c)s') % {'a': current, 'b': total, 'c': os.path.basename(currentName).strip('\n')})
        # There is no current filename
        elif status == BackupStatus.BACKING_UP and not currentName:
            self.progressBar.set_text(_('[%(a)i/%(b)i] Backing up files... Please wait') % {'a': current, 'b': total})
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

    def showProgress(self, status, current, total, currentName):
        if status == RestoreStatus.RECEIVING_FROM_REMOTE:  # no "current file" yet
            self.progressBar.set_text(_('Receiving files from remote server'))
        elif status == RestoreStatus.RESTORING:  # we have a 'current file'
            self.progressBar.set_text(_('Restoring: %s') % os.path.basename(currentName))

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
