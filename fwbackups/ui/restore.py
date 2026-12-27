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
import contextlib
import os

from gi.repository import Gio, GObject, Gtk

from fwbackups import config, sets, sftp, widgets
from fwbackups import const as constants
from fwbackups.config import DestinationType, SourceType
from fwbackups.i18n import _
from fwbackups.operations import Result, backup, restore
from fwbackups.operations.destination import fromOptions

from .background import runInBackground
from .operations import Notification, RestoreRunner
from .page import Page

# In display order
SOURCE_TYPES = (SourceType.SET, SourceType.LOCAL_ARCHIVE, SourceType.LOCAL_FOLDER,
                SourceType.REMOTE_ARCHIVE, SourceType.REMOTE_FOLDER)


class BackupItem(GObject.Object):
    """Keep the exact backup and its display label together."""

    def __init__(self, setName, name, date, engine, partial):
        super().__init__()
        self.setName = setName
        self.name = name
        if partial:
            self.label = _('%(date)s - %(engine)s (partial)') % {'date': date, 'engine': engine}
        else:
            self.label = '%s - %s' % (date, engine)


class RestoreWindow(Page):
    """Asks which backup to restore and where to, and restores it"""

    def __init__(self, app):
        super().__init__(app)
        self.backups = Gio.ListStore.new(BackupItem)
        self.dateRequest = 0
        self.awaitedSet = None  # the name of the set whose backups the server was asked for

    def setup(self):
        """Prepares the widgets"""
        self.ui.restore1Server.app = self.app
        self.ui.restore.connect('hide', self._clearDates)
        self.progress = widgets.ProgressBar(self.ui.restore2RestorationProgress)
        self.progress.progressbar.set_text(_('Click \'Start Restore\' to begin'))
        self.ui.restoreControlNotebook.set_current_page(0)
        self.ui.restoreControlNotebook.set_show_tabs(False)
        self.ui.restore1SourceTypeNotebook.set_current_page(0)
        self.ui.restore1SourceTypeNotebook.set_show_tabs(False)
        picker = self.ui.restore1SetDateCombobox
        factory = Gtk.SignalListItemFactory()
        factory.connect('setup', lambda factory, row: row.set_child(Gtk.Label(xalign=0)))
        factory.connect('bind', lambda factory, row: row.get_child().set_text(row.get_item().label))
        picker.set_factory(factory)
        picker.set_model(self.backups)
        self.ui.restore1SourceTypeCombobox.connect('notify::selected', self._showSource)
        self.ui.restore1SetNameCombobox.connect('notify::selected-item', self._refreshDates)
        self._showSource()

    def open(self, setName=None):
        """Select the requested set before looking up any backups."""
        self.ui.restoreControlNotebook.set_current_page(0)
        self.ui.restore1SourceTypeCombobox.set_selected(0)
        self.ui.restore1ArchiveEntry.set_text('')
        self.ui.restore1FolderEntry.set_text('')
        self.ui.restore1DestinationEntry.set_text(str(constants.USERHOME))
        self.ui.restore1Server.showOptions(config.BackupOptions())
        picker = self.ui.restore1SetNameCombobox
        position = 0
        if setName is not None:
            position = next((i for i, item in enumerate(picker.get_model()) if item.get_string() == setName), None)
            if position is None:
                self.app.displayInfo(self.ui.main, _('Missing information'), _('Please select a backup set.'))
                return
        picker.set_selected(position)
        self.ui.restore.show()
        self._refreshDates()

    def _showSource(self, widget=None, prop=None):
        index = self.ui.restore1SourceTypeCombobox.get_selected()
        if index == Gtk.INVALID_LIST_POSITION:
            self._clearDates()
            return
        # Archives and folders on a server have the same page.
        page = min(index, SOURCE_TYPES.index(SourceType.REMOTE_ARCHIVE))
        self.ui.restore1SourceTypeNotebook.set_current_page(page)
        tables = (self.ui.restore1SourceTypeTable0, self.ui.restore1SourceTypeTable1,
                  self.ui.restore1SourceTypeTable2, self.ui.restore1Server)
        for i, table in enumerate(tables):
            table.set_sensitive(i == page)
        self._refreshDates()

    def _refreshDates(self, widget=None, prop=None):
        if not self.ui.restore.get_visible():
            return
        item = self.ui.restore1SetNameCombobox.get_selected_item()
        index = self.ui.restore1SourceTypeCombobox.get_selected()
        if index != SOURCE_TYPES.index(SourceType.SET) or item is None:
            self._clearDates()
            self.ui.restoreStartButton.set_sensitive(index not in (SOURCE_TYPES.index(SourceType.SET), Gtk.INVALID_LIST_POSITION))
            return
        self._populateDates(item.get_string())

    @staticmethod
    def listDestination(options):
        """Returns the names of all files and folders where a set with these
        config.SetOptions keeps its backups"""
        with contextlib.closing(fromOptions(options)) as destination, destination.connect() as folder:
            return folder.listNames()

    def _clearDates(self, widget=None):
        """Invalidate pending replies as well as the displayed dates."""
        self.backups.remove_all()
        self.dateRequest += 1
        self.awaitedSet = None
        self._dateStatus(_('No backups found'))

    def _populateDates(self, setName):
        """Populates restore1SetDateCombobox with the appropriate backup date entries"""
        if setName == self.awaitedSet:
            return
        self._clearDates()
        setPath = sets.getPath(setName)
        options = config.BackupSetConf(setPath).getOptions()
        if options.destinationType == DestinationType.REMOTE:
            request = self.dateRequest
            self.awaitedSet = setName
            self._dateStatus(_('Connecting to server, please wait...'))
            runInBackground(self.listDestination, options,
                            onEnd=lambda thread: self._onRemoteBackupDates(request, setName, options.remoteHost, thread))
            return
        try:
            listing = self.listDestination(options)
        except OSError as error:
            self._dateStatus(_('Previous backups could not be found'))
            self.app.logger.warning(_("Error obtaining file listing in destination %(a)s:\n%(b)s") % {'a': options.destination, 'b': error})
            self.app.displayError(self.ui.restore, _("Could not get a list of old backups for set '%s'") % setName, _("If the destination is on removable media such as an external hard disk, please attach it and try again."))
            return
        self._showDates(setName, listing)

    def _dateStatus(self, message):
        """Only actual backups are selectable. Show status separately."""
        ready = self.backups.get_n_items() > 0
        self.ui.restore1SourceTypeCombobox.set_sensitive(self.awaitedSet is None)
        self.ui.restore1SetDateCombobox.set_visible(ready)
        self.ui.restoreDateStatus.set_text(message)
        self.ui.restoreDateStatus.set_visible(not ready)
        self.ui.restoreStartButton.set_sensitive(ready)

    def _onRemoteBackupDates(self, request, setName, host, thread):
        """Called when the server has sent the backups of the set, or an error"""
        if request != self.dateRequest:  # the same set may have been chosen again
            return
        self.awaitedSet = None
        if isinstance(thread.retval, list):
            self._showDates(setName, thread.retval)
            return
        self._dateStatus(_('Previous backups could not be found'))
        if isinstance(thread.exception, FileNotFoundError):
            self.app.displayInfo(self.ui.restore, _("Previous backups could not be found"),
                                 _("The destination folder for set '%s' was not found.") % setName)
        else:
            self.app.displayInfo(self.ui.restore, *sftp.describeError(thread.exception, host))

    def _showDates(self, setName, listing):
        """Fills restore1SetDateCombobox with the backups of the set in a folder's listing"""
        items = [BackupItem(setName, *entry) for entry in backup.listBackups(listing, setName)]
        self.backups.splice(0, self.backups.get_n_items(), items)
        self._dateStatus('' if items else _('No backups found'))

    def makeSettings(self, sourceType, setOptions=None, backupName=None):
        """Returns the config.RestoreSettings for what is filled in. setOptions are
        the config.SetOptions of the set, when restoring a backup of one."""
        destination = self.ui.restore1DestinationEntry.get_text()
        if sourceType == SourceType.SET:
            if setOptions.destinationType == DestinationType.REMOTE:
                return config.RestoreSettings(
                    sourceType=sourceType,
                    # remoteSource is transferred to destination before restoring begins
                    source=os.path.join(destination, backupName),
                    destination=destination,
                    remoteHost=setOptions.remoteHost,
                    remoteUsername=setOptions.remoteUsername,
                    remotePassword=setOptions.remotePassword,
                    remotePort=setOptions.remotePort,
                    remoteSource=os.path.join(setOptions.remoteFolder, backupName))
            return config.RestoreSettings(sourceType=sourceType, source=os.path.join(setOptions.destination, backupName), destination=destination)
        if sourceType == SourceType.LOCAL_ARCHIVE:
            return config.RestoreSettings(sourceType=sourceType, source=self.ui.restore1ArchiveEntry.get_text(), destination=destination)
        if sourceType == SourceType.LOCAL_FOLDER:
            return config.RestoreSettings(sourceType=sourceType, source=self.ui.restore1FolderEntry.get_text(), destination=destination)
        # Remote archive or remote folder
        remoteSource = self.ui.restore1Server.getFolder()
        return config.RestoreSettings(
            sourceType=sourceType,
            # remoteSource is transferred to destination before restoring begins
            # source is ignored for remote folders, as transfering the folder to local finishes the backup
            source=os.path.join(destination, os.path.basename(remoteSource)),
            destination=destination,
            remoteSource=remoteSource,
            **self.ui.restore1Server.getLogin())

    def on_restoreStartButton_clicked(self, widget):
        index = self.ui.restore1SourceTypeCombobox.get_selected()
        if index == Gtk.INVALID_LIST_POSITION:
            return False
        sourceType = SOURCE_TYPES[index]
        setOptions = backupName = None
        if sourceType == SourceType.SET:
            selected = self.ui.restore1SetNameCombobox.get_selected_item()
            item = self.ui.restore1SetDateCombobox.get_selected_item()
            if selected is None or item is None or item.setName != selected.get_string():
                self.app.displayInfo(self.ui.restore, _('Missing information'), _('Please select a backup date.'))
                return False
            backupName = item.name
            setOptions = config.BackupSetConf(sets.getPath(item.setName)).getOptions()
        elif sourceType == SourceType.LOCAL_ARCHIVE:
            filename = self.ui.restore1ArchiveEntry.get_text()
            if not filename:
                self.app.displayInfo(self.ui.main, _('Restore source'), _('Please enter the location of the local archive.'))
                return False
            elif not filename.endswith(config.ARCHIVE_EXTENSIONS):
                self.app.displayInfo(self.ui.restore, _('Wrong file type'),
                                 _('The file you selected is not a supported archive.\n' +
                                 'Supported archives types are tar with no, gzip, bzip2 or zstd compression.'))
                return False
        elif sourceType == SourceType.LOCAL_FOLDER:
            if not self.ui.restore1FolderEntry.get_text():
                self.app.displayInfo(self.ui.main, _('Restore source'), _('Please enter the location of the local folder.'))
                return False
        elif not self.ui.restore1Server.checkComplete():  # remote archive or remote folder
            return False

        settings = self.makeSettings(sourceType, setOptions, backupName)
        # finally...
        self.ui.restoreFinishButton.set_sensitive(False)
        self.ui.restoreFinishButton.show()
        self.ui.restoreStartButton.hide()
        self.ui.restoreCloseButton.hide()
        self.startRestore(settings)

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

    def on_restore1DestinationEntry_changed(self, widget):
        icon_name = widgets.get_access_icon_for_path(widget.get_text())
        self.ui.restore1DestinationPermissionImage.set_from_icon_name(icon_name)

    def on_restore1BrowseButton_clicked(self, widget):
        """Open the file browser to choose a folder"""
        widgets.choosePaths(self.ui.restore, _('Select a Folder'), Gtk.FileChooserAction.SELECT_FOLDER,
                            lambda paths: self.ui.restore1DestinationEntry.set_text(paths[0]))

    def on_restore1ArchiveBrowseButton_clicked(self, widget):
        """Open the file browser to choose a folder"""
        widgets.choosePaths(self.ui.restore, _('Select a Folder'), Gtk.FileChooserAction.OPEN,
                            lambda paths: self.ui.restore1ArchiveEntry.set_text(paths[0]))

    def on_restore1FolderBrowseButton_clicked(self, widget):
        """Open the file browser to choose a folder"""
        widgets.choosePaths(self.ui.restore, _('Select a Folder'), Gtk.FileChooserAction.SELECT_FOLDER,
                            lambda paths: self.ui.restore1FolderEntry.set_text(paths[0]))

    def startRestore(self, settings):
        """Start a restore with a config.RestoreSettings"""
        self.ui.restoreControlNotebook.set_current_page(1)

        def onFinished():
            self.ui.restoreFinishButton.set_sensitive(True)
            self.ui.restore2CancelRestoreButton.set_sensitive(False)

        self.app.runner = RestoreRunner(
            self.app, self.progress,
            lambda: restore.RestoreOperation(settings, self.app.logger),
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
                            onStarted=lambda: self.ui.restore2CancelRestoreButton.set_sensitive(True),
                            onFinished=onFinished)

    def cancelRestore(self):
        self.app.runner.cancel()
