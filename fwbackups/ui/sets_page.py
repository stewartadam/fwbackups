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
The backup sets page of the main window
"""
import os

from gi.repository import Gtk, Pango

from fwbackups import const as constants
from fwbackups import sets, widgets
from fwbackups.diagnostics import Trigger
from fwbackups.i18n import _
from fwbackups.operations import Result, backup

from .operations import BackupRunner, Notification
from .page import MainPage, Page


class SetsPage(Page):
    """Lists the backup sets, and backs them up. Also has the set commands of the menus."""

    def setup(self):
        """Prepares the widgets"""
        self.backupProgress = widgets.ProgressBar(self.ui.main2BackupProgress)
        self.backupProgress.progressbar.set_text(_('Click \'Backup Set Now\' to begin'))
        self.exportView = widgets.ExportView(self.ui.ExportTreeview)
        self.names = Gtk.StringList.new([])
        selection = Gtk.SingleSelection.new(self.names)
        selection.set_autoselect(False)
        selection.set_can_unselect(True)
        selection.connect('notify::selected-item', self.updateSelectionActions)
        self.ui.main2Iconview.set_model(selection)
        self.updateSelectionActions()
        factory = Gtk.SignalListItemFactory()
        factory.connect('setup', self._setupTile)
        factory.connect('bind', self._bindTile)
        self.ui.main2Iconview.set_factory(factory)
        self.refresh()

    @staticmethod
    def _setupTile(factory, tile):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4,
                      margin_start=10, margin_end=10, margin_top=5, margin_bottom=5)
        box.append(Gtk.Image(icon_name='folder-symbolic', pixel_size=32))
        box.append(Gtk.Label(width_request=110, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                             lines=2, ellipsize=Pango.EllipsizeMode.END, justify=Gtk.Justification.CENTER))
        tile.set_child(box)

    @staticmethod
    def _bindTile(factory, tile):
        name = tile.get_item().get_string()
        tile.get_child().get_last_child().set_text(name)
        tile.get_child().set_tooltip_text(name)

    def _setNames(self):
        """Read the current set names in display order."""
        names = []
        self.app.logger.debug(_('Parsing configuration files'))
        for root, dirs, files in os.walk(constants.SETLOC):
            for name in sorted(files):
                if name.endswith('.conf') and not name.startswith('.conf'):
                    names.append(name.removesuffix('.conf'))
                else:
                    self.app.logger.warning(_('Refusing to parse file `%s\': configuration files must end in `.conf\'') % name)
        return names

    def refresh(self):
        """Rebuild all set choices together. Never carry a position across reloads."""
        names = self._setNames()
        self.ui.main2Iconview.get_model().unselect_all()
        self.names.splice(0, self.names.get_n_items(), names)
        picker = self.ui.restore1SetNameCombobox
        picker.remove_all()
        for name in names:
            picker.append_text(name)
        self.ui.TotalSetsLabel.set_text(str(len(names)))

    def _selectedName(self):
        item = self.ui.main2Iconview.get_model().get_selected_item()
        return item.get_string() if item is not None else None

    def on_main2Iconview_activate(self, widget, position):
        item = widget.get_model().get_item(position)
        if item is not None:
            self.app.setConfigurationWindow.editSet(item.get_string())

    def on_main2NewSetButton_clicked(self, widget):
        """New Set button in main"""
        self.app.setConfigurationWindow.newSet()

    def on_main2EditSetButton_clicked(self, widget):
        """Edit Set button in main"""
        setName = self._selectedName()
        if setName is None:
            self.app.displayWarning(self.ui.main, _('No set has been selected'), _('You must select a set to edit.'))
            return
        self.app.setConfigurationWindow.editSet(setName)

    def on_main2RemoveSetButton_clicked(self, widget):
        """Removes a set."""
        setName = self._selectedName()
        if setName is None:
            self.app.displayWarning(self.ui.main, _('No set has been selected'), _('You must select a set to remove.'))
            return
        setPath = sets.getPath(setName)
        self.app.displayConfirm(self.ui.main, _("Delete backup set '%s'?") % setName,
                                _("This action will permanently delete the backup set configuration. This action will not delete any existing backups, or files and folders associated with the set."),
                                onYes=lambda: self._removeSet(setName, setPath))

    def _removeSet(self, setName, setPath):
        """Removes a set and its schedule"""
        try:
            os.remove(setPath)
        except OSError as error:
            message = _('An error occured while removing set `%(a)s\':\n%(b)s') % {'a': setName, 'b': error}
            self.app.displayError(self.ui.main, _("Could not remove backup set '%s'") % setName, message)
            self.app.logger.error(message)
            self.refresh()
            return
        try:
            self.app.regenerateCrontab()
        except Exception as error:  # noqa: BLE001 - shown to the user
            message = _('An error occured while removing set `%(a)s\':\n%(b)s') % {'a': setName, 'b': error}
            self.app.displayError(self.ui.main, _("Could not remove the automated backup schedule for set '%s'") % setName, message)
            self.app.logger.error(message)
            self.refresh()
            return
        message = _('Removing set `%s\'') % setName
        self.app.statusbar.newmessage(message, 3)
        self.app.logger.debug(message)
        self.refresh()

    def updateSelectionActions(self, selection=None, prop=None):
        """An editor or operation can lock the grid without changing selection."""
        desired_state = self.ui.main2Iconview.get_sensitive() and self._selectedName() is not None
        action_names = ["edit_set1", "remove_set1", "duplicate_set1"]
        for action_name in action_names:
            action = self.app.lookup_action(action_name)
            action.set_enabled(desired_state)

    def on_main2BackupSetNowButton_clicked(self, widget):
        """Backup now button in main"""
        self.startBackup()

    def on_main2FinishBackupButton_clicked(self, widget):
        """Finish the backup"""
        self.app.operationInProgress = False
        self.backupProgress.set_fraction(0.0)
        self.app._toggleLocked(False)
        action_names = ["new_set1", "import_sets1", "export_sets1"]
        for action_name in action_names:
            action = self.app.lookup_action(action_name)
            action.set_enabled(True)

        self.backupProgress.set_text(_('Click \'Backup Set Now\' to begin'))
        self.app.setStatus(_('Idle'))
        self.ui.main2FinishBackupButton.hide()
        self.ui.main2CancelBackupButton.show()
        self.ui.main2CancelBackupButton.set_sensitive(False)
        self.refresh()

    def on_main2CancelBackupButton_clicked(self, widget):
        """Cancel set backup button in main"""
        self.cancelBackup()

    def on_main2RestoreSetButton_clicked(self, widget):
        """Restore button in main"""
        setName = self._selectedName()
        if setName is None:
            self.app.displayWarning(self.ui.main, _('No set has been selected'), _('You must select a set to restore.'))
            return
        self.app.restoreWindow.open(setName)

    def startBackup(self):
        """Start a set backup"""
        name = self._selectedName()
        if name is None:
            self.app.displayWarning(self.ui.main, _('No set has been selected'), _('You must select to initiate a manual set backup.'))
            return
        self.ui.mainControlNotebook.set_current_page(MainPage.SETS)
        self.ui.BackupSetsRadioTool.set_active(True)

        def onStarted():
            self.ui.main2CancelBackupButton.show()
            self.ui.main2CancelBackupButton.set_sensitive(True)

        def onFinished():
            self.ui.main2CancelBackupButton.hide()
            self.ui.main2FinishBackupButton.show()

        self.app.runner = BackupRunner(
            self.app, self.backupProgress,
            lambda: backup.SetBackupOperation(sets.getPath(name), forceRun=True, trigger=Trigger.WINDOW),
            started=Notification(constants.EventType.BACKUP_STARTED, _('Backup started'),
                                 _('Starting a set backup operation of \'%(a)s\'') % {'a': name}),
            ended={
                Result.SUCCESS: Notification(constants.EventType.BACKUP_COMPLETE, _('Backup complete'),
                                             _('Finished the automatic backup operation of set `%(a)s\'') % {'a': name},
                                             'transfer.complete'),
                Result.FAILED: Notification(constants.EventType.BACKUP_ERROR, _('Error during backup'),
                                            _('An error occured while performing the automatic backup operation of set `%(a)s\'') % {'a': name},
                                            'transfer.error'),
                Result.CANCELLED: Notification(constants.EventType.BACKUP_CANCELLED, _('Backup cancelled'),
                                               _('The automatic backup operation of set `%(a)s\' was cancelled') % {'a': name},
                                               'transfer.error'),
            },
            cancelAfterFailure=False)
        self.app.runner.run(lock=lambda: self.app._toggleLocked(True, [self.ui.BackupSetsRadioTool]), onStarted=onStarted,
                            onFinished=onFinished)

    def cancelBackup(self):
        self.app.runner.cancel()

    # FILE MENU
    def on_new_set1_activate(self, widget, user_data):
        """New Set entry in menu"""
        self.on_main2NewSetButton_clicked(widget)

    def on_import_sets1_activate(self, widget, user_data):
        """Import Set entry in menu"""
        widgets.choosePaths(self.ui.main, _('Choose file(s)'), Gtk.FileChooserAction.OPEN, self._importSets,
                            onCancelled=self.refresh, pattern=('*.conf', _('Configuration files (*.conf)')))

    def _importSets(self, paths):
        """Imports sets from these files"""
        for path in paths:
            sets.importSet(path)
        # Now that all sets have been imported, regenerate the crontab to schedule
        # the new backup sets.
        self.app.regenerateCrontab()
        self.refresh()

    def on_export_sets1_activate(self, widget, user_data):
        """Export Sets entry in menu"""
        self.exportView.refresh(self._setNames())
        self.ui.export_dia.set_transient_for(self.ui.main)
        self.ui.export_dia.show()

    def on_export_dia_response(self, dialog, response):
        """A button in the export dialog, or the dialog was closed"""
        if response == Gtk.ResponseType.OK:
            widgets.choosePaths(dialog, _('Choose folder(s)'), Gtk.FileChooserAction.SELECT_FOLDER,
                                self._exportSets, onCancelled=dialog.hide)
            return
        if response == Gtk.ResponseType.HELP:
            self.app.help()
        dialog.hide()

    def _exportSets(self, destinations):
        """Exports the selected sets to a folder"""
        folder = destinations[0]
        self._exportRemaining(self.exportView.selected_names(), folder)

    def _exportRemaining(self, setNames, folder):
        """Exports these sets, one at a time because a question can come in between"""
        if not setNames:
            self.app.displayInfo(self.ui.export_dia, _('Sets exported'), _('The selected sets were exported successfully.'),
                                 onClosed=self.ui.export_dia.hide)
            return
        setName, *remaining = setNames
        path = os.path.join(folder, "%s.conf" % setName)

        def export():
            sets.exportSet(setName, folder)
            self.app.logger.info(_('Exported set `%(a)s\' to `%(b)s\'') % {'a': setName, 'b': folder})
            exportOthers()

        def exportOthers():
            self._exportRemaining(remaining, folder)

        if os.path.exists(path):
            self.app.displayConfirm(self.ui.export_dia, _("File Exists"),
                                    _("'%s.conf' already exists! Would you like to overwrite it?") % setName,
                                    onYes=export, onNo=exportOthers)
        else:
            export()

    # EDIT MENU
    def on_edit_set1_activate(self, widget, user_data):
        """Edit Set entry in menu"""
        self.on_main2EditSetButton_clicked(None)

    def on_remove_set1_activate(self, widget, user_data):
        """Remove Set entry in menu"""
        self.on_main2RemoveSetButton_clicked(None)

    def on_duplicate_set1_activate(self, widget, user_data):
        """Duplicate Set entry in menu"""
        setName = self._selectedName()
        if setName is None:
            self.app.displayWarning(self.ui.main, _('No set has been selected'), _('You must select a set to duplicate.'))
            return
        sets.duplicateSet(setName)
        self.app.regenerateCrontab()
        self.refresh()
