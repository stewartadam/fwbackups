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
The log page of the main window
"""
import os

from gi.repository import GLib, Gtk

from fwbackups import config, widgets
from fwbackups import const as constants
from fwbackups.i18n import _

from .page import Page


class LogPage(Page):
    """Shows the log, and clears it or saves it to a file"""

    def setup(self):
        """Shows the log so far, and new messages from now on"""
        self.app.logger.connect(self.onLogMessage)
        self._checkSize()
        self.logconsole = widgets.TextViewConsole(self.ui.LogViewerTextview)

    def _checkSize(self):
        """Check the log size, clear if needed"""
        statsize = int(os.stat(constants.LOGLOC)[6])
        if statsize >= 1048577:
            # 1048576B is 1MB.
            size = '%s KB' % (statsize / 1024)
            response = self.app.displayConfirm(None, _("Would you like to clean up the log file?"), _("The log file is becoming large (%s). Would you like to clear it? This will permanently remove all entries from the log.") % size)
            if response == Gtk.ResponseType.YES:
                logfh = open(constants.LOGLOC, 'w')
                logfh.write('')
                logfh.close()

    def onLogMessage(self, severity, message):
        """Show a message that was just written to the log file"""
        # idle_add because this is called from logger, in ANOTHER THREAD.
        GLib.idle_add(self.logconsole.loadNewMessages)

    def on_LogViewerRefreshButton_clicked(self, widget):
        """Refresh log viewer"""
        self.logconsole.clear()
        self.logconsole.goBottom()

    def on_LogViewerClearButton_clicked(self, widget):
        """Clear the log"""
        def clearlog():
            """Does the actual log clearing"""
            overwrite = open(constants.LOGLOC, 'w')
            overwrite.write('')
            overwrite.close()
            self.logconsole.clear()
            self.app.logger.logmsg('INFO', _('Log cleared'))

        prefs = config.PrefsConf()
        if int(prefs.get('Preferences', 'DontShowMe_ClearLog')) == 1:
            return clearlog()
        response, dontShowMe = self.app.displayConfirm(self.ui.main, _("Clear the old log entries?"),
                                                       _("This action will permanently remove all log entries."),
                                                       dontShowMe=True)
        if response == Gtk.ResponseType.YES:
            if dontShowMe:
                prefs.set('Preferences', 'DontShowMe_ClearLog', 1)
            else:
                prefs.set('Preferences', 'DontShowMe_ClearLog', 0)
            clearlog()

    def on_LogViewerSaveToFileButton_clicked(self, widget):
        """Save log to file"""
        widgets.choosePaths(self.ui.main, _('Choose a destination'), Gtk.FileChooserAction.SAVE,
                            lambda paths: self._saveTo(paths[0]))

    def _saveTo(self, saveFilename):
        """Copies the log to this file"""
        saveto = open(saveFilename, 'w')
        readfrom = open(constants.LOGLOC, 'r')
        saveto.write(readfrom.read())
        readfrom.close()
        saveto.close()
        self.app.logger.logmsg('DEBUG', _("Log saved to file `%s'") % saveFilename)
