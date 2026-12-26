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
The preferences window
"""
import dataclasses
import logging

from gi.repository import Gtk

from fwbackups import config, widgets
from fwbackups.i18n import _

from .page import Page


class PreferencesWindow(Page):
    """Shows and changes the preferences"""

    def show(self):
        """Shows the window with the current preferences"""
        preferences = config.PrefsConf().getOptions()
        self.ui.preferences.show()
        self.ui.preferencesShowNotificationsCheck.set_active(preferences.showNotifications)
        self.ui.preferencesAlwaysShowDebugCheck.set_active(preferences.alwaysShowDebug)
        tempDir = preferences.tempDir
        if tempDir:
            self.ui.preferencesCustomizeTempDirCheck.set_active(True)
            self.ui.preferencesCustomizeTempDirEntry.set_text(tempDir)
        else:
            self.ui.preferencesCustomizeTempDirCheck.set_active(False)
            self.ui.preferencesCustomizeTempDirEntry.set_text('')
            self.ui.preferencesCustomizeTempDirEntry.set_sensitive(False)
            self.ui.preferencesCustomizeTempDirBrowseButton.set_sensitive(False)

    def on_preferencesShowNotificationsCheck_toggled(self, widget):
        """Show notifications check"""
        config.PrefsConf().update(showNotifications=self.ui.preferencesShowNotificationsCheck.get_active())

    def on_preferencesAlwaysShowDebugCheck_toggled(self, widget):
        """Set always debug"""
        active = self.ui.preferencesAlwaysShowDebugCheck.get_active()
        config.PrefsConf().update(alwaysShowDebug=active)
        self.app.logger.setLevel(logging.DEBUG if active else logging.INFO)

    def on_preferencesResetDontShowMeButton_clicked(self, widget, event=None):
        """Resets all "Don't show me again" messages"""
        names = [field.name for field in dataclasses.fields(config.Preferences) if field.name.startswith('dontShowMe_')]
        config.PrefsConf().update(**dict.fromkeys(names, False))
        for name in names:
            self.app.logger.debug(_('Resetting preference \'%(a)s\' to 0') % {'a': name})

    def on_preferencesCustomizeTempDirCheck_toggled(self, widget):
        active = self.ui.preferencesCustomizeTempDirCheck.get_active()
        self.ui.preferencesCustomizeTempDirEntry.set_sensitive(active)
        self.ui.preferencesCustomizeTempDirBrowseButton.set_sensitive(active)
        if not active:
            self.ui.preferencesCustomizeTempDirEntry.set_text('')

    def on_preferencesCustomizeTempDirBrowseButton_clicked(self, widget):
        """Open the file browser"""
        widgets.choosePaths(self.ui.main, _('Choose folder(s)'), Gtk.FileChooserAction.SELECT_FOLDER,
                            lambda paths: self.ui.preferencesCustomizeTempDirEntry.set_text(paths[0]))

    def on_preferencesCloseButton_clicked(self, widget):
        """Close the preferences window"""
        config.PrefsConf().update(tempDir=self.ui.preferencesCustomizeTempDirEntry.get_text())
        self.ui.preferences.hide()
