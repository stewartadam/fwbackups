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
The parts of the pages and windows that ask how to make a backup
"""
import re

from gi.repository import Gtk

from fwbackups import capabilities
from fwbackups import const as constants
from fwbackups.capabilities import Capability
from fwbackups.config import Engine
from fwbackups.i18n import _

from . import option_widgets

# In display order
COMPRESSED_ENGINES = (Engine.TAR_GZ, Engine.TAR_BZ2, Engine.TAR_ZST)


@option_widgets.template('options_form.ui')
class OptionsForm(Gtk.Box):
    """Asks for the format of a backup and for what to include. What only sets have is
    hidden, until setupForSets() is called."""
    __gtype_name__ = 'FwbackupsOptionsForm'

    archiveRadio = Gtk.Template.Child()
    compressCheck = Gtk.Template.Child()
    compressCombo = Gtk.Template.Child()
    zstdMissingLabel = Gtk.Template.Child()
    copyRadio = Gtk.Template.Child()
    incrementalCheck = Gtk.Template.Child()
    optionsGrid = Gtk.Template.Child()
    enabledCheck = Gtk.Template.Child()
    recursiveCheck = Gtk.Template.Child()
    backupHiddenCheck = Gtk.Template.Child()
    followLinksCheck = Gtk.Template.Child()
    singleFilesystemCheck = Gtk.Template.Child()
    sparseCheck = Gtk.Template.Child()
    pkgListsToFileCheck = Gtk.Template.Child()
    diskInfoToFileCheck = Gtk.Template.Child()

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.compressionFormats = Gtk.StringList.new([
            _('gzip: fast, lightweight'), _('bzip2: slower, more efficient'), _('zstd: fastest, efficient'),
        ])
        # The engine isn't here: several widgets belong to it
        self.optionWidgets = {
            'recursive': self.recursiveCheck,
            'backupHidden': self.backupHiddenCheck,
            'followLinks': self.followLinksCheck,
            'singleFilesystem': self.singleFilesystemCheck,
            'sparse': self.sparseCheck,
            'pkgListsToFile': self.pkgListsToFileCheck,
            'diskInfoToFile': self.diskInfoToFileCheck,
        }

    def setupForSets(self):
        """Also asks for the options that only sets have"""
        self.optionWidgets['enabled'] = self.enabledCheck
        self.enabledCheck.set_visible(True)
        self.incrementalCheck.set_visible(True)
        self._updateIncremental()
        # Saves a row: there is space next to "Set is enabled"
        position = self.optionsGrid.get_layout_manager().get_layout_child(self.singleFilesystemCheck)
        position.set_column(1)
        position.set_row(0)

    def _updateIncremental(self):
        """Only copies can be incremental"""
        sensitive = not self.archiveRadio.get_active()
        self.incrementalCheck.set_sensitive(sensitive)
        if not sensitive:
            self.incrementalCheck.set_active(False)

    def _getEngine(self):
        if self.copyRadio.get_active():
            return Engine.RSYNC
        selected = self.compressCombo.get_selected()
        if self.compressCheck.get_active() and selected != Gtk.INVALID_LIST_POSITION:
            return COMPRESSED_ENGINES[selected]
        return Engine.TAR

    def getOptions(self):
        """Returns the options that are filled in, by name"""
        return {
            'engine': self._getEngine(),
            'incremental': self.incrementalCheck.get_active(),
            **option_widgets.getOptions(self.optionWidgets),
        }

    def showOptions(self, options):
        """Shows the options in a config.BackupOptions, or a config.SetOptions for sets"""
        option_widgets.showOptions(self.optionWidgets, options)
        if options.engine == Engine.RSYNC:
            self.copyRadio.set_active(True)
        else:
            self.archiveRadio.set_active(True)
        compressed = options.engine in COMPRESSED_ENGINES
        self.compressCheck.set_active(compressed)
        if compressed:
            self.compressCombo.set_selected(COMPRESSED_ENGINES.index(options.engine))
        self.incrementalCheck.set_active(options.incremental and self.incrementalCheck.get_sensitive())

    @Gtk.Template.Callback()
    def onArchiveToggled(self, widget):
        """Only archives can be compressed, and only copies can be incremental"""
        self.compressCheck.set_sensitive(widget.get_active())
        if not widget.get_active():
            self.compressCheck.set_active(False)
        self._updateIncremental()

    @Gtk.Template.Callback()
    def onCompressToggled(self, widget):
        """Unset the compression combo if not selected"""
        self.compressCombo.set_sensitive(widget.get_active())
        # A populated DropDown automatically selects an item.
        self.compressCombo.set_model(self.compressionFormats if widget.get_active() else None)

    @Gtk.Template.Callback()
    def onCompressionChanged(self, widget, prop):
        """zstd is the only one that a backup fails without and that is often missing"""
        missing = False
        if self._getEngine() == Engine.TAR_ZST:
            try:
                missing = Capability.ZSTD not in capabilities.detect()
            except capabilities.DetectionError:
                pass  # the backup will say why
        self.zstdMissingLabel.set_visible(missing)


def mixedWildcards(pattern):
    """Check one exclusion, ignoring escaped characters and bracket expressions."""
    wildcards = re.findall(r'\\.|\[[!^]?\]?[^\]]*\]|\*+|\?', pattern)
    return any(token.startswith('**') for token in wildcards) and any(token in ('*', '?') for token in wildcards)


@option_widgets.template('advanced_options_form.ui')
class AdvancedOptionsForm(Gtk.Grid):
    """Asks for the niceness and for what to exclude"""
    __gtype_name__ = 'FwbackupsAdvancedOptionsForm'

    niceScale = Gtk.Template.Child()
    excludesTextview = Gtk.Template.Child()
    wildcardWarning = Gtk.Template.Child()

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        if constants.UID == 0:  # only root may use these. The scale limits other values.
            self.niceScale.get_adjustment().set_lower(-20)
        self.optionWidgets = {'nice': self.niceScale, 'excludes': self.excludesTextview}

    def setup(self, options):
        """Update the warning when editing exclusions or switching backup types."""
        buffer = self.excludesTextview.get_buffer()

        def updateWarning(widget=None):
            archive = options.archiveRadio.get_active()
            patterns = buffer.get_property('text').split('\n')
            self.wildcardWarning.set_visible(archive and any(mixedWildcards(line) for line in patterns))

        buffer.connect('changed', updateWarning)
        options.archiveRadio.connect('toggled', updateWarning)
        updateWarning()

    def getOptions(self):
        """Returns the options that are filled in, by name"""
        return option_widgets.getOptions(self.optionWidgets)

    def showOptions(self, options):
        """Shows the options in a config.BackupOptions"""
        option_widgets.showOptions(self.optionWidgets, options)
