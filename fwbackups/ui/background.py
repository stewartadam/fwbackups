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
Runs work in the background, so that the window keeps reacting meanwhile
"""
from gi.repository import GLib

import fwbackups


def runInBackground(function, *args, onEnd):
    """Runs function(*args) in a thread, and returns at once. When it has ended, onEnd is
    called by the main loop. Its argument is the thread, with the retval and exception."""

    def run():
        try:
            return function(*args)
        finally:
            GLib.idle_add(end)

    def end():
        thread.join()  # it may not have stored the retval yet
        onEnd(thread)
        return GLib.SOURCE_REMOVE

    thread = fwbackups.runFuncAsThread(run)
