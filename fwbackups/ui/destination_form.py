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
The parts of the pages and windows that ask for a destination or for a server
"""
import os

from gi.repository import GObject, Gtk

from fwbackups import const as constants
from fwbackups import sshconfig, widgets
from fwbackups.config import DestinationType
from fwbackups.i18n import _

# In the order of the combobox
DESTINATION_TYPES = (DestinationType.LOCAL, DestinationType.REMOTE)


def _template(fileName):
    return Gtk.Template(filename=os.path.join(constants.INSTALL_DIR, 'ui/gtk', fileName))


@_template('server_form.ui')
class ServerForm(Gtk.Grid):
    """Asks for a server, how to log in there and a folder on it"""
    __gtype_name__ = 'FwbackupsServerForm'

    hostEntry = Gtk.Template.Child()
    portSpin = Gtk.Template.Child()
    usernameEntry = Gtk.Template.Child()
    passwordEntry = Gtk.Template.Child()
    hidePasswordCheck = Gtk.Template.Child()
    folderLabel = Gtk.Template.Child()
    folderEntry = Gtk.Template.Child()
    testButton = Gtk.Template.Child()
    testProgress = Gtk.Template.Child()

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.app = None  # set by the page
        self.port = widgets.PortSpin(self.portSpin)
        self.progress = widgets.ProgressBar(self.testProgress)

    @GObject.Property(type=str)
    def folder_label(self):
        """The label of the entry for the folder"""
        return self.folderLabel.get_text()

    @folder_label.setter
    def folder_label(self, text):
        self.folderLabel.set_text(text)

    def getLogin(self):
        """Returns the options with which to log in, by name"""
        return {
            'remoteHost': self.hostEntry.get_text(),
            'remotePort': self.port.get(),
            'remoteUsername': self.usernameEntry.get_text(),
            'remotePassword': self.passwordEntry.get_text(),
        }

    def getFolder(self):
        """Returns the folder on the server"""
        return self.folderEntry.get_text()

    def showOptions(self, options):
        """Shows the server in a config.BackupOptions"""
        self.hostEntry.set_text(options.remoteHost)
        self.port.set(options.remotePort)
        self.usernameEntry.set_text(options.remoteUsername)
        self.passwordEntry.set_text(options.remotePassword)
        self.folderEntry.set_text(options.remoteFolder)
        self.hidePasswordCheck.set_active(True)

    def checkComplete(self):
        """Returns whether everything needed is filled in. Tells the user if not."""
        host = self.hostEntry.get_text()
        if host and (self.usernameEntry.get_text() or sshconfig.configuredUsername(host)) and self.getFolder():
            return True
        self.app.displayInfo(self.get_root(), _('Missing information'), _('Please fill in the Host, Username and Folder fields.'))
        return False

    @Gtk.Template.Callback()
    def onHidePasswordToggled(self, widget):
        """Should we display plaintext passwords instead of circles?"""
        self.passwordEntry.set_visibility(not widget.get_active())

    @Gtk.Template.Callback()
    def onTestClicked(self, widget):
        """Test the remote settings"""
        if self.checkComplete():
            login = self.getLogin()
            self.app.testConnection(self.get_root(), self.progress, login['remoteHost'], login['remoteUsername'],
                                    login['remotePassword'], login['remotePort'], self.getFolder())


@_template('destination_form.ui')
class DestinationForm(Gtk.Grid):
    """Asks for the destination of backups: a local folder or one on a server"""
    __gtype_name__ = 'FwbackupsDestinationForm'

    typeCombobox = Gtk.Template.Child()
    notebook = Gtk.Template.Child()
    localFolderAccessImage = Gtk.Template.Child()
    localFolderEntry = Gtk.Template.Child()
    browseButton = Gtk.Template.Child()
    server = Gtk.Template.Child()

    # Emitted when another type of destination is chosen
    type_changed = GObject.Signal()

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.app = None
        self.typeCombobox.set_active(0)

    def setup(self, app):
        """app: The fwbackupsApp, which shows messages"""
        self.app = self.server.app = app

    def getType(self):
        """Returns the config.DestinationType"""
        return DESTINATION_TYPES[self.typeCombobox.get_active()]

    def getOptions(self):
        """Returns the options that are filled in, by name"""
        return {
            'destinationType': self.getType(),
            'destination': self.localFolderEntry.get_text(),
            'remoteFolder': self.server.getFolder(),
            **self.server.getLogin(),
        }

    def showOptions(self, options):
        """Shows the destination in a config.BackupOptions"""
        self.typeCombobox.set_active(DESTINATION_TYPES.index(options.destinationType))
        self.localFolderEntry.set_text(options.destination)
        self.server.showOptions(options)

    def checkComplete(self):
        """Returns whether everything needed is filled in. Tells the user if not."""
        if self.getType() == DestinationType.REMOTE:
            return self.server.checkComplete()
        if self.localFolderEntry.get_text():
            return True
        self.app.displayInfo(self.get_root(), _('Missing information'), _('Please fill in the Folder field.'))
        return False

    @Gtk.Template.Callback()
    def onTypeChanged(self, widget):
        """Destination type changed"""
        self.notebook.set_current_page(widget.get_active())
        self.type_changed.emit()

    @Gtk.Template.Callback()
    def onLocalFolderChanged(self, widget):
        """Check the permissions when the folder changes"""
        self.localFolderAccessImage.set_from_icon_name(widgets.get_access_icon_for_path(widget.get_text()))

    @Gtk.Template.Callback()
    def onBrowseClicked(self, widget):
        """Open the file browser to choose a folder"""
        widgets.choosePaths(self.get_root(), _('Choose folder(s)'), Gtk.FileChooserAction.SELECT_FOLDER,
                            lambda paths: self.localFolderEntry.set_text(paths[0]))
