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
When backup sets run.
"""

import re
from dataclasses import astuple, dataclass

from fwbackups.i18n import _

# The name and the lowest and highest value of each time field, in cron's order
FIELDS = (('minute', 0, 59), ('hour', 0, 23), ('day of month', 1, 31),
          ('month', 1, 12), ('day of week', 0, 7))


class ScheduleError(ValueError):
    """The schedule is not valid."""


def _parse_field(text, name, low, high):
    """Returns the values that a time field stands for, as a set"""
    # The names are not translated in the set window either
    error = ScheduleError(_("'{text}' is not a valid value for the {field} of the schedule").format(text=text, field=name))
    values = set()
    for part in text.split(','):
        match = re.fullmatch(r'(?:\*|([0-9]+)(?:-([0-9]+))?)(?:/([0-9]+))?', part)
        if match is None:
            raise error
        first, last, step = match.groups()
        # Implementations of cron disagree on a step after a single number
        if step is not None and (int(step) == 0 or (first is not None and last is None)):
            raise error
        start = low if first is None else int(first)
        end = high if first is None else int(last or first)
        if not low <= start <= end <= high:
            raise error
        values.update(range(start, end + 1, int(step or 1)))
    return values


def _write_simple(value, low, high):
    """Returns the text of a field for a choice in Schedule.simple()"""
    if value is None:
        return '*'
    if isinstance(value, int):
        return str(value)
    first, last = value
    if first > last:  # continues from the start, such as from November to February
        return f'{low}-{last},{first}-{high}'
    return f'{first}-{last}'


def _read_simple(text, low, high):
    """Returns the choice that _write_simple() was given, or raises ScheduleError"""
    if text == '*':
        return None
    if re.fullmatch('[0-9]+', text):
        return int(text)
    match = re.fullmatch('([0-9]+)-([0-9]+)', text)
    if match is not None:
        return int(match[1]), int(match[2])
    match = re.fullmatch(f'{low}-([0-9]+),([0-9]+)-{high}', text)
    if match is not None:
        return int(match[2]), int(match[1])
    raise ScheduleError(_("'{entry}' is not a valid schedule").format(entry=text))


@dataclass(frozen=True)
class Schedule:
    """The time fields of a cron entry. Raises ScheduleError if one is not valid."""
    minute: str
    hour: str
    dayOfMonth: str
    month: str
    dayOfWeek: str

    def __post_init__(self):
        self._values()

    @classmethod
    def parse(cls, entry):
        """Reads the schedule from the text of a cron entry. Anything after the time
        fields is ignored, as sets from before 1.43.1 have the command there."""
        fields = entry.split()[:len(FIELDS)]
        if len(fields) != len(FIELDS):
            raise ScheduleError(_("'{entry}' is not a valid schedule").format(entry=entry))
        return cls(*fields)

    @classmethod
    def simple(cls, minute, hour, month, dayOfWeek):
        """Makes a schedule from the choices of the easy configuration: None for every
        value, or a number. A month or day of the week can also be the first and last
        of a range, as a tuple. Sunday is 0."""
        return cls(_write_simple(minute, 0, 59), _write_simple(hour, 0, 23), '*',
                   _write_simple(month, 1, 12), _write_simple(dayOfWeek, 0, 7))

    def simple_choices(self):
        """Returns the choices that simple() was given. Raises ScheduleError if the easy
        configuration cannot show this schedule."""
        minute, hour = _read_simple(self.minute, 0, 59), _read_simple(self.hour, 0, 23)
        if self.dayOfMonth != '*' or isinstance(minute, tuple) or isinstance(hour, tuple):
            raise ScheduleError(_("'{entry}' is not a valid schedule").format(entry=self))
        return minute, hour, _read_simple(self.month, 1, 12), _read_simple(self.dayOfWeek, 0, 7)

    def __str__(self):
        return ' '.join(astuple(self))

    def _values(self):
        """Returns the values that each field stands for, as sets"""
        return [_parse_field(text, *field) for text, field in zip(astuple(self), FIELDS)]
