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

import os
import re
from dataclasses import astuple, dataclass

from fwbackups import config, cron, fwlogger
from fwbackups.i18n import _

from . import const as constants

# The name and the lowest and highest value of each time field, in cron's order
FIELDS = (('minute', 0, 59), ('hour', 0, 23), ('day of month', 1, 31),
          ('month', 1, 12), ('day of week', 0, 7))


def time_fields(entry):
    """Read the five cron fields, ignoring the command in older sets."""
    return entry.split()[:len(FIELDS)]


class ScheduleError(ValueError):
    """The schedule is not valid."""


class SchedulingError(Exception):
    """The schedule of the sets could not be saved, and was left as it was. `details` holds
    the text that was rejected, if any."""

    def __init__(self, message, details=None):
        Exception.__init__(self, message)
        self.details = details


def _parse_field(text, name, low, high, *, custom=False):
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
        if not custom and step is not None and first is not None and last is None:
            raise error
        try:
            start = low if first is None else int(first)
            end = high if first is None else int(last or first)
            stride = int(step or 1)
        except ValueError as reason:  # too many digits
            raise error from reason
        if not low <= start <= end <= high or stride == 0:
            raise error
        values.update(range(start, end + 1, stride))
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
        fields = time_fields(entry)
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


def load_sets():
    """Reads the configuration of every set. Returns a dictionary of the set names and
    their configuration, and one of the errors for sets that cannot be read."""
    sets = {}
    errors = {}
    for file in sorted(os.listdir(constants.SETLOC)):
        if file.endswith('.conf'):
            try:
                setConf = config.BackupSetConf(os.path.join(constants.SETLOC, file))
                sets[setConf.getSetName()] = setConf
            except Exception as error:  # noqa: BLE001 - still schedule the other sets
                errors[os.path.splitext(file)[0]] = error
    return sets, errors


def _cron_line(setName, entry):
    """Returns the crontab line that runs a set. Raises ScheduleError if it could make
    cron reject the crontab."""
    # A single quote in the name ends the quoted text, so it is escaped outside of it
    command = "fwbackups-run -l '%s'" % setName.replace("'", "'\\''")
    if constants.IS_FLATPAK:
        command = 'dbus-run-session -- flatpak run --command=/bin/env com.diffingo.fwbackups -- ' + command
    # Not a Schedule: some versions of cron accept more than it does
    line = None
    fields = time_fields(entry)
    if len(fields) == len(FIELDS):
        line = cron.crontabLine(*fields, command, constants.CRON_SIGNATURE)
    if line is None or not line.is_parsable():
        raise ScheduleError(_("'{entry}' is not a valid schedule").format(entry=entry))
    # Preserve custom steps such as 5/10 on hosts that accept them.
    for text, field in zip(fields, FIELDS):
        _parse_field(text, *field, custom=True)
    return line


def apply(sets, isOurs=cron.is_fwbackups_entry):
    """Schedules the sets, a dictionary of set names and their configuration, in place of
    the ones that are scheduled now. isOurs tells which crontab lines to replace.

    Returns a dictionary of the errors for sets that cannot be scheduled; the others are
    still scheduled. Raises SchedulingError if nothing could be changed."""
    try:
        original = cron.read()
    except FileNotFoundError as error:
        raise SchedulingError(_("A cron service was not found on your system, and fwbackups will be unable to schedule backups as a result.\nPlease install a cron service from your package manager and try again.")) from error
    except cron.CronError as error:
        # Writing without knowing the current entries would discard them
        raise SchedulingError(_("The current crontab could not be read:\n{error}").format(error=error.value)) from error
    lines = [line for line in original if not isOurs(line)]
    errors = {}
    for setName, setConf in sets.items():
        try:
            lines.append(_cron_line(setName, setConf.getTimes().entry))
        except ScheduleError as error:
            errors[setName] = error
    try:
        if not cron.write(lines):
            raise SchedulingError(_("The temporary crontab file could not be written."))
    except cron.CronError as error:
        # cron keeps the old crontab when it rejects a new one
        raise SchedulingError(error.value, error.crontab) from error
    return errors


def upgrade_crontab():
    """Marks the crontab entries of versions before 1.43.3rc5 as ours, by writing them
    again. Every start of the program calls this before it opens the preferences,
    because their version tells if it is needed, and opening them upgrades them.

    It replaces every entry with fwbackups-run. Later only marked ones are replaced, so
    that people can add their own."""
    version = config.preferencesVersion()
    if version is None or not re.fullmatch(r'1\.43\.[012].*|1\.43\.3rc[1-5]', version):
        return
    # Without cron there are no entries to replace, and none can be added
    if not cron.is_available():
        return
    sets, unreadable = load_sets()
    try:
        unscheduled = apply(sets, lambda line: not line.is_comment_or_whitespace()
                            and b'fwbackups-run' in line.get_raw_entry_text())
    except SchedulingError as error:
        # The old entries still run
        fwlogger.getLogger().warning(_("Could not update the backup schedule: {error}").format(error=error))
        return
    for setName in [*unreadable, *unscheduled]:
        fwlogger.getLogger().warning(_("Could not schedule automated backups for set '%s'") % setName)
