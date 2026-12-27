# Copyright (C) 2023 Stewart Adam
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
Classes used by the GUI, mostly to make callbacks easier
"""
import os

import gi

import fwbackups
from fwbackups import fwlogger
from fwbackups.i18n import _

from . import const as constants

gi.require_version('Gtk', '4.0')
from gi.repository import Gio, GLib, GObject, Gtk, Pango


class TextViewConsole:
    """Encapsulate a Gtk.TextView"""

    def __init__(self, textview, default_style=None, font=None, color=None):
        """Initialize, define styles"""
        self.textview = textview
        self.buffer = self.textview.get_buffer()
        self.endMark = self.buffer.create_mark("End", self.buffer.get_end_iter(), False)
        self.startMark = self.buffer.create_mark("Start", self.buffer.get_start_iter(), False)

        # setup styles
        self.style_banner = Gtk.TextTag.new("banner")
        self.style_banner.set_property("foreground", "saddle brown")
        self.style_banner.set_property("family", "Monospace")
        self.style_banner.set_property("size_points", 8)

        self.style_ps1 = Gtk.TextTag.new("ps1")
        self.style_ps1.set_property("editable", False)
        if color:
            self.style_ps1.set_property("foreground", color)
        else:
            self.style_ps1.set_property("foreground", "DarkOrchid4")
        if font:
            self.style_ps1.set_property("font", font)
        else:
            self.style_ps1.set_property("family", "Monospace")
            self.style_ps1.set_property("size_points", 8)

        self.style_ps2 = Gtk.TextTag.new("ps2")
        self.style_ps2.set_property("foreground", "DarkOliveGreen")
        self.style_ps2.set_property("editable", False)
        self.style_ps2.set_property("font", "Monospace")

        self.style_out = Gtk.TextTag.new("stdout")
        self.style_out.set_property("foreground", "midnight blue")
        self.style_out.set_property("family", "Monospace")
        self.style_out.set_property("size_points", 8)

        self.style_err = Gtk.TextTag.new("stderr")
        self.style_err.set_property("foreground", "red")
        if font:
            self.style_err.set_property("font", font)
        else:
            self.style_err.set_property("family", "Monospace")
            self.style_err.set_property("size_points", 8)

        self.style_warn = Gtk.TextTag.new("warn")
        self.style_warn.set_property("foreground", "darkorange")
        if font:
            self.style_warn.set_property("font", font)
        else:
            self.style_warn.set_property("family", "Monospace")
            self.style_warn.set_property("size_points", 8)

        self.buffer.get_tag_table().add(self.style_banner)
        self.buffer.get_tag_table().add(self.style_ps1)
        self.buffer.get_tag_table().add(self.style_ps2)
        self.buffer.get_tag_table().add(self.style_out)
        self.buffer.get_tag_table().add(self.style_err)
        self.buffer.get_tag_table().add(self.style_warn)

        if default_style:
            self.default_style = default_style
        else:
            self.default_style = self.style_out

        # Whether to keep the end in view: not while the user has scrolled up to read
        self.following = True
        self.lastValue = self.lastUpper = 0
        self.adjustment = self.textview.get_vadjustment()
        self.adjustment.connect('changed', self.on_resized)
        self.adjustment.connect('value-changed', self.on_scrolled)

        # fill it with content
        self.history()

        # load what other processes write, such as scheduled backups
        try:
            self.monitor = Gio.File.new_for_path(str(constants.LOGLOC)).monitor_file(Gio.FileMonitorFlags.NONE, None)
            self.monitor.connect('changed', lambda *args: self.loadNewMessages())
        except GLib.Error as error:
            fwlogger.getLogger().warning(_('Could not watch the log file for changes: %s') % error.message)

    def on_resized(self, adjustment):
        """The text or the view changed size. GTK measures long text in steps, so this
        can happen several times after text is added."""
        if self.following:
            self.goBottom()

    def on_scrolled(self, adjustment):
        """Stop following when the user scrolls up, and start again at the end"""
        value, upper = adjustment.get_value(), adjustment.get_upper()
        if value >= upper - adjustment.get_page_size() - 20:  # about a line
            self.following = True
        elif value < self.lastValue and upper == self.lastUpper:
            # GTK also moves the view itself, but only while the text changes size
            self.following = False
        self.lastValue, self.lastUpper = value, upper

    def changeStyle(self, color, font, style=None):
        """Change the text style"""
        if not style:
            self.default_style.set_property("foreground", color)
            self.default_style.set_property("font", font)
        else:
            style.set_property("foreground", color)
            style.set_property("font", font)

    def write_line(self, txt, style=None):
        """
        Write a line to the bottom of textview.
          txt: Text to write
          style: (optional) Predefinded pango style to use.
        """
        end = self.buffer.get_end_iter()
        if style is None:
            self.buffer.insert_with_tags(end, txt, self.default_style)
        else:
            self.buffer.insert_with_tags(end, txt, style)

    def clear(self):
        """Empty the view and load the log file again"""
        self.goBottom()
        self.buffer.set_text('')
        self.history()

    def goTop(self):
        self.textview.scroll_to_iter(self.buffer.get_start_iter(), 0.0, False, 0, 0)

    def goBottom(self):
        """Scroll to the end and stay there when messages are added"""
        self.following = True
        self.adjustment.set_value(self.adjustment.get_upper() - self.adjustment.get_page_size())

    def write_log_line(self, i):
        """Wrapper for write_line for log messages"""
        errType = i.split(' ')
        if len(errType) >= 5:
            if errType[4] in ['CRITICAL', 'ERROR']:
                self.write_line('%s%s' % (i, os.linesep), self.style_err)
            elif errType[4] == 'WARNING':
                self.write_line('%s%s' % (i, os.linesep), self.style_warn)
            else:
                self.write_line('%s%s' % (i, os.linesep), self.style_ps1)
        else:
            self.write_line('%s%s' % (i, os.linesep), self.style_ps1)

    def history(self):
        """Get + print all old log messages stored in the log file"""
        self.reader = fwlogger.LogReader(constants.LOGLOC)
        lines = self.reader.read()
        if lines:
            self.write_line('-- %s --%s%s' % (_('Previous log messages'), os.linesep, os.linesep), self.style_ps2)
            for i in lines:
                self.write_log_line(i)
            self.write_log_line('')
        else:
            self.write_line('-- %s --%s' % (_('No previous log messages to display'), os.linesep), self.style_ps2)
        self.write_line('-- %s --%s%s' % (_('Current session\'s log messages'), os.linesep, os.linesep), self.style_ps2)

    def loadNewMessages(self):
        """Show what was added to the log file since it was last read"""
        lines = self.reader.read()
        if lines is None:  # cleared or replaced
            self.clear()
            return
        for i in lines:
            self.write_log_line(i)


class StatusBar:
    def __init__(self, widget):
        """Initialize.
          widget: GTK widget to use as the statusbar
      """
        self.statusbar = widget
        self.message_timer = None

    def newmessage(self, message, seconds=3):
        """New message in status bar.
          message: Message to display
          seconds: number of seconds to display the message
               defaults to three.
      """
        if self.message_timer is not None:
            GLib.Source.remove(self.message_timer)
            self.message_timeout()
        self.statusbar.push(1, message)
        self.message_timer = GLib.timeout_add(seconds * 1000, self.message_timeout)

    def message_timeout(self):
        """Remove a message from the statusbar"""
        self.statusbar.pop(1)
        self.message_timer = None
        return GLib.SOURCE_REMOVE


class ProgressBar:
    def __init__(self, widget, ms=15):
        """Wrapper for pulsing a progressbar every 'ms' milliseconds"""
        self.progressbar = widget
        self.ms = ms
        self.pulsing = False
        self.set_pulse_step(0.01)

    def set_pulse_step(self, step):
        """Wrapper: See GTK+ help"""
        return self.progressbar.set_pulse_step(step)

    def set_fraction(self, fraction):
        """Wrapper: See GTK+ help"""
        return self.progressbar.set_fraction(fraction)

    def _pulse(self):
        """Pulse the progressbar."""
        self.progressbar.pulse()
        # Has to return true to happen again
        return True

    def startPulse(self):
        """Start auto-pulsing the progressbar"""
        if self.pulsing:
            self.stopPulse()
        self.pulsing = True
        self.pulsetimer = GLib.timeout_add(self.ms, self._pulse)

    def stopPulse(self):
        """Stop auto-pulsing the progressbar"""
        if self.pulsing:
            GLib.Source.remove(self.pulsetimer)
        self.progressbar.set_fraction(0)
        self.pulsing = False
        return True

    def setMs(self, ms):
        """Sets the progressbar pulse step interval"""
        self.ms = int(ms)
        if self.pulsing:
            self.stopPulse()
            self.startPulse()

    def set_text(self, text):
        """Set the progressbar's text"""
        self.progressbar.set_text(text)


