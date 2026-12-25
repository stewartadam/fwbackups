#!/usr/bin/env python3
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

import getopt
import os
import sys
from pathlib import Path

launched_from = Path(__file__)
local_fwbackups_root = launched_from.parent.parent
init_py_file = local_fwbackups_root / 'fwbackups' / '__init__.py'
if init_py_file.exists():  # check if we are running from source
    sys.path.insert(0, str(local_fwbackups_root))
    print("Running from source: ", local_fwbackups_root)

import fwbackups
from fwbackups import cli
from fwbackups import const as constants
from fwbackups.i18n import _
from fwbackups.operations import backup

fwbackups.useSharedTempFolder()


def usage():
    print(_("""Usage: fwbackups-run [OPTIONS] Set_Name(s)
Options:
  -v, --verbose  :  Increase verbosity (print debug messages)
  -h, --help  :  Print this message and exit
  -l, --silent  :  Print messages to log file only
  -f, --force :  Run the backup even if the set is disabled.

Set_Name(s) is space-seperated list of set names to run backups of."""))
    print()
    print(_("""Exit status:
  0  :  Everything was backed up
  1  :  A backup failed or was cancelled, or a set was not found
  3  :  A backup finished with errors and was saved as a partial backup"""))


# Only if we're in main execution
if __name__ == "__main__":
    verbose = False
    printToo = True
    forceRun = False
    try:
        avalableOptions = ["help", "verbose", "silent", "force"]
        # letter = plain options
        # letter: = option with arg
        (opts, rest_args) = getopt.gnu_getopt(sys.argv[1:], "hvlf", avalableOptions)
    except (getopt.GetoptError) as e:
        cli.exitWithUsageError(e)
    # Remove options from paths
    sets = [setPath for setPath in sys.argv[1:]]
    for i in opts:
        for ii in i:
            try:
                sets.remove(ii)
            except BaseException:
                pass
    # Parse args, take action
    if opts == []:
        pass
    else:
        for (opt, value) in opts:
            if opt == "-h" or opt == "--help":
                usage()
                sys.exit(1)
            if opt == "-v" or opt == "--verbose":
                verbose = True
            if opt == "-l" or opt == "--silent":
                printToo = False
            if opt == "-f" or opt == "--force":
                forceRun = True
    if not len(sets) >= 1:
        cli.exitWithUsageError(_('Invalid usage: Requires at least one set name to backup'))
    runner = cli.BackupRunner(cli.setupLogger(verbose, printToo))
    failed = False
    partial = False
    # For the log: cron and other schedulers run us without a terminal
    try:
        trigger = 'command-line' if sys.stdin.isatty() else 'scheduled'
    except (AttributeError, ValueError):  # stdin is closed or missing
        trigger = 'scheduled'
    for setPath in sets:
        if runner.terminated:
            failed = True
            break
        setPath = os.path.join(constants.SETLOC, "%s.conf" % setPath)
        if not os.path.exists(setPath):
            runner.logger.logmsg("ERROR", _("The set configuration for '%s' was not found - skipping.") % setPath)
            failed = True
            continue
        status = runner.run(backup.SetBackupOperation, setPath, forceRun=forceRun, trigger=trigger)
        if status == constants.EXIT_STATUS_FAILED:
            failed = True
        elif status == constants.EXIT_STATUS_PARTIAL:
            partial = True
    if failed:
        sys.exit(constants.EXIT_STATUS_FAILED)
    if partial:
        sys.exit(constants.EXIT_STATUS_PARTIAL)
