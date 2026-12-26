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
The one-time backup page of the main window
"""
import dataclasses
from enum import IntEnum

from fwbackups import config, widgets
from fwbackups import const as constants
from fwbackups.config import DestinationType, Engine
from fwbackups.i18n import _
from fwbackups.operations import Result, backup

from .operations import BackupRunner, Notification
from .page import Page

# What is filled in at first
DEFAULTS = config.BackupOptions(diskInfoToFile=True, singleFilesystem=False)


class Step(IntEnum):
    """The pages of the assistant, in the order of its notebook"""
    PATHS = 0
    DESTINATION = 1
    OPTIONS = 2
    PROGRESS = 3


class OneTimePage(Page):
    """Asks for the paths, destination and options of a one-time backup, and runs it"""

    def setup(self):
        """Prepares the widgets"""
        self.ui.main3Destination.setup(self.app)
        self.ui.main3AdvancedOptions.setup(self.ui.main3Options)
        self.backupProgress = widgets.ProgressBar(self.ui.main3BackupProgress)
        self.backupProgress.progressbar.set_text(_('Click \'Start Backup\' to begin'))
        self.pathView = widgets.PathView(self.ui.main3Treeview, self.app.statusbar, self.ui, self.ui.main)
        self.ui.main3ControlNotebook.set_current_page(Step.PATHS)
        self.ui.main3ControlNotebook.set_show_tabs(False)
        self._showOptions(DEFAULTS)

    def _showOptions(self, options):
        for form in (self.ui.main3Destination, self.ui.main3Options, self.ui.main3AdvancedOptions):
            form.showOptions(options)

    def _getOptions(self):
        return config.BackupOptions(
            **self.ui.main3Destination.getOptions(),
            **self.ui.main3Options.getOptions(),
            **self.ui.main3AdvancedOptions.getOptions())

    def refresh(self):
        """Prepares the page for another backup. Most of what was filled in stays."""
        self.ui.main3Treeview.get_model().clear()
        self._showOptions(dataclasses.replace(
            self._getOptions(), destinationType=DestinationType.LOCAL, destination=DEFAULTS.destination, remotePort=None,
            engine=Engine.TAR, pkgListsToFile=False, diskInfoToFile=False))

    def on_OneTimeTreeview_row_activated(self, widget, path, column):
        """Double click on OneTimeTreeview"""
        self.pathView.editPath()

    def on_main3AddFolderButton_clicked(self, widget):
        """Add path in One-time backup"""
        self.pathView.addFolder()

    def on_main3AddFileButton_clicked(self, widget):
        """Add file in One-time backup"""
        self.pathView.addFile()

    def on_main3RemoveButton_clicked(self, widget):
        """Remove path in One-time backup"""
        self.pathView.removePath()

    def on_main3NextButton_clicked(self, widget):
        """Next button on One Time backup"""
        currentPage = self.ui.main3ControlNotebook.get_current_page()
        if currentPage == Step.DESTINATION:  # the options are the last step to fill in
            if not self.ui.main3Destination.checkComplete():
                return
            self.ui.main3NextButton.hide()
            self.ui.main3StartBackupButton.show()
        self.ui.main3ControlNotebook.set_current_page(currentPage + 1)
        self.ui.main3BackButton.show()
        self.ui.main3BackButton.set_sensitive(True)

    def on_main3BackButton_clicked(self, widget):
        """Back button on One Time backup"""
        currentPage = self.ui.main3ControlNotebook.get_current_page()
        self.ui.main3ControlNotebook.set_current_page(currentPage - 1)
        if currentPage == Step.OPTIONS:
            self.ui.main3StartBackupButton.hide()
            self.ui.main3NextButton.show()
        elif currentPage == Step.DESTINATION:
            self.ui.main3BackButton.set_sensitive(False)
        self.ui.main3NextButton.show()
        self.ui.main3StartBackupButton.hide()

    def on_main3FinishButton_clicked(self, widget):
        """Finish the one time backup"""
        self.app.operationInProgress = False
        self.refresh()
        self.ui.main3ControlNotebook.set_current_page(Step.PATHS)
        self.ui.main3BackButton.set_sensitive(False)
        self.ui.main3FinishButton.hide()
        self.ui.main3StartBackupButton.hide()
        self.ui.main3BackButton.show()
        self.ui.main3NextButton.show()
        self.app._toggleLocked(False)
        self.app.setStatus(_('Idle'))

    def on_main3StartBackupButton_clicked(self, widget):
        """Start one-time backup on Main"""
        self.ui.main3ControlNotebook.set_current_page(Step.PROGRESS)
        self.ui.main3StartBackupButton.hide()
        self.ui.main3BackButton.hide()
        self.ui.main3FinishButton.show()
        self.ui.main3FinishButton.set_sensitive(False)
        self.ui.main3CancelBackupButton.set_sensitive(True)
        self.startBackup()
        self.ui.main3FinishButton.set_sensitive(True)

    def on_main3CancelBackupButton_clicked(self, widget):
        """Cancel one-time backup on Main"""
        self.cancelBackup()

    def makeSettings(self):
        """Returns the config.OneTimeSettings for what is filled in"""
        return config.OneTimeSettings(self.pathView.getPaths(), self._getOptions())

    def startBackup(self):
        """Start a one-time backup"""
        settings = self.makeSettings()
        self.ui.main3ControlNotebook.set_current_page(Step.PROGRESS)
        self.ui.OneTimeRadioTool.set_active(True)

        def lock():
            self.app._toggleLocked(True, [self.ui.OneTimeRadioTool])
            self.app.lookup_action("one_time_backup1").set_enabled(True)

        def onFinished():
            self.ui.main3FinishButton.show()
            self.ui.main3FinishButton.set_sensitive(True)
            self.ui.main3CancelBackupButton.set_sensitive(False)

        self.app.runner = BackupRunner(
            self.app, self.backupProgress,
            lambda: backup.OneTimeBackupOperation(settings, self.app.logger),
            started=Notification(constants.EventType.BACKUP_STARTED, _('Backup started'), _('Starting a one-time backup operation')),
            ended={
                Result.SUCCESS: Notification(constants.EventType.BACKUP_COMPLETE, _('Backup complete'),
                                             _('Finished the one-time backup operation')),
                Result.FAILED: Notification(constants.EventType.BACKUP_ERROR, _('Error during backup'),
                                            _('An error occured while performing the one-time backup operation'), 'transfer.error'),
                Result.CANCELLED: Notification(constants.EventType.BACKUP_CANCELLED, _('Backup cancelled'),
                                               _('The one-time backup operation was cancelled'), 'transfer.error'),
            })
        self.app.runner.run(lock=lock, onFinished=onFinished)

    def cancelBackup(self):
        self.app.runner.cancel()
