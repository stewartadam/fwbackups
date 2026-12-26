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
from gi.repository import Gtk

from fwbackups import config, fwlogger, systemd, widgets
from fwbackups.i18n import _

from .page import Page


class PreferencesWindow(Page):
    """Shows and changes the preferences"""

    def show(self):
        """Shows the window with the current preferences"""
        prefs = config.PrefsConf()
        self.ui.preferences.show()
        self.ui.preferencesShowNotificationsCheck.set_active(prefs.getboolean('Preferences', 'ShowNotifications'))
        self.ui.preferencesAlwaysShowDebugCheck.set_active(prefs.getboolean('Preferences', 'AlwaysShowDebug'))
        # Not stored in the preferences: it is a setting of the system. cron always runs
        # backups while logged out.
        try:
            lingering = systemd.is_lingering() if systemd.is_available() else None
        except systemd.SystemdError as error:
            self.app.logger.logmsg('DEBUG', str(error))
            lingering = None
        self.ui.preferencesLingerCheck.set_visible(lingering is not None)
        self.lingering = lingering
        self.ui.preferencesLingerCheck.set_active(bool(lingering))
        tempDir = prefs.get('Preferences', 'TempDir')
        if (tempDir):
            self.ui.preferencesCustomizeTempDirCheck.set_active(True)
            self.ui.preferencesCustomizeTempDirEntry.set_text(tempDir)
        else:
            self.ui.preferencesCustomizeTempDirCheck.set_active(False)
            self.ui.preferencesCustomizeTempDirEntry.set_text('')
            self.ui.preferencesCustomizeTempDirEntry.set_sensitive(False)
            self.ui.preferencesCustomizeTempDirBrowseButton.set_sensitive(False)

    def on_preferencesShowNotificationsCheck_toggled(self, widget):
        """Show notifications check"""
        prefs = config.PrefsConf()
        # Notifications
        if self.ui.preferencesShowNotificationsCheck.get_active():
            prefs.set('Preferences', 'ShowNotifications', 1)
        else:
            prefs.set('Preferences', 'ShowNotifications', 0)

    def on_preferencesAlwaysShowDebugCheck_toggled(self, widget):
        """Set always debug"""
        prefs = config.PrefsConf()
        # Notifications
        if self.ui.preferencesAlwaysShowDebugCheck.get_active():
            prefs.set('Preferences', 'AlwaysShowDebug', 1)
            self.app.logger.setLevel(fwlogger.L_DEBUG)
        else:
            prefs.set('Preferences', 'AlwaysShowDebug', 0)
            self.app.logger.setLevel(fwlogger.L_INFO)

    def on_preferencesLingerCheck_toggled(self, widget):
        """Run backups while logged out check"""
        active = self.ui.preferencesLingerCheck.get_active()
        if self.lingering is None or active == self.lingering:
            return  # the window is being filled in
        try:
            systemd.set_lingering(active)
            self.lingering = active
        except systemd.SystemdError as error:
            self.app.logger.logmsg('ERROR', str(error))
            self.app.displayError(self.ui.preferences, _("Could not change if backups run while you are logged out"), str(error))
            self.ui.preferencesLingerCheck.set_active(self.lingering)

    def on_preferencesResetDontShowMeButton_clicked(self, widget, event=None):
        """Resets all "Don't show me again" messages"""
        prefs = config.PrefsConf()
        for option in list(prefs.getPreferences().keys()):
            if option.lower().startswith('dontshowme_'):
                prefs.set('Preferences', option, 0)
                self.app.logger.logmsg('DEBUG', _('Resetting preference \'%(a)s\' to 0') % {'a': option})

    def on_preferencesCustomizeTempDirCheck_toggled(self, widget):
        active = self.ui.preferencesCustomizeTempDirCheck.get_active()
        self.ui.preferencesCustomizeTempDirEntry.set_sensitive(active)
        self.ui.preferencesCustomizeTempDirBrowseButton.set_sensitive(active)
        if not active:
            self.ui.preferencesCustomizeTempDirEntry.set_text('')

    def on_preferencesCustomizeTempDirBrowseButton_clicked(self, widget):
        """Open the file browser"""
        widget = Gtk.FileChooserNative.new(_('Choose file(s)'), self.ui.main,
                                           Gtk.FileChooserAction.SELECT_FOLDER,
                                           _("_Open"), _("_Cancel"))
        fileDialog = widgets.PathDia(widget, _('Choose folder(s)'), self.ui.main,
                                     Gtk.FileChooserAction.SELECT_FOLDER,
                                     multiple=False)
        response = fileDialog.run()
        if response == Gtk.ResponseType.ACCEPT:
            tempDir = fileDialog.get_filenames()[0]
            self.ui.preferencesCustomizeTempDirEntry.set_text(tempDir)
        fileDialog.destroy()

    def on_preferencesCloseButton_clicked(self, widget):
        """Close the preferences window"""
        prefs = config.PrefsConf()

        tempDir = self.ui.preferencesCustomizeTempDirEntry.get_text()
        prefs.set('Preferences', 'TempDir', tempDir)
        self.ui.preferences.hide()
