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
Runs GTK's main loop in tests, for code that gets its results from there
"""
from gi.repository import GLib


def runUntil(condition, timeout=30):
    """Handles events until condition() is true. Returns how often it was checked."""
    timedOut = []

    def onTimeout():
        timedOut.append(True)
        return GLib.SOURCE_REMOVE

    timer = GLib.timeout_add_seconds(timeout, onTimeout)
    checks = 1
    while not condition():
        if timedOut:
            raise AssertionError('timed out')
        GLib.MainContext.default().iteration(True)
        checks += 1
    if not timedOut:
        GLib.source_remove(timer)
    return checks
