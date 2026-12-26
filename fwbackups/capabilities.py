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
Finds out what this computer supports. Everything that needs a program which may not
be installed asks here, so that all of it looks in the same place and in the same way.
"""
import subprocess
from enum import StrEnum

from fwbackups import executeSub
from fwbackups.i18n import _


class Capability(StrEnum):
    """Something that only some computers support. The value is the command that has
    to be installed for it."""
    CRON = 'crontab'
    RPM = 'rpm'
    PACMAN = 'pacman'
    DPKG = 'dpkg'
    PIGZ = 'pigz'
    ZSTD = 'zstd'


class DetectionError(Exception):
    """It is not known what the computer supports. The text says why."""


def detect(environment=None):
    """Returns the set of each Capability that this computer has. Inside Flatpak, this
    is about the host, because the commands run there. environment has the variables
    that the commands will run with, by default those of this process. Raises a
    DetectionError if the commands could not be looked up."""
    # Not shutil.which(): that would look inside the Flatpak. The last line tells apart
    # that nothing is installed and that the host can't be reached.
    script = 'for command in %s; do command -v "$command" >/dev/null && echo "$command"; done; echo end' % ' '.join(Capability)
    try:
        sub = executeSub(script, env=environment, shell=True, stdoutfd=subprocess.PIPE)
        output, errors = sub.communicate()
    except (OSError, UnicodeError) as error:
        raise DetectionError(str(error)) from error
    *found, end = output.split() or ['']
    if end != 'end':
        raise DetectionError(errors.strip() or _('The commands of this computer could not be looked up (exit status %s).') % sub.returncode)
    return {Capability(command) for command in found}
