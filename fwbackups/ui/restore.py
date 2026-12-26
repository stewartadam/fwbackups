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
The restore window
"""
import os
import socket
import time

from gi.repository import Gtk

import fwbackups
from fwbackups import config, sftp, sshconfig, widgets
from fwbackups import const as constants
from fwbackups.i18n import _
from fwbackups.operations import Result, backup, restore

from .operations import Notification, RestoreRunner
from .page import Page


class RestoreWindow(Page):
    """Asks which backup to restore and where to, and restores it"""

    def setup(self):
        """Prepares the widgets"""
        self.testSettingsProgress = widgets.ProgressBar(self.ui.restore1TestSettingsProgress)
        self.port = widgets.PortSpin(self.ui.restore1PortSpin)
        self.progress = widgets.ProgressBar(self.ui.restore2RestorationProgress)
        self.progress.progressbar.set_text(_('Click \'Start Restore\' to begin'))
        self.ui.restoreControlNotebook.set_current_page(0)
        self.ui.restoreControlNotebook.set_show_tabs(False)
        self.ui.restore1SourceTypeNotebook.set_current_page(0)
        self.ui.restore1SourceTypeNotebook.set_show_tabs(False)
        self.ui.restore1SourceTypeCombobox.set_active(0)

    def open(self):
        """Shows the window, to restore any backup"""
        self.ui.restoreControlNotebook.set_current_page(0)
        self.ui.restore1SourceTypeCombobox.set_active(0)
        self.ui.restore1ArchiveEntry.set_text('')
        self.ui.restore1FolderEntry.set_text('')
        self.ui.restore1DestinationEntry.set_text(str(constants.USERHOME))
        self.ui.restore1HostEntry.set_text('')
        self.ui.restore1UsernameEntry.set_text('')
        self.ui.restore1PasswordEntry.set_text('')
        self.port.set('')
        self.ui.restore1PathEntry.set_text('')
        self.ui.restore.show()
        self.ui.restore1SetNameCombobox.set_active(0)
        self.ui.restore1SetDateCombobox.set_active(0)

    def on_restore1SourceTypeCombobox_changed(self, widget):
        """Source type changed: Change sensitivity"""
        active = widget.get_active()
        if active == 4:
            active = 3
        self.ui.restore1SourceTypeNotebook.set_current_page(active)
        tables = [self.ui.restore1SourceTypeTable0, self.ui.restore1SourceTypeTable1,
                  self.ui.restore1SourceTypeTable2, self.ui.restore1SourceTypeTable3]
        for table in tables:
            table.set_sensitive(False)
        tables[active].set_sensitive(True)

    def selectSet(self, setName):
        """Set the box choices based on setname"""
        model = self.ui.restore1SetNameCombobox.get_model()
        iter = model.get_iter_first()
        offset = 0
        while iter:
            if model.get_value(iter, 0) == setName:
                break
            iter = model.iter_next(iter)
            offset += 1
        self.ui.restore1SetNameCombobox.set_active_iter(iter)
        self._populateDates(setName)

    def getRemoteBackupDates(self, setConfig):
        """Retrieves a list of backups for backup set 'setName'"""
        host = setConfig.get('Options', 'RemoteHost')
        username = setConfig.get('Options', 'RemoteUsername')
        password = config.decodePassword(setConfig.get('Options', 'RemotePassword'))
        port = setConfig.get('Options', 'RemotePort')
        destination = setConfig.get('Options', 'RemoteFolder')
        client, sftpClient = sftp.connect(host, username, password, port)
        try:
            listing = sftpClient.listdir(destination)
            return listing
        finally:
            sftpClient.close()
            client.close()

    def _populateDates(self, setName):
        """Populates restore1SetDateCombobox with the appropriate backup date entries"""
        self.ui.restore1SetDateCombobox.remove_all()
        setPath = os.path.join(constants.SETLOC, "%s.conf" % setName)
        setConfig = config.BackupSetConf(setPath)
        if setConfig.get('Options', 'DestinationType') == 'remote (ssh)':
            self.ui.restore1SourceTypeCombobox.set_sensitive(False)
            self.ui.restore1SetDateCombobox.set_sensitive(False)
            self.ui.restore1SetDateCombobox.append_text("Connecting to server, please wait...")
            self.ui.restore1SetDateCombobox.set_active(0)
            thread = fwbackups.runFuncAsThread(self.getRemoteBackupDates, setConfig)
            while thread.retval is None:
                widgets.doGtkEvents()
                time.sleep(0.01)
            self.ui.restore1SetDateCombobox.remove_all()
            # Default to None (see 'if listing == None' check later)
            listing = None
            # Check return value
            if isinstance(thread.retval, list):
                listing = thread.retval
            elif isinstance(thread.exception, FileNotFoundError):
                self.app.displayInfo(self.ui.restore, _("Previous backups could not be found"),
                                 _("The destination folder for set '%s' was not found.") % setName)
            elif isinstance(thread.exception, sftp.AuthenticationError):
                self.app.displayInfo(self.ui.restore, _("Authentication failed"),
                                 _("fwbackups was unable to authenticate on the remote server. Please verify the username and password for set '%s' and try again.") % setName)
            elif isinstance(thread.exception, socket.timeout):
                self.app.displayInfo(self.ui.restore, _("Remote server is not responding"),
                                 _("Please verify your settings and try again."))
            elif isinstance(thread.exception, (socket.gaierror, socket.error)):
                self.app.displayInfo(self.ui.restore, _("Connection failed"),
                                 _("A connection to the server could not be established:\nError %(a)s: %(b)s\nPlease verify your settings and try again.") % {'a': type(thread.exception), 'b': str(thread.exception)})
            elif isinstance(thread.exception, sftp.SSHError):
                self.app.displayInfo(self.ui.restore, _("Connection failed"),
                                 _("A connection to the server could not be established because an error occurred: %s\nPlease verify your settings and try again.") % str(thread.exception))
            else:
                self.app.displayInfo(self.ui.restore, _('Unexpected error'), thread.traceback)
            # Restore sensitivity to the widgets
            self.ui.restore1SourceTypeCombobox.set_sensitive(True)
            self.ui.restore1SetDateCombobox.set_sensitive(True)
            # If an error occurred and a listing could not be obtained, return
            if listing is None:
                return
        else:
            try:
                destination = setConfig.get('Options', 'Destination')
                listing = os.listdir(destination)
            except OSError as error:
                self.app.logger.logmsg("WARNING", _("Error obtaining file listing in destination %(a)s:\n%(b)s") % {'a': destination, 'b': error})
                self.app.displayError(self.ui.restore, _("Could not get a list of old backups for set '%s'") % setName, _("If the destination is on removable media such as an external hard disk, please attach it and try again."))
                return
        # In the order of the combobox, newest first. The engine can change while we
        # still have the old engine's backups, so it comes from each backup's name.
        backups = backup.listBackups(listing, setName)
        self.backupNames = [name for (name, date, engine, partial) in backups]
        if not backups:
            self.ui.restore1SetDateCombobox.append_text(_('No backups found'))
        for (name, date, engine, partial) in backups:
            if partial:  # finished with errors
                label = _('%(date)s - %(engine)s (partial)') % {'date': date, 'engine': engine}
            else:
                label = '%s - %s' % (date, engine)
            self.ui.restore1SetDateCombobox.append_text(label)
        self.ui.restore1SetDateCombobox.set_active(0)

    def on_restore1SetNameCombobox_changed(self, widget):
        activeText = widgets.get_active_text(self.ui.restore1SetNameCombobox)
        if activeText is None:
            return
        self._populateDates(activeText)

    def on_restore1TestSettingsButton_clicked(self, widget):
        """Test the remote settings"""
        host = self.ui.restore1HostEntry.get_text()
        username = self.ui.restore1UsernameEntry.get_text()
        password = self.ui.restore1PasswordEntry.get_text()
        port = self.port.get()
        path = self.ui.restore1PathEntry.get_text()
        if not (host and (username or sshconfig.configuredUsername(host)) and path):
            self.app.displayInfo(self.ui.main, _('Missing information'), _('Please fill in the Host, Username and Folder fields.'))
            return False
        if self.ui.restore1SourceTypeCombobox.get_active() == 3:
            self.app.testConnection(self.ui.restore, self.testSettingsProgress, host, username, password, port, path)
        else:
            self.app.testConnection(self.ui.restore, self.testSettingsProgress, host, username, password, port, path)

    def saveConfiguration(self, restoreConf, setConfig=None):
        """Save all the information to a .conf file"""
        # Generate the options dictionary
        options = {}
        active = self.ui.restore1SourceTypeCombobox.get_active()
        options["Destination"] = self.ui.restore1DestinationEntry.get_text()
        # Default remote settings
        options["RemoteHost"] = ''
        options["RemotePort"] = ''
        options["RemoteUsername"] = ''
        options["RemotePassword"] = ''
        options["RemoteSource"] = ''
        if active == 0:  # set backup
            sourceType = 'set'
            backupName = self.backupNames[self.ui.restore1SetDateCombobox.get_active()]
            if setConfig.get('Options', 'DestinationType') == 'remote (ssh)':
                options["RemoteHost"] = setConfig.get('Options', 'RemoteHost')
                options["RemoteUsername"] = setConfig.get('Options', 'RemoteUsername')
                options["RemotePassword"] = setConfig.get('Options', 'RemotePassword')
                options["RemotePort"] = setConfig.get('Options', 'RemotePort')
                remoteDestination = setConfig.get('Options', 'RemoteFolder')
                options["RemoteSource"] = os.path.join(remoteDestination, backupName)
                # RemoteSource is transferred to Destination before restoring begins
                options["Source"] = os.path.join(options["Destination"], backupName)
            else:
                localDestination = setConfig.get('Options', 'Destination')
                options["Source"] = os.path.join(localDestination, backupName)
        elif active == 1:  # local archive
            sourceType = 'local archive'
            options["Source"] = self.ui.restore1ArchiveEntry.get_text()
        elif active == 2:  # local folder
            sourceType = 'local folder'
            options["Source"] = self.ui.restore1FolderEntry.get_text()
        elif active in [3, 4]:  # remote archive or remote folder
            if active == 3:
                sourceType = 'remote archive (SSH)'
            elif active == 4:
                sourceType = 'remote folder (SSH)'
            else:
                raise ValueError("Unknown restore source type")
            options["RemoteHost"] = self.ui.restore1HostEntry.get_text()
            options["RemoteUsername"] = self.ui.restore1UsernameEntry.get_text()
            options["RemotePassword"] = config.encodePassword(self.ui.restore1PasswordEntry.get_text())
            options["RemotePort"] = self.port.get()
            options["RemoteSource"] = self.ui.restore1PathEntry.get_text()
            # RemoteSource is transferred to Destination before restoring begins
            # Source is ignored for remote folders, as transfering the folder to local finishes the backup
            options["Source"] = os.path.join(options["Destination"], os.path.basename(options["RemoteSource"]))
        # Finally, save all information
        options["SourceType"] = sourceType
        restoreConf.save(options)
        return True

    def on_restoreStartButton_clicked(self, widget):
        active = self.ui.restore1SourceTypeCombobox.get_active()
        restoreConfig = config.RestoreConf(constants.RESTORELOC, True)
        if active == 0:  # set backup
            if self.ui.restore1SetDateCombobox.get_active() is None:
                self.app.displayInfo(self.ui.restore, _('Missing information'), _('Please select a backup date.'))
                return False
            setModel = self.ui.restore1SetNameCombobox.get_model()
            setActiveIter = self.ui.restore1SetNameCombobox.get_active_iter()
            setName = setModel.get_value(setActiveIter, 0)
            setPath = os.path.join(constants.SETLOC, "%s.conf" % setName)
            setConfig = config.BackupSetConf(setPath)
            # We can't start a restore if there are no set dates
            if widgets.get_active_text(self.ui.restore1SetDateCombobox) == _("No backups found"):
                self.app.displayError(self.ui.restore, _("No backups found"), _("The backup set '%s' does not have any stored backups yet! Choose another set, or alternatively choose a different restore source.") % setName)
                return False
            if not self.saveConfiguration(restoreConfig, setConfig):
                return False
        elif active == 1:  # local archive
            filename = self.ui.restore1ArchiveEntry.get_text()
            if not filename:
                self.app.displayInfo(self.ui.main, _('Restore source'), _('Please enter the location of the local archive.'))
                return False
            elif not filename.endswith('.tar') and not filename.endswith('.tar.gz') and not filename.endswith('.tar.bz2'):
                self.app.displayInfo(self.ui.restore, _('Wrong file type'),
                                 _('The file you selected is not a supported archive.\n' +
                                 'Supported archives types are tar with no, gzip or bzip2 compression.'))
                return False
            if not self.saveConfiguration(restoreConfig):
                return False
        elif active == 2:  # local folder
            if not self.ui.restore1FolderEntry.get_text():
                self.app.displayInfo(self.ui.main, _('Restore source'), _('Please enter the location of the local folder.'))
                return False
            if not self.saveConfiguration(restoreConfig):
                return False
        elif active in [3, 4]:  # remote archive or remote folder
            host = self.ui.restore1HostEntry.get_text()
            username = self.ui.restore1UsernameEntry.get_text()
            path = self.ui.restore1PathEntry.get_text()
            if not (host and (username or sshconfig.configuredUsername(host)) and path):
                self.app.displayInfo(self.ui.main, _('Missing information'), _('Please fill in the Host, Username and Folder fields.'))
                return False
            if not self.saveConfiguration(restoreConfig):
                return False

        # finally...
        self.ui.restoreFinishButton.set_sensitive(False)
        self.ui.restoreFinishButton.show()
        self.ui.restoreStartButton.hide()
        self.ui.restoreCloseButton.hide()
        self.startRestore()

    def on_restore2CancelRestoreButton_clicked(self, widget):
        """Cancel set backup button in restore"""
        self.cancelRestore()

    def on_restoreCloseButton_clicked(self, widget):
        """Cancel the restore window - Close window"""
        self.on_restoreFinishButton_clicked(widget)

    def on_restoreFinishButton_clicked(self, widget):
        """Finish the restore"""
        self.app._toggleLocked(False, [self.ui.restore])
        action_names = ["new_set1", "import_sets1", "export_sets1"]
        for action_name in action_names:
            action = self.app.lookup_action(action_name)
            action.set_enabled(True)

        self.app.operationInProgress = False
        self.ui.restoreStartButton.show()
        self.ui.restoreCloseButton.show()
        self.ui.restoreFinishButton.hide()
        self.ui.restore.hide()
        self.app.setStatus(_('Idle'))

    def on_restore1HidePasswordCheck_toggled(self, widget):
        """Should we display plaintext passwords instead of circles?"""
        self.ui.restore1PasswordEntry.set_visibility(not widget.get_active())

    def on_restore1DestinationEntry_changed(self, widget):
        icon_name = widgets.get_access_icon_for_path(widget.get_text())
        self.ui.restore1DestinationPermissionImage.set_from_icon_name(icon_name)

    def on_restore1BrowseButton_clicked(self, widget):
        """Open the file browser to choose a folder"""
        widget = Gtk.FileChooserNative.new(_('Select a Folder'), self.ui.restore,
                                           Gtk.FileChooserAction.SELECT_FOLDER,
                                           _("_Open"), _("_Cancel"))
        fileDialog = widgets.PathDia(widget, _('Select a Folder'), self.ui.restore,
                                     Gtk.FileChooserAction.SELECT_FOLDER,
                                     multiple=False)
        response = fileDialog.run()
        if response == Gtk.ResponseType.ACCEPT:
            destination = fileDialog.get_filenames()[0]
            self.ui.restore1DestinationEntry.set_text(destination)
        fileDialog.destroy()

    def on_restore1ArchiveBrowseButton_clicked(self, widget):
        """Open the file browser to choose a folder"""
        widget = Gtk.FileChooserNative.new(_('Select a Folder'), self.ui.restore,
                                           Gtk.FileChooserAction.SELECT_FOLDER,
                                           _("_Open"), _("_Cancel"))
        fileDialog = widgets.PathDia(widget, _('Select a Folder'), self.ui.restore,
                                     Gtk.FileChooserAction.OPEN,
                                     multiple=False)
        response = fileDialog.run()
        if response == Gtk.ResponseType.ACCEPT:
            destination = fileDialog.get_filenames()[0]
            self.ui.restore1ArchiveEntry.set_text(destination)
        fileDialog.destroy()

    def on_restore1FolderBrowseButton_clicked(self, widget):
        """Open the file browser to choose a folder"""
        widget = Gtk.FileChooserNative.new(_('Select a Folder'), self.ui.restore,
                                           Gtk.FileChooserAction.SELECT_FOLDER,
                                           _("_Open"), _("_Cancel"))
        fileDialog = widgets.PathDia(widget, _('Select a Folder'), self.ui.restore,
                                     Gtk.FileChooserAction.SELECT_FOLDER,
                                     multiple=False)
        response = fileDialog.run()
        if response == Gtk.ResponseType.ACCEPT:
            destination = fileDialog.get_filenames()[0]
            self.ui.restore1FolderEntry.set_text(destination)
        fileDialog.destroy()

    def startRestore(self):
        """Start a restore"""
        self.ui.restoreControlNotebook.set_current_page(1)
        self.app.runner = RestoreRunner(
            self.app, self.progress,
            lambda: restore.RestoreOperation(constants.RESTORELOC, self.app.logger),
            started=Notification(constants.EventType.RESTORE_STARTED, _('Restore started'), _('Starting a restore operation')),
            ended={
                Result.SUCCESS: Notification(constants.EventType.RESTORE_COMPLETE, _('Restore finished'),
                                             _('Finished the restore operation'), 'transfer.error'),
                Result.FAILED: Notification(constants.EventType.RESTORE_ERROR, _('Error during restore'),
                                            _('An error occured while performing the restore operation'), 'transfer.error'),
                Result.CANCELLED: Notification(constants.EventType.RESTORE_CANCELLED, _('Restore cancelled'),
                                               _('The restore operation was cancelled'), 'transfer.error'),
            })
        self.app.runner.run(lock=lambda: self.app._toggleLocked(True, [self.ui.restore]),
                        onStarted=lambda: self.ui.restore2CancelRestoreButton.set_sensitive(True))
        self.ui.restoreFinishButton.set_sensitive(True)
        self.ui.restore2CancelRestoreButton.set_sensitive(False)

    def cancelRestore(self):
        self.app.runner.cancel()
