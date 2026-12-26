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
When backup sets run, and what starts them.
"""

import os
import re
from dataclasses import astuple, dataclass

import fwbackups
from fwbackups import cron, fwlogger, systemd
from fwbackups.i18n import _

from . import const as constants

DAYS_OF_WEEK = ('Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat')
# The name and the lowest and highest value of each time field, in cron's order
FIELDS = (('minute', 0, 59), ('hour', 0, 23), ('day of month', 1, 31),
          ('month', 1, 12), ('day of week', 0, 7))


class ScheduleError(ValueError):
    """The schedule is not valid."""


class SchedulingError(Exception):
    """The schedule of the sets could not be saved. `details` holds the text that was
    rejected, if any."""

    def __init__(self, message, details=None):
        Exception.__init__(self, message)
        self.details = details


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

    def calendar_events(self):
        """Returns the schedule as a list of systemd calendar events. systemd runs once
        when several of them fall on the same time."""
        minutes, hours, days, months, weekdays = self._values()
        weekdays = {day % 7 for day in weekdays}  # both 0 and 7 are Sunday

        def join(values, count):
            return '*' if len(values) == count else ','.join('%02d' % value for value in sorted(values))

        def event(days, weekdays):
            prefix = '' if len(weekdays) == 7 else ','.join(DAYS_OF_WEEK[day] for day in sorted(weekdays)) + ' '
            return f'{prefix}*-{join(months, 12)}-{join(days, 31)} {join(hours, 24)}:{join(minutes, 60)}:00'

        if self.dayOfMonth.startswith('*') or self.dayOfWeek.startswith('*'):
            return [event(days, weekdays)]
        # With both days limited, cron runs when either of them matches
        return [event(days, range(7)), event(range(1, 32), weekdays)]


def load_sets():
    """Reads the configuration of every set. Returns a dictionary of the set names and
    their configuration, and one of the errors for sets that cannot be read."""
    from fwbackups import config  # uses this module too
    sets = {}
    errors = {}
    for file in sorted(os.listdir(constants.SETLOC)):
        if file.endswith('.conf') and file != 'temporary_config.conf':
            try:
                setConf = config.BackupSetConf(os.path.join(constants.SETLOC, file))
                sets[setConf.getSetName()] = setConf
            except Exception as error:  # whatever is wrong with it, still schedule the others
                errors[os.path.splitext(file)[0]] = error
    return sets, errors


def _cron_line(setName, entry):
    """Returns the crontab line that runs a set. Raises ScheduleError if it could make
    cron reject the crontab."""
    command = "fwbackups-run -l '%s'" % fwbackups.escapeQuotes(setName, 1)
    if constants.IS_FLATPAK:
        command = 'dbus-run-session -- flatpak run --command=/bin/env com.diffingo.fwbackups -- ' + command
    # Not a Schedule: some versions of cron accept more than it does
    line = None
    fields = entry.split(' ')[:len(FIELDS)]
    if len(fields) == len(FIELDS):
        line = cron.crontabLine(*fields, command, constants.CRON_SIGNATURE)
    if line is None or not line.is_parsable():
        raise ScheduleError(_("'{entry}' is not a valid schedule").format(entry=entry))
    return line


def _apply_cron(sets, isOurs):
    """Replaces the entries in the crontab. Returns and raises the same as apply()."""
    try:
        original = cron.read()
    except FileNotFoundError as error:
        raise SchedulingError(_("Neither systemd nor a cron service was found on your system, so scheduled backups will not run.\nPlease install a cron service from your package manager and try again.")) from error
    except cron.CronError as error:
        # Writing without knowing the current entries would discard them
        raise SchedulingError(_("The current crontab could not be read, and was not changed:\n{error}").format(error=error.value)) from error
    lines = [line for line in original if not isOurs(line)]
    errors = {}
    for setName, setConf in sets.items():
        try:
            lines.append(_cron_line(setName, setConf.get('Times', 'Entry')))
        except ScheduleError as error:
            errors[setName] = error
    try:
        if not cron.write(lines):
            raise SchedulingError(_("The temporary crontab file could not be written."))
    except cron.CronError as error:
        # cron keeps the old crontab when it rejects a new one
        raise SchedulingError(_("The previous backup schedule was kept:\n{error}").format(error=error.value), error.crontab) from error
    return errors


def _leave_cron(isOurs):
    """Removes the entries from the crontab, now that the sets have timers"""
    logger = fwlogger.getLogger()
    if not cron.is_available():
        return
    try:
        original = cron.read()
    except (cron.CronError, FileNotFoundError) as error:
        # Such as for users who are not allowed to use cron
        logger.logmsg('WARNING', _("Could not check the crontab for old backup schedules: {error}").format(error=error))
        return
    lines = [line for line in original if not isOurs(line)]
    if len(lines) == len(original):
        return
    # cron also runs backups while the user is logged out
    try:
        systemd.set_lingering(True)
    except systemd.SystemdError as error:
        logger.logmsg('WARNING', _("Scheduled backups will not run while you are logged out: {error}").format(error=error))
    error = None
    try:
        written = cron.write(lines)
    except cron.CronError as cronError:
        written, error = False, cronError
    if not written:
        raise SchedulingError(_("The new backup schedule was saved, but the old one could not be removed from the crontab. Backups may run twice until you remove the lines that end with '{signature}'.").format(signature=constants.CRON_SIGNATURE)) from error
    logger.logmsg('INFO', _("Moved the backup schedule from cron to systemd"))


def _apply_systemd(sets, isOurs):
    """Updates the timers. Returns and raises the same as apply()."""
    schedules = {}
    errors = {}
    for setName, setConf in sets.items():
        if setConf.get('Options', 'Enabled') not in ('1', 'True'):
            continue
        try:
            schedules[setName] = Schedule.parse(setConf.get('Times', 'Entry'))
        except ScheduleError as error:
            errors[setName] = error
    try:
        systemd.schedule(schedules)
    except systemd.SystemdError as error:
        raise SchedulingError(str(error)) from error
    _leave_cron(isOurs)
    return errors


def apply(sets, isOurs=cron.is_fwbackups_entry):
    """Schedules the sets, a dictionary of set names and their configuration, in place of
    the ones that are scheduled now. This uses systemd, or cron on systems without it.
    isOurs tells which crontab lines are from fwbackups.

    Returns a dictionary of the errors for sets that cannot be scheduled; the others are
    still scheduled. Raises SchedulingError if the schedule could not be saved."""
    if systemd.is_available():
        return _apply_systemd(sets, isOurs)
    errors = _apply_cron(sets, isOurs)
    try:
        systemd.remove_units()
    except systemd.SystemdError as error:
        fwlogger.getLogger().logmsg('WARNING', str(error))
    return errors


def is_available():
    """Returns False if there is nothing that can start scheduled backups"""
    return systemd.is_available() or cron.is_available()
