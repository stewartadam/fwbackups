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
from gi.repository import Gtk

from fwbackups import config, sshconfig, widgets
from fwbackups import const as constants
from fwbackups.i18n import _
from fwbackups.operations import Result, backup

from .operations import BackupRunner, Notification
from .page import Page, limitNiceScale


class OneTimePage(Page):
    """Asks for the paths, destination and options of a one-time backup, and runs it"""

    def setup(self):
        """Prepares the widgets"""
        self.testSettingsProgress = widgets.ProgressBar(self.ui.main3TestSettingsProgress)
        self.port = widgets.PortSpin(self.ui.main3PortSpin)
        self.backupProgress = widgets.ProgressBar(self.ui.main3BackupProgress)
        self.backupProgress.progressbar.set_text(_('Click \'Start Backup\' to begin'))
        self.pathView = widgets.PathView(self.ui.main3Treeview, self.app.statusbar, self.ui, self.ui.main)
        limitNiceScale(self.ui.main3NiceScale)
        self.ui.main3ControlNotebook.set_current_page(0)
        self.ui.main3ControlNotebook.set_show_tabs(False)
        self.ui.main3DestinationTypeNotebook.set_current_page(0)
        self.ui.main3DestinationTypeNotebook.set_show_tabs(False)
        self.ui.main3HidePasswordCheck.set_active(True)
        # Keep things clean...
        self.refresh()

    def refresh(self):
        """Clear paths"""
        self.ui.main3Treeview.get_model().clear()
        self.ui.main3LocalFolderEntry.set_text(str(constants.USERHOME))
        self.ui.main3DestinationTypeCombobox.set_active(0)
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

    def on_main3HidePasswordCheck_toggled(self, widget):
        """Should we display plaintext passwords instead of circles?"""
        self.ui.main3PasswordEntry.set_visibility(not widget.get_active())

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
        if currentPage == 1:  # switching 3rd > 4th (last configurable page)
            active = self.ui.main3DestinationTypeCombobox.get_active()
            if active == 0:  # local
                if not self.ui.main3LocalFolderEntry.get_text():
                    self.app.displayInfo(self.ui.main, _('Missing information'), _('Please fill in the Folder field.'))
                    return
            elif active == 1:  # remote
                host = self.ui.main3HostEntry.get_text()
                if not host or not (self.ui.main3UsernameEntry.get_text() or sshconfig.configuredUsername(host))\
                        or not self.ui.main3RemoteFolderEntry.get_text():
                    self.app.displayInfo(self.ui.main, _('Missing information'), _('Please fill in the Host, Username and Folder fields.'))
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
        if currentPage == 2:  # switching last > 3rd
            self.ui.main3StartBackupButton.hide()
            self.ui.main3NextButton.show()
        elif currentPage == 1:  # switching 2nd > 1st
            self.ui.main3BackButton.set_sensitive(False)
        self.ui.main3NextButton.show()
        self.ui.main3StartBackupButton.hide()

    def on_main3FinishButton_clicked(self, widget):
        """Finish the one time backup"""
        self.app.operationInProgress = False
        self.refresh()
        self.ui.main3ControlNotebook.set_current_page(0)
        self.ui.main3BackButton.set_sensitive(False)
        self.ui.main3FinishButton.hide()
        self.ui.main3StartBackupButton.hide()
        self.ui.main3BackButton.show()
        self.ui.main3NextButton.show()
        self.ui.main3HidePasswordCheck.set_active(True)
        self.ui.main3PkgListsToFileCheck.set_active(False)
        self.ui.main3DiskInfoToFileCheck.set_active(False)
        self.port.set('')
        self.app._toggleLocked(False)
        self.app.setStatus(_('Idle'))

    def on_main3StartBackupButton_clicked(self, widget):
        """Start one-time backup on Main"""
        self.ui.main3ControlNotebook.set_current_page(3)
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

    def on_main3DestinationTypeCombobox_changed(self, widget):
        """Destination type changed"""
        active = widget.get_active()
        self.ui.main3DestinationTypeNotebook.set_current_page(active)
        tables = [self.ui.main3DestinationTypeTable0, self.ui.main3DestinationTypeTable1]
        for table in tables:
            table.set_sensitive(False)
        tables[active].set_sensitive(True)

    def on_main3LocalFolderEntry_changed(self, widget):
        """Called when the one-time destination's entry changes.
            Checks the permissions when the onetime destination changed."""
        icon_name = widgets.get_access_icon_for_path(widget.get_text())
        self.ui.main3FolderPermissionImage.set_from_icon_name(icon_name)

    def on_main3FolderBrowseButton_clicked(self, widget):
        """Open the file browser to choose a folder"""
        widget = Gtk.FileChooserNative.new(_('Choose folder(s)'), self.ui.main,
                                           Gtk.FileChooserAction.SELECT_FOLDER,
                                           _("_Open"), _("_Cancel"))
        fileDialog = widgets.PathDia(widget, _('Choose folder(s)'), self.ui.main,
                                     Gtk.FileChooserAction.SELECT_FOLDER,
                                     multiple=False)
        response = fileDialog.run()
        if response == Gtk.ResponseType.ACCEPT:
            destination = fileDialog.get_filenames()[0]
            self.ui.main3LocalFolderEntry.set_text(destination)
        fileDialog.destroy()

    def on_main3TestSettingsButton_clicked(self, widget):
        """Test the remote settings"""
        host = self.ui.main3HostEntry.get_text()
        username = self.ui.main3UsernameEntry.get_text()
        password = self.ui.main3PasswordEntry.get_text()
        port = self.port.get()
        folder = self.ui.main3RemoteFolderEntry.get_text()
        if not (host and (username or sshconfig.configuredUsername(host)) and folder):
            self.app.displayInfo(self.ui.main, _('Missing information'), _('Please fill in the Host, Username and Folder fields.'))
            return False
        self.app.testConnection(self.ui.main, self.testSettingsProgress, host, username, password, port, folder)

    def saveConfiguration(self, oneTimeConf):
        """Save all the information to a .conf file"""
        # Generate a list of paths
        paths = []
        treeiter = self.pathView.liststore.get_iter_first()
        while treeiter:
            # UI requires we store UTF-8 encoded strings, so we must decode from UTF-8
            path = self.pathView.liststore.get_value(treeiter, 1)
            paths.append(path)
            treeiter = self.pathView.liststore.iter_next(treeiter)
        # Configure the Options dict
        options = {}
        # Destination
        t = self.ui.main3DestinationTypeCombobox.get_active()
        if t == 0:
            dtype = 'local'
        elif t == 1:
            dtype = 'remote (ssh)'
        options["DestinationType"] = dtype
        options["RemoteHost"] = self.ui.main3HostEntry.get_text()
        options["RemoteUsername"] = self.ui.main3UsernameEntry.get_text()
        options["RemotePassword"] = config.encodePassword(self.ui.main3PasswordEntry.get_text())
        options["RemotePort"] = self.port.get()
        options["RemoteFolder"] = self.ui.main3RemoteFolderEntry.get_text()
        options["Destination"] = self.ui.main3LocalFolderEntry.get_text()
        options["Recursive"] = int(self.ui.main3RecursiveCheck.get_active())
        options["PkgListsToFile"] = int(self.ui.main3PkgListsToFileCheck.get_active())
        options["DiskInfoToFile"] = int(self.ui.main3DiskInfoToFileCheck.get_active())
        options["BackupHidden"] = int(self.ui.main3BackupHiddenCheck.get_active())
        options["SingleFilesystem"] = int(self.ui.main3SingleFilesystemCheck.get_active())
        options["Sparse"] = int(self.ui.main3SparseCheck.get_active())
        options["FollowLinks"] = int(self.ui.main3FollowLinksCheck.get_active())
        # no incremental for one-time
        options["Incremental"] = 0
        if self.ui.main3EngineRadio1.get_active():
            engine = 'tar'
            # did we enable compression?
            if self.ui.main3CompressCheck.get_active():
                active = self.ui.main3CompressCombo.get_active()
                if active == 0:
                    engine += '.gz'
                elif active == 1:
                    engine += '.bz2'
        elif self.ui.main3EngineRadio2.get_active():
            engine = 'rsync'
        options["Engine"] = engine
        start, end = self.ui.main3ExcludesTextview.get_buffer().get_bounds()
        options["Excludes"] = self.ui.main3ExcludesTextview.get_buffer().get_text(start, end, False)
        nice = int(self.ui.main3NiceScale.get_value())
        options["Nice"] = nice
        # Incase they copied configs with a niceness preset, reset it to 0
        # so the backup doesn't fail before it starts.
        if constants.UID != 0 and nice < 0:
            options["Nice"] = 0
        oneTimeConf.save(paths, options)

    def startBackup(self):
        """Start a one-time backup"""
        oneTimeConfig = config.OneTimeConf(constants.ONETIMELOC, True)
        self.saveConfiguration(oneTimeConfig)
        self.ui.main3ControlNotebook.set_current_page(3)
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
            lambda: backup.OneTimeBackupOperation(constants.ONETIMELOC, self.app.logger),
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
