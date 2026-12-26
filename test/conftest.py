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
Shared pytest setup: runs the test files in a throwaway home folder.

pytest imports this file before the test files, so the real configuration and log
are left alone.
"""
import os
import shutil
import tempfile

import pytest

SCRATCH = tempfile.mkdtemp(prefix='fwbackups-test-')
HOME = os.path.join(SCRATCH, 'home')
tempfile.tempdir = SCRATCH  # the test files' own temporary folders go here too
os.environ['HOME'] = HOME
os.environ['USERPROFILE'] = HOME
# Keeps the tests away from the user's real systemd, and from its folder. In the
# Flatpak, commands on the host need the bus, and no test that runs there uses systemd.
if not os.path.exists('/.flatpak-info'):
    for name in ('XDG_RUNTIME_DIR', 'DBUS_SESSION_BUS_ADDRESS', 'XDG_CONFIG_HOME'):
        os.environ.pop(name, None)

# This must come after the above: fwbackups reads the home folder on import.
from fwbackups import const as constants
from fwbackups import fwlogger

os.makedirs(constants.SETLOC)


def pytest_unconfigure():
    shutil.rmtree(SCRATCH, ignore_errors=True)


@pytest.fixture(scope='module', autouse=True)
def cleanHome():
    """Starts each test file with an empty home folder and log"""
    os.environ['HOME'] = HOME  # in case a test file changed it when it was imported
    os.environ['USERPROFILE'] = HOME
    for handler in fwlogger.getLogger().handlers:
        handler.close()  # it opens the new log with the next message
    shutil.rmtree(HOME)
    os.makedirs(constants.SETLOC)
