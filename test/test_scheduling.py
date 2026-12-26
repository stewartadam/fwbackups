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
Tests reading and writing schedules, and converting them for systemd.
"""
import unittest

from fwbackups.scheduling import Schedule, ScheduleError


class ScheduleTests(unittest.TestCase):
    def test_text(self):
        self.assertEqual(str(Schedule.parse('*/5 0-6/2 1,15 * 1-5')), '*/5 0-6/2 1,15 * 1-5')

    def test_ignores_the_command_of_old_sets(self):
        self.assertEqual(str(Schedule.parse('0 0 * * * fwbackups-run')), '0 0 * * *')

    def test_rejects_invalid_schedules(self):
        for entry in ('60 0 * * *', '0 24 * * *', '0 0 0 * *', '0 0 * 13 *', '0 0 * * 8', '5-1 0 * * *',
                      '*/0 0 * * *', '5/10 0 * * *', '1, 0 * * *', '-1 0 * * *', '0 0 * *', 'daily', '',
                      'x 0 * * *', '\u0661 0 * * *'):
            with self.subTest(entry=entry), self.assertRaises(ScheduleError):
                Schedule.parse(entry)

    def test_rejects_fields_with_spaces(self):
        for hour in (' 1', '1 2', '1\n', ''):
            with self.subTest(hour=hour), self.assertRaises(ScheduleError):
                Schedule('0', hour, '*', '*', '*')


class CalendarTests(unittest.TestCase):
    def check(self, entry, *events):
        with self.subTest(entry=entry):
            self.assertEqual(Schedule.parse(entry).calendar_events(), list(events))

    def test_times(self):
        self.check('* * * * *', '*-*-* *:*:00')
        self.check('0 0 * * *', '*-*-* 00:00:00')
        self.check('*/20 8-10 * * *', '*-*-* 08,09,10:00,20,40:00')
        self.check('5,1-9/4 0 * * *', '*-*-* 00:01,05,09:00')

    def test_dates(self):
        self.check('0 0 1 */6 *', '*-01,07-01 00:00:00')
        self.check('0 0 31 * *', '*-*-31 00:00:00')

    def test_days_of_the_week(self):
        self.check('0 0 * * 1-5', 'Mon,Tue,Wed,Thu,Fri *-*-* 00:00:00')
        self.check('0 0 * * 0', 'Sun *-*-* 00:00:00')
        self.check('0 0 * * 7', 'Sun *-*-* 00:00:00')
        self.check('0 0 * * 0-7', '*-*-* 00:00:00')

    def test_either_day_matches_when_both_are_limited(self):
        self.check('0 0 13 * 5', '*-*-13 00:00:00', 'Fri *-*-* 00:00:00')

    def test_both_days_must_match_when_one_starts_with_a_star(self):
        self.check('0 0 */15 * 1', 'Mon *-*-01,16,31 00:00:00')

    def test_ranges_run_into_the_next_week(self):
        self.assertEqual(Schedule.simple(0, 0, None, (5, 1)).calendar_events(), ['Sun,Mon,Fri,Sat *-*-* 00:00:00'])


class SimpleTests(unittest.TestCase):
    def test_simple_choices(self):
        for choices, entry in (
                ((0, 0, None, None), '0 0 * * *'),
                ((None, None, None, None), '* * * * *'),
                ((59, 23, 12, 6), '59 23 * 12 6'),
                ((30, None, 1, 0), '30 * * 1 0'),
                ((0, 0, (3, 6), (1, 5)), '0 0 * 3-6 1-5'),
                ((0, 0, (5, 5), (2, 2)), '0 0 * 5-5 2-2'),
                # Ranges that continue into the next year or week
                ((0, 0, (11, 2), (5, 1)), '0 0 * 1-2,11-12 0-1,5-7'),
                ((0, 0, (12, 1), (6, 0)), '0 0 * 1-1,12-12 0-0,6-7')):
            with self.subTest(entry=entry):
                self.assertEqual(str(Schedule.simple(*choices)), entry)
                self.assertEqual(Schedule.parse(entry).simple_choices(), choices)

    def test_not_a_simple_choice(self):
        for entry in ('*/5 0 * * *', '0 0-5 * * *', '0-9 0 * * *', '0 0 1 * *', '0 0 * 1,5 *', '0 0 * * 1,3'):
            with self.subTest(entry=entry), self.assertRaises(ScheduleError):
                Schedule.parse(entry).simple_choices()


if __name__ == "__main__":
    unittest.main()
