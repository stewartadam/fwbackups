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
Copies settings to and from widgets. A form has a dictionary of the widget for each
option, by the option's name in the dataclasses of config.py.
"""
import os

from gi.repository import Gtk

from fwbackups import const as constants
from fwbackups import widgets


def template(fileName):
    """Returns the decorator for a class whose widgets are in this .ui file"""
    return Gtk.Template(filename=os.path.join(constants.INSTALL_DIR, 'ui/gtk', fileName))


def _getValue(widget):
    match widget:
        case Gtk.CheckButton():
            return widget.get_active()
        case Gtk.Entry():
            return widget.get_text()
        case Gtk.SpinButton() | Gtk.Scale():
            return int(widget.get_value())
        case Gtk.TextView():
            return widget.get_buffer().get_property('text').split('\n')
        case widgets.PortSpin():
            return widget.get()
    raise TypeError(widget)


def _setValue(widget, value):
    match widget:
        case Gtk.CheckButton():
            widget.set_active(value)
        case Gtk.Entry():
            widget.set_text(value)
        case Gtk.SpinButton() | Gtk.Scale():
            widget.set_value(value)
        case Gtk.TextView():
            widget.get_buffer().set_text('\n'.join(value))
        case widgets.PortSpin():
            widget.set(value)
        case _:
            raise TypeError(widget)


def getOptions(optionWidgets):
    """Returns the values that are filled in, by the name of the option"""
    return {name: _getValue(widget) for name, widget in optionWidgets.items()}


def showOptions(optionWidgets, options):
    """Shows the values in options, such as a config.SetOptions"""
    for name, widget in optionWidgets.items():
        _setValue(widget, getattr(options, name))