# The choosers that are open. Nothing else refers to them until the user answers.
_openChoosers = set()


def choosePaths(parent, title, action, onChosen, onCancelled=None, multiple=False, pattern=None):
    """Asks for a file or folder, and returns without waiting for the answer. onChosen is
    called with the list of paths that the user chose.
      action: A Gtk.FileChooserAction
      onCancelled: Called if the user chose nothing
      multiple: Whether more than one can be chosen
      pattern: Tuple with the pattern of the files to show and its description"""
    acceptLabel = _("_Save") if action == Gtk.FileChooserAction.SAVE else _("_Open")
    dialog = Gtk.FileChooserNative.new(title, parent, action, acceptLabel, _("_Cancel"))
    dialog.set_select_multiple(multiple)
    if pattern:
        ffilter = Gtk.FileFilter()
        ffilter.add_pattern(pattern[0])
        ffilter.set_name(pattern[1])
        dialog.add_filter(ffilter)

    def onResponse(dialog, response):
        paths = [gfile.get_path() for gfile in dialog.get_files()]
        _openChoosers.discard(dialog)
        dialog.destroy()
        if response == Gtk.ResponseType.ACCEPT:
            onChosen(paths)
        elif onCancelled:
            onCancelled()

    dialog.connect('response', onResponse)
    _openChoosers.add(dialog)
    dialog.show()


