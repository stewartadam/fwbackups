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
Tests that opening fwbackups while it is running only brings its window forward.

Needs GTK 4 and libadwaita, but no display: the window is a stand-in.
"""
from unittest import mock

import pytest

from fwbackups import ui


@pytest.fixture
def app():
    app = mock.Mock(isSetUp=False)
    ui.fwbackupsApp.do_activate(app)
    app.runSetup.assert_called_once_with()
    return app


def test_window_is_set_up_once(app):
    ui.fwbackupsApp.do_activate(app)
    app.runSetup.assert_called_once_with()
    app.ui.main.present.assert_called_once_with()


def test_window_is_not_shown_before_it_is_ready(app):
    app.ui.main.get_visible.return_value = False
    ui.fwbackupsApp.do_activate(app)
    app.runSetup.assert_called_once_with()
    app.ui.main.present.assert_not_called()
