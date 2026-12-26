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
Imports, exports and duplicates backup sets
"""
import os

from fwbackups import config, filecopy
from fwbackups import const as constants
from fwbackups.i18n import _


def getPath(setName):
    """Returns the path of the configuration file of a set, whether it exists or not"""
    return os.path.join(constants.SETLOC, "%s.conf" % setName)


def importSet(path):
    """Adds the set in this configuration file. If there is a set with its name already,
    a number is added to the name. Returns the name of the new set. The schedules have to
    be updated afterwards."""
    originalName = os.path.basename(os.path.splitext(path)[0])
    setName = originalName
    counter = 0
    while os.path.exists(getPath(setName)):
        counter += 1
        setName = "%s%s" % (originalName, counter)
    oldConfig = config.ConfigFile(path)
    if 'General' in oldConfig.sections():
        filecopy.copy(path, getPath(setName))
        config.BackupSetConf(getPath(setName))  # upgrades and validates it
    else:
        _convertSet(oldConfig, setName)
    return setName


def _convertSet(oldConfig, setName):
    """Creates a set from a config.ConfigFile of a version before 1.43.0"""
    setConf = config.BackupSetConf(getPath(setName), True)
    paths = [oldConfig.get('paths', option) for option in oldConfig.options('paths')]
    if oldConfig.get('prefs', 'autotar'):
        paths.append('/etc')
    options = config.SetOptions(
        pkgListsToFile=oldConfig.getboolean('prefs', 'autorpm'),
        oldToKeep=int(oldConfig.get('prefs', 'tokeep')),
        # this can only be done if the user is root
        diskInfoToFile=constants.UID == 0 and oldConfig.getboolean('prefs', 'autodiskinfo'))
    setConf.save(paths, options, config.SetTimes())


def exportSet(setName, folder):
    """Copies the configuration file of a set to the folder. Replaces the file if there is
    one."""
    filecopy.copy(getPath(setName), folder)


def duplicateSet(setName):
    """Makes a copy of a set, and returns its name. The schedules have to be updated
    afterwards."""
    newName = setName
    while True:
        newName += _("_copy")
        if not os.path.exists(getPath(newName)):
            break
    filecopy.copy(getPath(setName), getPath(newName))
    return newName
