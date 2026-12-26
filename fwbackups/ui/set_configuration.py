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
The window with the settings of a backup set
"""
import os
import time

from gi.repository import Gtk

import fwbackups
from fwbackups import config, sshconfig, widgets
from fwbackups import const as constants
from fwbackups.i18n import _

from .page import Page, limitNiceScale


class SetConfigurationWindow(Page):
    """Adds and edits backup sets"""

    def setup(self):
        """Prepares the widgets"""
        # What Save does: 'editingSet;<name of the set>', or None
        self.action = None
        self.testSettingsProgress = widgets.ProgressBar(self.ui.backupset2TestSettingsProgress)
        self.port = widgets.PortSpin(self.ui.backupset2PortSpin)
        self.pathView = widgets.PathView(self.ui.backupset1PathsTreeview, self.app.statusbar, self.ui, self.ui.backupset)
        limitNiceScale(self.ui.backupset5NiceScale)
        self.ui.backupsetControlNotebook.set_current_page(0)
        self.ui.backupset2DestinationTypeNotebook.set_show_tabs(False)
        self.ui.backupset4IncrementalCheck.set_active(False)
        self.ui.backupset2DestinationTypeCombobox.set_active(0)
        self.ui.backupset2HidePasswordCheck.set_active(True)

    def newSet(self):
        """Shows the window for a new set"""
        tempConfPath = os.path.join(constants.SETLOC, "temporary_config.conf")
        if os.path.exists(tempConfPath):
            try:
                os.remove(tempConfPath)
            except OSError:
                pass
        setConf = config.BackupSetConf(tempConfPath, True)
        self.showConfiguration(setConf)
        self.action = 'editingSet;temporary_config'
        self.app._toggleLocked(True, [self.ui.BackupSetsRadioTool, self.ui.backupset])
        self.ui.backupset.show()
        self.ui.backupset1NameEntry.set_text('')

    def editSet(self, setName):
        """Shows the window with the settings of this set"""
        self.action = 'editingSet;%s' % setName
        self.app._toggleLocked(True, [self.ui.BackupSetsRadioTool, self.ui.backupset])
        self.ui.backupset.show()
        setConf = config.BackupSetConf(os.path.join(constants.SETLOC, "%s.conf" % setName))
        self.showConfiguration(setConf)

    def on_backupset2LocalFolderEntry_changed(self, widget):
        """Called when the set destination entry changes.
            Check the permissions when the set destination change."""
        icon_name = widgets.get_access_icon_for_path(widget.get_text())
        self.ui.backupset2FolderPermissionImage.set_from_icon_name(icon_name)

    def on_backupset2HidePasswordCheck_toggled(self, widget):
        """Should we display plaintext passwords instead of circles?"""
        self.ui.backupset2PasswordEntry.set_visibility(not widget.get_active())

    # TAB 1: PATHS
    def on_backupset1PathsTreeview_row_activated(self, widget, path, column):
        """Double click on backupset1PathsTreeview"""
        self.pathView.editPath()

    def on_backupset1AddFolderButton_clicked(self, widget):
        """Add path"""
        self.pathView.addFolder()

    def on_backupset1AddFileButton_clicked(self, widget):
        """Add file"""
        self.pathView.addFile()

    def on_backupset1RemoveButton_clicked(self, widget):
        """Remove path"""
        self.pathView.removePath()

    # TAB 2: DESTINATION
    def on_backupset2DestinationTypeCombobox_changed(self, widget):
        """Destination type changed"""
        active = widget.get_active()
        self.ui.backupset2DestinationTypeNotebook.set_current_page(active)
        tables = [self.ui.backupset2DestinationTypeTable0, self.ui.backupset2DestinationTypeTable1]
        for table in tables:
            table.set_sensitive(False)
        tables[active].set_sensitive(True)

        # disable incremental for remote
        if active == 1:
            self.ui.backupset4IncrementalCheck.set_active(False)
            self.ui.backupset4IncrementalCheck.set_sensitive(False)
        else:
            self.ui.backupset4IncrementalCheck.set_sensitive(True)

    def on_backupset2FolderBrowseButton_clicked(self, widget):
        """Open the file browser to choose a folder"""
        widget = Gtk.FileChooserNative.new(_('Choose folder(s)'), self.ui.backupset,
                                           Gtk.FileChooserAction.SELECT_FOLDER,
                                           _("_Open"), _("_Cancel"))
        fileDialog = widgets.PathDia(widget, _('Choose folder(s)'), self.ui.backupset,
                                     Gtk.FileChooserAction.SELECT_FOLDER,
                                     multiple=False)
        response = fileDialog.run()
        if response == Gtk.ResponseType.ACCEPT:
            destination = fileDialog.get_filenames()[0]
            self.ui.backupset2LocalFolderEntry.set_text(destination)
        fileDialog.destroy()

    def on_backupset2TestSettingsButton_clicked(self, widget):
        """Test the remote settings"""
        host = self.ui.backupset2HostEntry.get_text()
        username = self.ui.backupset2UsernameEntry.get_text()
        password = self.ui.backupset2PasswordEntry.get_text()
        port = self.port.get()
        folder = self.ui.backupset2RemoteFolderEntry.get_text()
        if not (host and (username or sshconfig.configuredUsername(host)) and folder):
            self.app.displayInfo(self.ui.backupset, _("Missing information"), _('Please fill in the Host, Username and Folder fields.'))
            return False
        self.app.testConnection(self.ui.backupset, self.testSettingsProgress, host, username, password, port, folder)

    # TAB 3: TIMES
    # Time: Only/At
    def on_MonthOnlyBox_changed(self, widget):
        """Box changed; Set the right radiobutton"""
        self.ui.MonthOnly.set_active(True)

    def on_DaysWeekOnlyBox_changed(self, widget):
        """Box changed; Set the right radiobutton"""
        self.ui.DaysWeekOnly.set_active(True)

    def on_HoursAtBox_changed(self, widget):
        """Box changed; Set the right radiobutton"""
        self.ui.HoursAt.set_active(True)

    def on_MinutesOnlyScale_change_value(self, widget, scroll, value):
        """Scale changed; Set the right radiobutton"""
        self.ui.MinutesAt.set_active(True)

    # Time: Range (1)
    def on_MonthFromBox1_changed(self, widget):
        """Box changed; Set the right radiobutton"""
        self.ui.MonthFrom.set_active(True)

    def on_DaysWeekFromBox1_changed(self, widget):
        """Box changed; Set the right radiobutton"""
        self.ui.DaysWeekFrom.set_active(True)

    # Time: Range (2)
    def on_MonthFromBox2_changed(self, widget):
        """Box changed; Set the right radiobutton"""
        self.ui.MonthFrom.set_active(True)

    def on_DaysWeekFromBox2_changed(self, widget):
        """Box changed; Set the right radiobutton"""
        self.ui.DaysWeekFrom.set_active(True)

    def on_backupset3EasyConfigExpander_activate(self, widget):
        """Easy time config toggled: Reverse expanders"""
        self.ui.backupset3EasyConfigTable.set_sensitive(not self.ui.backupset3EasyConfigTable.get_property('sensitive'))
        self.ui.backupset3ManualConfigTable.set_sensitive(not self.ui.backupset3ManualConfigTable.get_property('sensitive'))
        time.sleep(0.2)
        self.ui.backupset3ManualConfigExpander.set_expanded(not self.ui.backupset3ManualConfigExpander.get_expanded())

    def on_backupset3ManualConfigExpander_activate(self, widget):
        """Manual time config toggled: Reverse expanders"""
        self.ui.backupset3EasyConfigTable.set_sensitive(not self.ui.backupset3EasyConfigTable.get_property('sensitive'))
        self.ui.backupset3ManualConfigTable.set_sensitive(not self.ui.backupset3ManualConfigTable.get_property('sensitive'))
        time.sleep(0.2)
        self.ui.backupset3EasyConfigExpander.set_expanded(not self.ui.backupset3EasyConfigExpander.get_expanded())

    # TAB 4: OPTIONS
    def on_backupset4EngineRadio1_toggled(self, widget):
        if self.ui.backupset4EngineRadio1.get_active():
            self.ui.backupset4CompressCheck.set_sensitive(True)
        else:
            self.ui.backupset4CompressCheck.set_sensitive(False)
            self.ui.backupset4CompressCheck.set_active(False)

    def on_backupset4EngineRadio2_toggled(self, widget):
        """Set the sensibility of Incremental"""
        if self.ui.backupset4EngineRadio2.get_active() and \
           self.ui.backupset2DestinationTypeCombobox.get_active() != 1:
            self.ui.backupset4IncrementalCheck.set_sensitive(True)
        else:
            self.ui.backupset4IncrementalCheck.set_sensitive(False)
            self.ui.backupset4IncrementalCheck.set_active(False)

    def on_backupset4IncrementalCheck_toggled(self, widget):
        """To Keep must be 0"""
        if self.ui.backupset4IncrementalCheck.get_active():
            self.ui.backupset4OldToKeepSpin.set_value(0.0)
            self.ui.backupset4OldToKeepSpin.set_sensitive(False)
        else:
            self.ui.backupset4OldToKeepSpin.set_sensitive(True)

    def on_backupset4CompressCheck_toggled(self, widget):
        """Unset the compression combo if not selected"""
        if self.ui.backupset4CompressCheck.get_active():
            self.ui.backupset4CompressCombo.set_sensitive(True)
            self.ui.backupset4CompressCombo.set_active(0)
        else:
            self.ui.backupset4CompressCombo.set_active(-1)
            self.ui.backupset4CompressCombo.set_sensitive(False)

    # SAVING AND SHOWING THE SETTINGS
    def _verifySetName(self, name, parent, entry):
        """Check if a filename exists, or if none is set."""
        if name is None or name == '':
            self.app.displayInfo(self.ui.backupset, _("Invalid set name"), _("Please enter a set name."))
            return False
        if name == 'temporary_config':
            self.app.displayInfo(self.ui.backupset, _("Invalid set name"), _("'temporary_name' is a reserved name. Please choose another name for the set."))
            return False
        if os.path.exists(os.path.join(constants.SETLOC, "%s.conf" % name)):
            response = self.app.displayConfirm(self.ui.backupset,
                                               _("Overwrite settings for set '%s'?") % name,
                                               _("This will overwrite the stored settings with the current ones. Are you sure you want to continue?"))
            if response == Gtk.ResponseType.NO:
                return False
        return name

    def _setDefaultTimes(self):
        """Set the default times (no manual, everything @ 12:00"""
        self.ui.ManualMinuteEntry.set_text('')
        self.ui.ManualHourEntry.set_text('')
        self.ui.ManualDaysOfMonthEntry.set_text('')
        self.ui.ManualMonthEntry.set_text('')
        self.ui.ManualDaysOfWeekEntry.set_text('')

        self.ui.MonthOnlyBox.set_active(0)
        self.ui.MonthFromBox1.set_active(0)
        self.ui.MonthFromBox2.set_active(0)

        self.ui.DaysWeekOnlyBox.set_active(0)
        self.ui.DaysWeekFromBox1.set_active(0)
        self.ui.DaysWeekFromBox2.set_active(0)

        self.ui.HoursAtBox.set_active(0)

        self.ui.MonthAll.set_active(True)
        self.ui.DaysWeekAll.set_active(True)
        self.ui.MonthAll.set_active(True)
        self.ui.HoursAt.set_active(True)
        self.ui.HoursAtBox.set_active(0)
        self.ui.MinutesAt.set_active(True)
        self.ui.MinutesAtScale.set_value(0.0)
        self.ui.backupset3EasyConfigExpander.set_expanded(True)
        self.ui.backupset3ManualConfigExpander.set_expanded(False)
        self.ui.backupset3EasyConfigTable.set_sensitive(True)
        self.ui.backupset3ManualConfigTable.set_sensitive(False)

    def _setDefaults(self):
        """Clean up for display"""
        self.ui.backupsetControlNotebook.set_current_page(0)
        self.ui.backupset2DestinationTypeNotebook.set_current_page(0)
        self.ui.backupset2HidePasswordCheck.set_active(True)
        self._setDefaultTimes()

    def showConfiguration(self, setConf):
        """Restore all the information from a .conf file"""
        self.ui.backupset1NameEntry.set_text(setConf.getSetName())
        # Restore times
        # FIXME: If this fails, we should set defaults instead of halting
        self._setDefaults()
        self.pathView.refresh(setConf)
        cron_is_custom = setConf.get('Times', 'Custom')
        cron_entry = setConf.get('Times', 'Entry').split(' ')
        if cron_is_custom.strip() == 'False':  # easy config used
            self.ui.backupset3EasyConfigExpander.set_expanded(True)
            self.ui.backupset3ManualConfigExpander.set_expanded(False)
            self.ui.backupset3EasyConfigTable.set_sensitive(True)
            self.ui.backupset3ManualConfigTable.set_sensitive(False)
            if cron_entry[0] == '*':  # Minute
                self.ui.MinutesAll.set_active(True)
            else:
                self.ui.MinutesAt.set_active(True)
                self.ui.MinutesAtScale.set_value(float(cron_entry[0]))
            # Hour
            if cron_entry[1] == '*':
                self.ui.HoursAll.set_active(True)
            else:
                self.ui.HoursAt.set_active(True)
                self.ui.HoursAtBox.set_active(int(cron_entry[1]))
            # l[2] **Days of month would go here
            # Months
            cron_is_custom = cron_entry[3].split('-')
            if cron_entry[3] == '*':
                self.ui.MonthAll.set_active(True)
            elif len(cron_is_custom) == 1:  # only one month
                self.ui.MonthOnly.set_active(True)
                self.ui.MonthOnlyBox.set_active(int(cron_entry[3]) - 1)
            elif len(cron_is_custom) == 3:  # 2x range of months
                self.ui.MonthFrom.set_active(True)
                self.ui.MonthFromBox1.set_active(int(cron_is_custom[1].split(',')[1]) - 1)
                self.ui.MonthFromBox2.set_active(int(cron_is_custom[1].split(',')[0]) - 1)
            else:  # range of months
                self.ui.MonthFrom.set_active(True)
                self.ui.MonthFromBox1.set_active(int(cron_is_custom[0]) - 1)
                self.ui.MonthFromBox2.set_active(int(cron_is_custom[1]) - 1)
            # Day of Week
            cron_is_custom = cron_entry[4].split('-')
            if cron_entry[4] == '*':
                self.ui.DaysWeekAll.set_active(True)
            elif len(cron_is_custom) == 1:  # only one day
                self.ui.DaysWeekOnly.set_active(True)
                self.ui.DaysWeekOnlyBox.set_active(int(cron_entry[4]))
            elif len(cron_is_custom) == 3:  # 2x range of days
                self.ui.DaysWeekFrom.set_active(True)
                self.ui.DaysWeekFromBox1.set_active(int(cron_is_custom[1].split(',')[1]))
                self.ui.DaysWeekFromBox2.set_active(int(cron_is_custom[1].split(',')[0]))
            else:  # range of days
                self.ui.DaysWeekFrom.set_active(True)
                self.ui.DaysWeekFromBox1.set_active(int(cron_is_custom[0]))
                self.ui.DaysWeekFromBox2.set_active(int(cron_is_custom[1]))
        else:  # fill the manual fields
            self.ui.backupset3EasyConfigExpander.set_expanded(False)
            self.ui.backupset3ManualConfigExpander.set_expanded(True)
            self.ui.backupset3EasyConfigTable.set_sensitive(False)
            self.ui.backupset3ManualConfigTable.set_sensitive(True)
            try:
                self.ui.ManualMinuteEntry.set_text(cron_entry[0])
                self.ui.ManualHourEntry.set_text(cron_entry[1])
                self.ui.ManualDaysOfMonthEntry.set_text(cron_entry[2])
                self.ui.ManualMonthEntry.set_text(cron_entry[3])
                self.ui.ManualDaysOfWeekEntry.set_text(cron_entry[4])
            except IndexError:  # list isn't long enough - something's gone horrible wrong.
                self.app.displayInfo(self.ui.backupset,
                                     _("Error parsing configuration file"),
                                     _("fwbackups will using the default times instead."))
                self._setDefaultTimes()
        # Restore destination
        cron_is_custom = setConf.get('Options', 'DestinationType')
        if cron_is_custom == 'local':
            # stupid hack because the combobox may not change but
            # the notebook is reset in setdefaults
            self.ui.backupset2DestinationTypeCombobox.set_active(1)
            self.ui.backupset2DestinationTypeCombobox.set_active(0)
        elif cron_is_custom == 'remote (ssh)':
            self.ui.backupset2DestinationTypeCombobox.set_active(0)
            self.ui.backupset2DestinationTypeCombobox.set_active(1)
        else:
            raise fwbackups.fwbackupsError(_('Unknown destination type `%s\'') % cron_is_custom)
        self.ui.backupset2HostEntry.set_text(setConf.get('Options', 'RemoteHost'))
        self.port.set(setConf.get('Options', 'RemotePort'))
        self.ui.backupset2UsernameEntry.set_text(setConf.get('Options', 'RemoteUsername'))
        self.ui.backupset2PasswordEntry.set_text(config.decodePassword(setConf.get('Options', 'RemotePassword')))
        self.ui.backupset2RemoteFolderEntry.set_text(setConf.get('Options', 'RemoteFolder'))
        cron_is_custom = setConf.get('Options', 'Destination')
        self.ui.backupset2LocalFolderEntry.set_text(cron_is_custom)

        # Restore options
        self.ui.backupset4EnableCheck.set_active(setConf.get('Options', 'Enabled') == '1')
        self.ui.backupset4RecursiveCheck.set_active(setConf.get('Options', 'Recursive') == '1')
        self.ui.backupset4PkgListsToFileCheck.set_active(setConf.get('Options', 'PkgListsToFile') == '1')
        self.ui.backupset4DiskInfoToFileCheck.set_active(setConf.get('Options', 'DiskInfoToFile') == '1')
        self.ui.backupset4BackupHiddenCheck.set_active(setConf.get('Options', 'BackupHidden') == '1')
        self.ui.backupset4SingleFilesystemCheck.set_active(setConf.get('Options', 'SingleFilesystem') == '1')
        self.ui.backupset4SparseCheck.set_active(setConf.get('Options', 'Sparse') == '1')
        self.ui.backupset4FollowLinksCheck.set_active(setConf.get('Options', 'FollowLinks') == '1')

        # The following options may be enabled depending on the engine selection
        # We don't want any UI leftovers from the last time we opened a set, so
        # disable them now and re-enable them later if applicable.
        self.ui.backupset4IncrementalCheck.set_active(False)
        self.ui.backupset4CompressCheck.set_active(False)
        self.ui.backupset4CompressCheck.emit('toggled')  # unsets the combobox
        # Check the engine types
        cron_is_custom = setConf.get('Options', 'Engine')
        if cron_is_custom == "tar":
            self.ui.backupset4EngineRadio1.set_active(True)
        elif cron_is_custom == "rsync":
            self.ui.backupset4EngineRadio2.set_active(True)
            y = setConf.get('Options', 'Incremental')
            if y == '1':
                self.ui.backupset4IncrementalCheck.set_active(True)
        elif cron_is_custom == "tar.gz":
            self.ui.backupset4EngineRadio1.set_active(True)
            self.ui.backupset4CompressCheck.set_active(True)
            self.ui.backupset4CompressCombo.set_active(0)
        elif cron_is_custom == "tar.bz2":
            self.ui.backupset4EngineRadio1.set_active(True)
            self.ui.backupset4CompressCheck.set_active(True)
            self.ui.backupset4CompressCombo.set_active(1)
        # This ensures that incremental is at the proper sensitivity even if rsync
        # wasn't clicked on/off
        self.ui.backupset4EngineRadio2.emit('toggled')
        self.ui.backupset4OldToKeepSpin.set_value(float(setConf.get('Options', 'OldToKeep')))
        # Advanced entries
        self.ui.backupset5NiceScale.set_value(float(setConf.get('Options', 'Nice')))
        self.ui.backupset5CommandBeforeEntry.set_text(setConf.get('Options', 'CommandBefore'))
        self.ui.backupset5CommandAfterEntry.set_text(setConf.get('Options', 'CommandAfter'))
        self.ui.backupset5ExcludesTextview.get_buffer().set_text(setConf.get('Options', 'Excludes'))

    def saveConfiguration(self, setConf):
        """Save all the information to a .conf file, add to crontab"""
        # Generate a list of paths
        paths = []
        treeiter = self.pathView.liststore.get_iter_first()
        while treeiter:
            # UI requires we store UTF-8 encoded strings, so we must decode from UTF-8
            path = self.pathView.liststore.get_value(treeiter, 1)
            paths.append(path)
            treeiter = self.pathView.liststore.iter_next(treeiter)
        # Configure the Times dict
        times = {}
        if self.ui.backupset3EasyConfigExpander.get_expanded():
            # Easy configuration, must generate the crontab line manually
            times["Custom"] = False
            entry = []
            # Order of appends must be same as crontab
            # Minutes
            if self.ui.MinutesAll.get_active():
                entry.append('*')
            if self.ui.MinutesAt.get_active():
                entry.append(str(int(self.ui.MinutesAtScale.get_value())))
            # Hours
            if self.ui.HoursAll.get_active():
                entry.append('*')
            if self.ui.HoursAt.get_active():
                entry.append(str(self.ui.HoursAtBox.get_active()))
            # Days of month
            entry.append('*')
            # Months
            if self.ui.MonthAll.get_active():
                entry.append('*')
            elif self.ui.MonthOnly.get_active():
                entry.append(str(self.ui.MonthOnlyBox.get_active() + 1))
            elif self.ui.MonthFrom.get_active():
                from1 = int(self.ui.MonthFromBox1.get_active()) + 1
                from2 = int(self.ui.MonthFromBox2.get_active()) + 1
                if from1 > from2:
                    entry.append('1-%i,%i-12' % (from2, from1))
                else:
                    entry.append('%i-%i' % (from1, from2))
            # Days of week
            if self.ui.DaysWeekAll.get_active():
                entry.append('*')
            if self.ui.DaysWeekOnly.get_active():
                entry.append(str(self.ui.DaysWeekOnlyBox.get_active()))
            if self.ui.DaysWeekFrom.get_active():
                from1 = int(self.ui.DaysWeekFromBox1.get_active())
                from2 = int(self.ui.DaysWeekFromBox2.get_active())
                if from1 > from2:
                    entry.append('0-%i,%i-7' % (from2, from1))
                else:
                    entry.append('%i-%i' % (from1, from2))
        else:
            # Custom format, do not validate
            times["Custom"] = True
            entry = []
            entry.append(self.ui.ManualMinuteEntry.get_text().strip())
            entry.append(self.ui.ManualHourEntry.get_text())
            entry.append(self.ui.ManualDaysOfMonthEntry.get_text().strip())
            entry.append(self.ui.ManualMonthEntry.get_text().strip())
            entry.append(self.ui.ManualDaysOfWeekEntry.get_text().strip())
        times["Entry"] = ' '.join(entry)
        # Configure the Options dict
        options = {}
        # Destination
        t = self.ui.backupset2DestinationTypeCombobox.get_active()
        if t == 0:
            dtype = 'local'
        elif t == 1:
            dtype = 'remote (ssh)'
        options["DestinationType"] = dtype
        options["RemoteHost"] = self.ui.backupset2HostEntry.get_text()
        options["RemoteUsername"] = self.ui.backupset2UsernameEntry.get_text()
        options["RemotePassword"] = config.encodePassword(self.ui.backupset2PasswordEntry.get_text())
        options["RemotePort"] = self.port.get()
        options["RemoteFolder"] = self.ui.backupset2RemoteFolderEntry.get_text()
        options["Destination"] = self.ui.backupset2LocalFolderEntry.get_text()
        # Save options
        options["Enabled"] = int(self.ui.backupset4EnableCheck.get_active())
        options["Recursive"] = int(self.ui.backupset4RecursiveCheck.get_active())
        options["PkgListsToFile"] = int(self.ui.backupset4PkgListsToFileCheck.get_active())
        options["DiskInfoToFile"] = int(self.ui.backupset4DiskInfoToFileCheck.get_active())
        options["BackupHidden"] = int(self.ui.backupset4BackupHiddenCheck.get_active())
        options["SingleFilesystem"] = int(self.ui.backupset4SingleFilesystemCheck.get_active())
        options["Sparse"] = int(self.ui.backupset4SparseCheck.get_active())
        options["FollowLinks"] = int(self.ui.backupset4FollowLinksCheck.get_active())
        options["Incremental"] = int(self.ui.backupset4IncrementalCheck.get_active())
        if self.ui.backupset4EngineRadio1.get_active():
            engine = 'tar'
            # did we enable compression?
            if self.ui.backupset4CompressCheck.get_active():
                active = self.ui.backupset4CompressCombo.get_active()
                if active == 0:
                    engine += '.gz'
                elif active == 1:
                    engine += '.bz2'
        elif self.ui.backupset4EngineRadio2.get_active():
            engine = 'rsync'
        options["Engine"] = engine
        options["CommandBefore"] = self.ui.backupset5CommandBeforeEntry.get_text()
        options["CommandAfter"] = self.ui.backupset5CommandAfterEntry.get_text()
        options["OldToKeep"] = self.ui.backupset4OldToKeepSpin.get_value()
        start, end = self.ui.backupset5ExcludesTextview.get_buffer().get_bounds()
        options["Excludes"] = self.ui.backupset5ExcludesTextview.get_buffer().get_text(start, end, False)
        nice = int(self.ui.backupset5NiceScale.get_value())
        options["Nice"] = nice
        # Incase they copied configs with a niceness preset, reset it to 0
        # so the backup doesn't fail before it starts.
        if constants.UID != 0 and nice < 0:
            options["Nice"] = 0
        # Finally, save all the information
        setConf.save(paths, options, times)

    def on_backupsetApplyButton_clicked(self, widget):
        """Apply changes to backupset"""
        active = self.ui.backupset2DestinationTypeCombobox.get_active()
        if active == 0:  # local
            if not self.ui.backupset2LocalFolderEntry.get_text():
                self.app.displayInfo(self.ui.main, _('Missing information'), _('Please fill in the Folder field.'))
                return
        elif active == 1:  # remote
            host = self.ui.backupset2HostEntry.get_text()
            if not host or not (self.ui.backupset2UsernameEntry.get_text() or sshconfig.configuredUsername(host))\
                    or not self.ui.backupset2RemoteFolderEntry.get_text():
                self.app.displayInfo(self.ui.backupset, _('Missing information'), _('Please fill in the Host, Username and Folder fields.'))
                return
        newName = self._verifySetName(self.ui.backupset1NameEntry.get_text(),
                                      self.ui.backupset,
                                      self.ui.backupset1NameEntry)
        if newName is False:
            return
        newPath = os.path.join(constants.SETLOC, "%s.conf" % newName)
        # Save the new set configuration before anything else changes
        isNewFile = not os.path.exists(newPath)
        try:
            setConf = config.BackupSetConf(newPath, True)
            self.saveConfiguration(setConf)
        except Exception as error:
            # Don't leave a set behind that has only default settings
            if isNewFile and os.path.exists(newPath):
                os.remove(newPath)
            self.app.logger.logmsg('ERROR', _("Could not save set '%(a)s': %(b)s") % {'a': newName, 'b': error})
            self.app.displayError(self.ui.backupset, _("Could not save set '%s'") % newName,
                                  _("Your changes were not saved and the previous settings were kept. The following error occurred:\n%s") % error)
            return False
        # editing a set - check if we need to rename
        if self.action is not None:
            action, name = self.action.split(';')
            if name != newName:
                self.action = '%s;%s' % (action, newName)
                namepath = os.path.join(constants.SETLOC, "%s.conf" % name)
                # Where file names ignore case, both names can be the same file
                if os.path.isfile(namepath) and not os.path.samefile(namepath, newPath):
                    try:
                        os.remove(namepath)
                        self.app.logger.logmsg('DEBUG', _("Renaming set `%(a)s' to `%(b)s") % {'a': name, 'b': newName})
                    except OSError as error:
                        self.app.logger.logmsg('DEBUG', _("Renaming set `%(a)s' to `%(b)s failed: %(c)s") % {'a': name, 'b': newName, 'c': error})
                        self.app.displayInfo(self.ui.backupset, _("Could not rename set '%(a)s' to '%(b)s'") % {'a': name, 'b': newName}, str(error))
        # Update the schedule
        try:
            self.app.regenerateCrontab()
        except Exception as error:
            self.app.displayInfo(self.ui.backupset,
                                 _("Error creating the automated backup schedules"),
                                 _('The crontab could not be written because an error occured:\n%s') % error)
        if self.action is None:  # creating a set
            message = _('Creating set `%s\'') % newName
            self.app.statusbar.newmessage(message, 3)
            self.app.logger.logmsg('DEBUG', message)
        else:  # editing a set
            message = _('Saving changes to set `%s\'') % newName
            self.app.statusbar.newmessage(message, 3)
            self.app.logger.logmsg('DEBUG', message)
        self.action = None
        self.ui.backupset.hide()
        self.app._toggleLocked(False)
        self.app.setsPage.refresh()

    def on_backupsetCancelButton_clicked(self, widget):
        """Cancel - Run and hide!"""
        tempConfigPath = os.path.join(constants.SETLOC, "temporary_config.conf")
        if os.path.exists(tempConfigPath):
            try:
                os.remove(tempConfigPath)
            except OSError:
                pass
        self.ui.backupset.hide()
        self.app._toggleLocked(False)

    def on_backupsetHelpButton_clicked(self, widget):
        """Open help/docs"""
        self.app.help()
