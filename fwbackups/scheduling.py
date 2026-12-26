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

# The name and the lowest and highest value of each time field, in cron's order
FIELDS = (('minute', 0, 59), ('hour', 0, 23), ('day of month', 1, 31),
          ('month', 1, 12), ('day of week', 0, 7))


class ScheduleError(ValueError):
    """The schedule is not valid."""


def _parse_field(text, name, low, high):
    """Returns the values that a time field stands for, as a set"""
    values = set()
    for part in text.split(','):
        match = re.fullmatch(r'(?:\*|([0-9]+)(?:-([0-9]+))?)(?:/([0-9]+))?', part)
        if match is None:
            raise ScheduleError(f"Invalid {name} in schedule: '{text}'")
        first, last, step = match.groups()
        # Implementations of cron disagree on a step after a single number
        if step is not None and (int(step) == 0 or (first is not None and last is None)):
            raise ScheduleError(f"Invalid {name} in schedule: '{text}'")
        start = low if first is None else int(first)
        end = high if first is None else int(last or first)
        if not low <= start <= end <= high:
            raise ScheduleError(f"Invalid {name} in schedule: '{text}'")
        values.update(range(start, end + 1, int(step or 1)))
    return values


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
            raise ScheduleError(f"Invalid schedule: '{entry}'")
        return cls(*fields)

    def __str__(self):
        return ' '.join(astuple(self))

    def _values(self):
        """Returns the values that each field stands for, as sets"""
        return [_parse_field(text, *field) for text, field in zip(astuple(self), FIELDS)]
