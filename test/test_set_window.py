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
Tests the schedule in the set window.

Uses stand-ins for the widgets, so no display is needed.
"""
import collections
import unittest
from unittest import mock

from fwbackups.scheduling import ScheduleError
from fwbackups.ui.set_configuration import SetConfigurationWindow

RADIOS = (('MinutesAll', 'MinutesAt'), ('HoursAll', 'HoursAt'), ('MonthAll', 'MonthOnly', 'MonthFrom'),
          ('DaysWeekAll', 'DaysWeekOnly', 'DaysWeekFrom'))


class Widget:
    """Stands in for any widget: remembers what was set"""

    def __init__(self):
        self.value = None
        self.group = []

    def set(self, value):
        self.value = value

    def set_active(self, value):
        for other in self.group:
            other.value = False
        self.value = value

    def get(self):
        return self.value

    set_text = set_value = set_expanded = set_sensitive = set
    get_text = get_value = get_expanded = get_active = get


class Widgets(collections.defaultdict):
    def __init__(self):
        super().__init__(Widget)
        for names in RADIOS:
            for name in names:
                self[name].group = [self[other] for other in names]

    __getattr__ = collections.defaultdict.__getitem__


class ScheduleTests(unittest.TestCase):
    def setUp(self):
        self.ui = Widgets()
        self.app = mock.Mock(ui=self.ui)
        self.window = SetConfigurationWindow(self.app)
        self.window.pathView = mock.Mock()
        self.window.port = mock.Mock()
        self.window._setDefaultTimes()

    def show(self, entry, custom=False):
        self.window._showSchedule(entry, custom)

    def entered(self):
        return str(self.window._enteredSchedule())

    def test_default(self):
        self.assertEqual(self.entered(), '0 0 * * *')

    def test_easy_schedule_is_kept(self):
        for entry in ('0 0 * * *', '* * * * *', '59 23 * 12 6', '30 * * 1 0', '0 12 * 3-6 1-5',
                      '0 0 * 1-2,11-12 0-1,5-7'):
            with self.subTest(entry=entry):
                self.show(entry)
                self.assertEqual(self.entered(), entry)

    def test_easy_choices(self):
        self.show('15 6 * 1-2,11-12 3')
        self.assertEqual(self.ui.MinutesAtScale.value, 15)
        self.assertEqual(self.ui.HoursAtBox.value, 6)
        # The first item of the month boxes is January, that of the days is Sunday
        self.assertEqual((self.ui.MonthFromBox1.value, self.ui.MonthFromBox2.value), (10, 1))
        self.assertTrue(self.ui.DaysWeekOnly.value)
        self.assertEqual(self.ui.DaysWeekOnlyBox.value, 3)

    def test_manual_schedule_is_kept(self):
        self.show('*/5 0-6/2 1,15 * 1-5', custom=True)
        self.assertEqual(self.entered(), '*/5 0-6/2 1,15 * 1-5')

    def test_spaces_around_manual_fields_are_ignored(self):
        self.show('0 0 * * *', custom=True)
        self.ui.ManualHourEntry.set_text(' 5 ')
        self.assertEqual(self.entered(), '0 5 * * *')

    def test_invalid_manual_schedule_can_be_corrected(self):
        self.show('0 25 * * *', custom=True)
        self.assertEqual(self.ui.ManualHourEntry.value, '25')
        with self.assertRaisesRegex(ScheduleError, "'25' .* hour"):
            self.entered()
        self.ui.ManualHourEntry.set_text('5')
        self.assertEqual(self.entered(), '0 5 * * *')

    def test_damaged_schedule_shows_the_default(self):
        for entry, custom in (('daily', 'False'), ('daily', 'True'), ('0 0 1,5 * *', 'False')):
            with self.subTest(entry=entry, custom=custom):
                settings = {'Entry': entry, 'Custom': custom, 'DestinationType': 'local', 'Engine': 'tar',
                            'OldToKeep': '1', 'Nice': '0'}
                conf = mock.Mock(**{'get.side_effect': lambda section, option, settings=settings: settings.get(option, '')})
                for name in ('backupset4CompressCheck', 'backupset4EngineRadio2', 'backupset4OldToKeepSpin',
                             'backupset5ExcludesTextview'):
                    self.ui[name] = mock.Mock()
                self.app.displayInfo.reset_mock()
                with mock.patch.object(self.window, '_setDefaults'):
                    self.window.showConfiguration(conf)
                self.app.displayInfo.assert_called_once()
                self.assertEqual(self.entered(), '0 0 * * *')


if __name__ == "__main__":
    unittest.main()
