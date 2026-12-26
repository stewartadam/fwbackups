# Copyright (C) 2023 Stewart Adam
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
Python interface to 'crontab' binary
"""

import dataclasses
import re
import subprocess
import tempfile

from fwbackups import execute

from . import const as constants

# What 'crontab -l' prints for a user without a crontab: "no crontab for user"
# (cronie, Vixie cron), "can't open 'user': No such file or directory" (BusyBox)
NO_CRONTAB_MESSAGE = re.compile(r'\bno crontab\b|No such file or directory', re.IGNORECASE)


class CronError(Exception):
    """Cron interfacing error. If the error happened while installing a
    crontab, `crontab` holds the text that cron was given."""

    def __init__(self, value, crontab=None):
        Exception.__init__(self, value)
        self.value = value
        self.crontab = crontab

    def __str__(self):
        return repr(self.value)


class rawCrontabLine:
    """Represents a raw, unparsed line in the crontab"""
    __rawtext = b''

    def __init__(self, line):
        """Initialize the raw representation of the line"""
        if not isinstance(line, bytes):
            raise ValueError(f"raw crontab line expected byte input, got {type(line)} instead")
        self.__rawtext = line

    def is_comment_or_whitespace(self):
        """Returns True if the crontab entry is a comment"""
        entry_text = self.get_raw_entry_text()
        return not entry_text.strip() or entry_text.lstrip().startswith(b"#")

    def get_raw_entry_text(self):
        """Return the raw text for the entry"""
        return self.__rawtext


TIME_PART = re.compile(r"(?:\*|([0-9]+)(?:-([0-9]+))?)(?:/([0-9]+))?")
TIME_BOUNDS = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7))


def validField(text, low, high):
    """Check each item in a numeric cron field. Some hosts accept steps
    after a single value, so leave that decision to the installed cron."""
    for part in text.split(','):
        match = TIME_PART.fullmatch(part)
        if not match:
            return False
        first, last, step = match.groups()
        try:
            if first and not low <= int(first) <= int(last or first) <= high:
                return False
            if step and int(step) == 0:
                return False
        except ValueError:  # too many digits
            return False
    return True


@dataclasses.dataclass
class crontabLine(rawCrontabLine):
    """An entry that fwbackups writes to the crontab"""
    minute: str
    hour: str
    dayofmonth: str
    month: str
    dayofweek: str
    command: str
    end_comment: str = ''

    def is_parsable(self):
        """Returns True if all fields are present and the times are in range."""
        times = [self.minute, self.hour, self.dayofmonth, self.month, self.dayofweek]
        if None in times or not self.command:
            return False
        return all(validField(field, *bounds) for field, bounds in zip(times, TIME_BOUNDS))

    def generate_entry_text(self):
        """Return the generated text for the entry."""
        fields = [self.minute, self.hour, self.dayofmonth, self.month,
                  self.dayofweek, self.command, self.end_comment or '']
        return ' '.join(fields).rstrip() + '\n'

    def get_raw_entry_text(self):
        """Return the text for the entry, as bytes"""
        return self.generate_entry_text().encode('utf-8')


def is_available():
    """Returns False if the 'crontab' command is not installed, in which case
    backups cannot be scheduled. Under Flatpak, this checks the host system."""
    # Checking via a shell started by execute() looks in the same place as the
    # other functions here: on the host when running under Flatpak. The result is
    # printed because flatpak-spawn's own failures also exit with a non-zero
    # status, and those do not tell us whether cron is missing.
    try:
        _retval, stdout, _stderr = execute(['sh', '-c', 'command -v crontab >/dev/null || echo missing'], stdoutfd=subprocess.PIPE)
    except OSError:
        return True
    return stdout.read().strip() != 'missing'


def read():
    """Read in crontab entires from a crontab-formatted file. Returns a list of
    rawCrontabLine objects, one for each line. Raises CronError if the crontab
    could not be read; it must not be mistaken for an empty one, or the next
    write() would discard the user's own entries."""
    # Read from the user's crontab
    retval, stdout, stderr = execute(['crontab', '-l'], stdoutfd=subprocess.PIPE, text=False)
    if retval != constants.EXIT_STATUS_OK:
        errors = stderr.read().decode('utf-8', errors='replace').strip()
        # Having no crontab yet is also reported as a failure, with the same exit
        # status as real ones, so only the message can tell them apart
        if NO_CRONTAB_MESSAGE.search(errors) is None:
            raise CronError(f"Failure to read crontab: program exited with status {retval}. {errors}".strip())
        return []
    fh = stdout
    # Parse the lines
    lines = [rawCrontabLine(line) for line in fh.readlines()]
    return lines


def write(crontabEntries=()):
    """Write a crontab-formatted file from the list of crontab lines. Returns
    True on success and False if the temporary crontab file could not be
    written. Raises CronError if cron rejects the crontab; its `crontab`
    attribute holds the text that was rejected."""
    content = b''
    for crontabEntry in crontabEntries:
        if isinstance(crontabEntry, crontabLine):  # generate the entry text
            content += crontabEntry.generate_entry_text().encode("utf-8")
        else:
            content += crontabEntry.get_raw_entry_text()
    # crontab replaces the old entries only once it has accepted the new ones, so
    # do not remove them first: a failure would leave the user without a crontab
    try:
        # We'll create a temporary file to pass to crontab as input
        with tempfile.NamedTemporaryFile(dir=constants.LOC, prefix='.cron-') as fh:
            fh.write(content)
            fh.flush()
            retval, stdout, stderr = execute(['crontab', fh.name])
    except OSError:
        return False
    if retval != constants.EXIT_STATUS_OK:
        output = ' '.join(stream.read().strip() for stream in (stdout, stderr) if stream)
        raise CronError(f"Failure to install crontab: program exited with status {retval}. {output}".strip(),
                        crontab=content.decode('utf-8', errors='replace'))
    return True


def is_fwbackups_entry(line):
    """Returns True if fwbackups wrote this crontab line: it ends with our
    signature. The rest of the line needs no parsing, and may be in any
    encoding."""
    if line.is_comment_or_whitespace():
        return False
    return line.get_raw_entry_text().rstrip().endswith(constants.CRON_SIGNATURE.encode('utf-8'))


def clean_fwbackups_entries():
    """Reads the crontab and returns its lines without the entries that
    fwbackups wrote. Does not write any changes to the crontab."""
    return [line for line in read() if not is_fwbackups_entry(line)]
