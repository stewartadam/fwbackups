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
Shows messages and questions
"""
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from xml.sax.saxutils import escape

from gi.repository import Gtk


class MessageKind(StrEnum):
    """Which dialog shows a message. The values start the names of its widgets."""
    INFO = 'info'
    WARNING = 'warning'
    ERROR = 'error'
    CONFIRM = 'confirm'


@dataclass
class Message:
    """What to show in one of the dialogs, and what to do when it has been answered"""
    kind: MessageKind
    parent: Gtk.Window | None
    primaryText: str
    secondaryText: str
    onAnswer: Callable  # called with the response, and whether "Don't show me this message again" was chosen
    dontShowMe: bool = False  # whether to offer that choice
    details: str | None = None  # shown in a collapsed expander, for errors


class Messages:
    """
    Shows messages one after another: there is only one dialog of each kind, so a new
    message waits until the user has answered the one before.
    """

    def __init__(self, ui):
        self.ui = ui
        self.current = None
        self.waiting = deque()
        self.onClosed = None  # called once no message is left
        for dialog in (ui.info_dia, ui.warning_dia, ui.error_dia, ui.confirm_dia):
            dialog.connect('response', self._onResponse)
            dialog.connect('close-request', self._onCloseRequest)

    def show(self, message):
        """Shows the message, now or after the others. Returns without waiting for the answer."""
        self.waiting.append(message)
        self._showNext()

    def closeAll(self):
        """Drops all messages, without an answer"""
        self.waiting.clear()
        if self.current:
            self._widget('_dia').hide()
            self.current = None

    def whenClosed(self, function):
        """Calls the function once the user has answered all messages"""
        self.onClosed = function
        self._showNext()

    def _widget(self, name):
        return getattr(self.ui, self.current.kind + name)

    def _showNext(self):
        if self.current:
            return
        if not self.waiting:
            onClosed, self.onClosed = self.onClosed, None
            if onClosed is not None:
                onClosed()
            return
        message = self.current = self.waiting.popleft()
        self._widget('DiaLabel').set_markup('<span size="larger" weight="bold">%s</span>\n\n%s' % (
            escape(message.primaryText), escape(message.secondaryText)))
        if message.kind == MessageKind.ERROR:
            self.ui.errorDiaDetailsExpander.set_expanded(False)
            self.ui.errorDiaDetailsExpander.set_visible(bool(message.details))
            self.ui.errorDiaDetailsTextView.get_buffer().set_text(message.details or '')
        else:
            self._widget('DiaDontShowMeCheck').set_active(False)
            self._widget('DiaDontShowMeCheck').set_visible(message.dontShowMe)
        dialog = self._widget('_dia')
        dialog.set_transient_for(message.parent)
        dialog.show()

    def _onCloseRequest(self, dialog):
        """The dialog was closed without choosing a button"""
        self._onResponse(dialog, Gtk.ResponseType.DELETE_EVENT)
        return True  # or the dialog would be destroyed

    def _onResponse(self, dialog, response):
        message = self.current
        if message is None or dialog is not self._widget('_dia'):
            return
        dontShowMe = message.dontShowMe and self._widget('DiaDontShowMeCheck').get_active()
        dialog.hide()
        self.current = None
        try:
            message.onAnswer(response, dontShowMe)
        finally:
            self._showNext()
