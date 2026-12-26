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
What the pages of the main window and the other windows have in common
"""

from enum import IntEnum


class MainPage(IntEnum):
    """The pages of the main window, in the order of its notebook"""
    OVERVIEW = 0
    SETS = 1
    ONE_TIME = 2
    LOG = 3


class Page:
    """
    A page of the main window, or another window. The methods named in the .ui files as
    signal handlers are connected to it if it is passed to the UILoader.
    """

    def __init__(self, app):
        """app: The fwbackupsApp, for what the pages share"""
        self.app = app

    @property
    def ui(self):
        """The widgets, by name. Not there yet when the page is created: the UILoader
        needs the pages first."""
        return self.app.ui