class PathItem(GObject.Object):
    def __init__(self, path):
        super().__init__()
        self.path = path
        self.access = fwbackups.CheckPerms(path, mustExist=True)


class PathView:
    """An ordered list of backup paths with independent multiple selection."""

    def __init__(self, view, statusbar, parent):
        self.statusbar = statusbar
        self.parent = parent
        self.items = Gio.ListStore.new(PathItem)
        self.selection = Gtk.MultiSelection.new(self.items)
        view.set_model(self.selection)
        columns = (
            (_('Access'), self._setupAccess, self._bindAccess, False),
            (_('Path'), self._setupPath, self._bindPath, True),
        )
        for title, setup, bind, expand in columns:
            factory = Gtk.SignalListItemFactory()
            factory.connect('setup', setup)
            factory.connect('bind', bind)
            column = Gtk.ColumnViewColumn.new(title, factory)
            column.set_resizable(True)
            column.set_expand(expand)
            view.append_column(column)

    @staticmethod
    def _setupAccess(factory, cell):
        cell.set_child(Gtk.Image())

    @staticmethod
    def _bindAccess(factory, cell):
        image = cell.get_child()
        access = cell.get_item().access
        image.set_from_icon_name(_access_icon(access))
        label = _('Read and write access') if access else _('Path missing or lacking read or write access')
        image.update_property([Gtk.AccessibleProperty.LABEL], [label])
        image.set_tooltip_text(label)

    @staticmethod
    def _setupPath(factory, cell):
        cell.set_child(Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END))

    @staticmethod
    def _bindPath(factory, cell):
        path = cell.get_item().path
        cell.get_child().set_text(path)
        cell.get_child().set_tooltip_text(path)

    def getPaths(self):
        """Return a snapshot in display order."""
        return [item.path for item in self.items]

    def addFile(self):
        """Add a file to the pathview"""
        choosePaths(self.parent, _('Choose file(s)'), Gtk.FileChooserAction.OPEN, self._addNew, multiple=True)

    def addFolder(self):
        """Add a folder to the pathview"""
        choosePaths(self.parent, _('Choose folder(s)'), Gtk.FileChooserAction.SELECT_FOLDER, self._addNew, multiple=True)

    def _addNew(self, paths):
        seen = set(self.getPaths())
        for path in paths:
            if path not in seen:
                self.items.append(PathItem(path))
                seen.add(path)

    def removePath(self):
        selected = self.selection.get_selection()
        if selected.is_empty():
            self.statusbar.newmessage(_('Please select a path before choosing an action.'), 3)
            return
        for index in reversed(range(selected.get_size())):
            self.items.remove(selected.get_nth(index))

    def refresh(self, paths):
        self.items.splice(0, self.items.get_n_items(), [PathItem(path) for path in paths])


