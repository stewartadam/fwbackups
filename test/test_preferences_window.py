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
Tests the setting to run backups while logged out in the preferences window.

Uses stand-ins for the widgets and for systemd.
"""
import unittest
from unittest import mock

from fwbackups import config, systemd
from fwbackups.ui.preferences import PreferencesWindow


class LingerTests(unittest.TestCase):
    def setUp(self):
        config.PrefsConf(create=True)
        self.app = mock.MagicMock()
        self.window = PreferencesWindow(self.app)
        self.check = self.app.ui.preferencesLingerCheck
        self.patch('is_available', return_value=True)
        self.isLingering = self.patch('is_lingering', return_value=False)
        self.setLingering = self.patch('set_lingering')

    def patch(self, name, **options):
        patcher = mock.patch.object(systemd, name, **options)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def open(self):
        self.window.show()

    def toggle(self, active):
        self.check.get_active.return_value = active
        self.window.on_preferencesLingerCheck_toggled(None)

    def test_shows_the_state_of_the_system(self):
        for lingering in (True, False):
            self.isLingering.return_value = lingering
            self.open()
            self.check.set_active.assert_called_with(lingering)
            self.check.set_visible.assert_called_with(True)
            # GTK calls the handler when the state is set
            self.toggle(lingering)
        self.setLingering.assert_not_called()

    def test_hidden_if_it_cannot_be_changed(self):
        self.isLingering.side_effect = systemd.SystemdError('no logind')
        self.open()
        self.check.set_visible.assert_called_with(False)

    def test_change(self):
        self.open()
        self.toggle(True)
        self.toggle(False)
        self.assertEqual(self.setLingering.mock_calls, [mock.call(True), mock.call(False)])

    def test_failure_puts_the_check_back(self):
        self.open()
        self.setLingering.side_effect = systemd.SystemdError('denied')
        self.toggle(True)
        self.app.displayError.assert_called_once()
        self.check.set_active.assert_called_with(False)


if __name__ == "__main__":
    unittest.main()
