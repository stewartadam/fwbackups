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
Tests the desktop notifications about backups and restores.

Needs GTK 4 and libadwaita, but no display: the application is a stand-in.
"""
import unittest
from unittest import mock

from fwbackups import config, ui
from fwbackups.const import EventType


def setUpModule():
    config.PrefsConf(create=True)


class NotificationTests(unittest.TestCase):
    def sentIDs(self, *events):
        """Returns the ID of the notification sent for each event"""
        app = mock.MagicMock()
        for event in events:
            ui.fwbackupsApp.sendNotification(app, event.name, 'Title', 'Body')
        return [call.args[0] for call in app.send_notification.call_args_list]

    def test_end_replaces_start(self):
        """GNOME may hold back a notification that doesn't replace the one on screen"""
        for start, end in ((EventType.BACKUP_STARTED, EventType.BACKUP_COMPLETE),
                           (EventType.BACKUP_STARTED, EventType.BACKUP_ERROR),
                           (EventType.RESTORE_STARTED, EventType.RESTORE_COMPLETE)):
            with self.subTest(end=end):
                started, ended = self.sentIDs(start, end)
                self.assertEqual(started, ended)

    def test_results_of_earlier_runs_stay(self):
        ids = self.sentIDs(EventType.BACKUP_STARTED, EventType.BACKUP_COMPLETE,
                           EventType.BACKUP_STARTED, EventType.BACKUP_COMPLETE)
        self.assertNotEqual(ids[1], ids[2])
        self.assertEqual(ids[2], ids[3])


if __name__ == '__main__':
    unittest.main()