class ExportItem(GObject.Object):
    checked = GObject.Property(type=bool, default=True)

    def __init__(self, name):
        super().__init__()
        self.name = name


class ExportView:
    """Export choices belong to the sets, independent of focus or scrolling."""

    def __init__(self, view):
        self.items = Gio.ListStore.new(ExportItem)
        view.set_model(Gtk.NoSelection.new(self.items))
        checks = Gtk.SignalListItemFactory()
        checks.connect('setup', self._setupCheck)
        checks.connect('bind', self._bindCheck)
        checks.connect('unbind', self._unbindCheck)
        names = Gtk.SignalListItemFactory()
        names.connect('setup', self._setupName)
        names.connect('bind', self._bindName)
        for title, factory in ((_('Export'), checks), (_('Set'), names)):
            column = Gtk.ColumnViewColumn.new(title, factory)
            column.set_resizable(True)
            column.set_expand(factory is names)
            view.append_column(column)

    @staticmethod
    def _setupCheck(factory, cell):
        cell.set_child(Gtk.CheckButton(halign=Gtk.Align.CENTER))

    @staticmethod
    def _bindCheck(factory, cell):
        check = cell.get_child()
        item = cell.get_item()
        check.set_tooltip_text(item.name)
        check.update_property([Gtk.AccessibleProperty.LABEL], [item.name])
        check.binding = item.bind_property('checked', check, 'active',
                                           GObject.BindingFlags.BIDIRECTIONAL | GObject.BindingFlags.SYNC_CREATE)

    @staticmethod
    def _unbindCheck(factory, cell):
        cell.get_child().binding.unbind()

    @staticmethod
    def _setupName(factory, cell):
        cell.set_child(Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END))

    @staticmethod
    def _bindName(factory, cell):
        cell.get_child().set_text(cell.get_item().name)

    def refresh(self, names):
        self.items.splice(0, self.items.get_n_items(), [ExportItem(name) for name in names])

    def selected_names(self):
        return [item.name for item in self.items if item.checked]


class PortSpin:
    """Makes a Gtk.SpinButton for port numbers optional. A spin button always
    has a value, so 0 stands for no port and is shown as an empty field."""

    FIRST_PORT = 22  # stepping up from an empty field goes here, not to 1

    def __init__(self, spin):
        self.spin = spin
        spin.connect('output', self._output)
        spin.update()  # show the first value that way too
        # A spin button has no placeholder of its own, only the text field in it
        spin.get_delegate().set_placeholder_text(_('Auto'))
        spin.set_tooltip_text(_('Leave empty to use the port for this host from ~/.ssh/config, or 22 if there is none'))

    def _output(self, spin):
        """Returns True if the text was set, else GTK shows the value"""
        if not spin.get_value_as_int():
            spin.set_text('')
            return True
        if not spin.get_text():
            # A typed port is still in the field here, so this one was reached
            # with +, an arrow key or the scroll wheel: start at the SSH port
            spin.set_text(str(self.FIRST_PORT))
            spin.set_value(self.FIRST_PORT)
            return True
        return False

    def get(self):
        """Returns the port as an integer, or None if there is none"""
        self.spin.update()  # what was typed only becomes the value later
        return self.spin.get_value_as_int() or None

    def set(self, port):
        """Shows port, or an empty field if it is None"""
        self.spin.set_text(str(port or 0))
        self.spin.update()


def get_active_text(combobox):
    """
    Re-implememt the removed Gtk.Combobox.get_active_text()
    """
    if isinstance(combobox, Gtk.ComboBoxText):
        return combobox.get_active_text()
    else:
        model = combobox.get_model()
        active_iter = combobox.get_active_iter()
        return model.get_value(active_iter, 1)


def doGtkEvents():
    """Process gtk events"""
    context = GLib.MainContext.default()
    while GLib.MainContext.pending(context):
        GLib.MainContext.iteration(context)


def _access_icon(access):
    return 'object-select-symbolic' if access else 'action-unavailable-symbolic'


def get_access_icon_for_path(path):
    return _access_icon(fwbackups.CheckPerms(path, mustExist=True))
