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
Tests that the status bar and progress bars stop each of their timers only once.

GLib prints a warning when a timer that is already gone is removed. Needs GTK 4,
but no display: the widgets are stand-ins, the timers are real.
"""
import time
import unittest
import warnings
from unittest import mock

from gi.repository import GLib, GObject

from fwbackups import widgets


class TimerTest(unittest.TestCase):

    def setUp(self):
        catcher = warnings.catch_warnings()
        catcher.__enter__()
        self.addCleanup(catcher.__exit__, None, None, None)
        warnings.simplefilter('error', GObject.Warning)  # GLib's warnings arrive as these

    def runUntil(self, condition):
        deadline = time.monotonic() + 10
        while not condition():
            self.assertLess(time.monotonic(), deadline, 'the timer did not run')
            GLib.MainContext.default().iteration(False)
            time.sleep(0.001)


class StatusBarTest(TimerTest):

    def setUp(self):
        super().setUp()
        self.shown = []
        widget = mock.Mock()
        widget.push.side_effect = lambda context, message: self.shown.append(message)
        widget.pop.side_effect = lambda context: self.shown and self.shown.pop()
        self.statusbar = widgets.StatusBar(widget)

    def test_message_after_an_expired_one(self):
        self.statusbar.newmessage('first', 0)
        self.runUntil(lambda: not self.shown)
        self.statusbar.newmessage('second', 0)
        self.assertEqual(self.shown, ['second'])
        self.runUntil(lambda: not self.shown)

    def test_message_replaces_the_current_one(self):
        self.statusbar.newmessage('first', 0)
        self.statusbar.newmessage('second', 60)
        GLib.MainContext.default().iteration(False)  # the first one's timer must not run
        self.assertEqual(self.shown, ['second'])
        self.statusbar.message_timeout()
        self.assertEqual(self.shown, [])


class ProgressBarTest(TimerTest):

    def test_stopped_twice(self):
        progress = widgets.ProgressBar(mock.Mock())
        progress.startPulse()
        progress.stopPulse()
        progress.stopPulse()
        self.assertFalse(progress.pulsing)


if __name__ == '__main__':
    unittest.main()
