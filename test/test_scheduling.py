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
Tests reading and writing schedules.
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


if __name__ == "__main__":
    unittest.main()
