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
from enum import IntEnum

from fwbackups import config, widgets
from fwbackups import const as constants
from fwbackups.config import DestinationType, Engine
from fwbackups.i18n import _
from fwbackups.operations import Result, backup

from .operations import BackupRunner, Notification
from .page import COMPRESSED_ENGINES, Page, limitNiceScale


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
        self.backupProgress = widgets.ProgressBar(self.ui.main3BackupProgress)
        self.backupProgress.progressbar.set_text(_('Click \'Start Backup\' to begin'))
        self.pathView = widgets.PathView(self.ui.main3Treeview, self.app.statusbar, self.ui, self.ui.main)
        limitNiceScale(self.ui.main3NiceScale)
        self.ui.main3ControlNotebook.set_current_page(Step.PATHS)
        self.ui.main3ControlNotebook.set_show_tabs(False)
        # Keep things clean...
        self.refresh()

    def refresh(self):
        """Prepares the page for another backup. The server stays filled in, except the port."""
        self.ui.main3Treeview.get_model().clear()
        defaults = {'destinationType': DestinationType.LOCAL, 'destination': str(constants.USERHOME), 'remotePort': None}
        self.ui.main3Destination.showOptions(config.BackupOptions(**self.ui.main3Destination.getOptions() | defaults))
        self.ui.main3EngineRadio1.set_active(True)
        self.ui.main3CompressCheck.set_active(False)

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

    def on_main3EngineRadio1_toggled(self, widget):
        if self.ui.main3EngineRadio1.get_active():
            self.ui.main3CompressCheck.set_sensitive(True)
        else:
            self.ui.main3CompressCheck.set_sensitive(False)
            self.ui.main3CompressCheck.set_active(False)

    def on_main3CompressCheck_toggled(self, widget):
        """Unset the compression combo if not selected"""
        if self.ui.main3CompressCheck.get_active():
            self.ui.main3CompressCombo.set_sensitive(True)
            self.ui.main3CompressCombo.set_active(0)
        else:
            self.ui.main3CompressCombo.set_active(-1)
            self.ui.main3CompressCombo.set_sensitive(False)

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
        self.ui.main3PkgListsToFileCheck.set_active(False)
        self.ui.main3DiskInfoToFileCheck.set_active(False)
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
        # Generate a list of paths
        paths = []
        treeiter = self.pathView.liststore.get_iter_first()
        while treeiter:
            # UI requires we store UTF-8 encoded strings, so we must decode from UTF-8
            path = self.pathView.liststore.get_value(treeiter, 1)
            paths.append(path)
            treeiter = self.pathView.liststore.iter_next(treeiter)
        if self.ui.main3EngineRadio2.get_active():
            engine = Engine.RSYNC
        elif self.ui.main3CompressCheck.get_active():
            engine = COMPRESSED_ENGINES[self.ui.main3CompressCombo.get_active()]
        else:
            engine = Engine.TAR
        start, end = self.ui.main3ExcludesTextview.get_buffer().get_bounds()
        nice = int(self.ui.main3NiceScale.get_value())
        # Incase they copied configs with a niceness preset, reset it to 0
        # so the backup doesn't fail before it starts.
        if constants.UID != 0 and nice < 0:
            nice = 0
        options = config.BackupOptions(
            **self.ui.main3Destination.getOptions(),
            recursive=self.ui.main3RecursiveCheck.get_active(),
            pkgListsToFile=self.ui.main3PkgListsToFileCheck.get_active(),
            diskInfoToFile=self.ui.main3DiskInfoToFileCheck.get_active(),
            backupHidden=self.ui.main3BackupHiddenCheck.get_active(),
            singleFilesystem=self.ui.main3SingleFilesystemCheck.get_active(),
            sparse=self.ui.main3SparseCheck.get_active(),
            followLinks=self.ui.main3FollowLinksCheck.get_active(),
            incremental=False,  # not for one-time backups
            engine=engine,
            excludes=self.ui.main3ExcludesTextview.get_buffer().get_text(start, end, False).split('\n'),
            nice=nice)
        return config.OneTimeSettings(paths, options)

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
