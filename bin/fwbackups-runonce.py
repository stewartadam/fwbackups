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
from fwbackups import cli, config
from fwbackups import const as constants
from fwbackups.i18n import _
from fwbackups.operations import backup

fwbackups.useSharedTempFolder()


def usage():
    print(_("""Usage: fwbackups-runonce --destination-type=TYPE --engine=ENGINE [OPTIONS] Path(s) Destination
Options:
  -v, --verbose  :  Increase verbosity (print debug messages)
  -h, --help  :  Print this message and exit
  -r, --recursive  :  Perform a recursive backup
  -i, --hidden  :  Include hidden files in the backup
  -p, --packages2file  :  Print installed package list to a text file
  -d, --diskinfo2file  :  Save the disk layout to files
  -s, --sparse  :  Handle sparse files efficiently
  -e, --engine=ENGINE  :  Use specified backup engine.
              Valid engines are tar, tar.gz, tar.bz2 and rsync.
  -x, --exclude='PATTERN'  :  Skip files matching PATTERN.
  -n, --nice=NICE  :  Indicate the niceness of the backup process (-20 to 19)
  --destination-type=TYPE  :  Destination type (`local' or `remote (ssh)')
  --remote-host=HOSTNAME  :  Connect to remote host `HOSTNAME'
  --remote-username=USERNAME  :  Connect as specified username
  --remote-password=PASSWORD  :  Connect using password `PASSWORD'
  --remote-port=PORT  :  Connect on specified port (default: from ~/.ssh/config, or 22)

Path(s) is space-seperated list of paths to include in the backup.
Destination is the directory where the OneTime backup should be placed within.

Defaults to tar engine and local destination unless specified otherwise.
Supplying --remote* will have no effect unless thedestination type is
`remote (ssh)'."""))
    print()
    print(_("""Other users of this computer can see a password given with --remote-password
while the backup runs. To keep it private, use one of these instead:
  --remote-password-file=FILE  :  Connect using the password on the first line of FILE
  FWBACKUPS_REMOTE_PASSWORD  :  Environment variable with the password"""))
    print()
    print(_("""Exit status:
  0  :  Everything was backed up
  1  :  The backup failed or was cancelled
  3  :  A backup finished with errors and was saved as a partial backup"""))


# Only if we're in main execution
if __name__ == "__main__":
    # set the defaults
    options = {}
    options["Recursive"] = 0
    options["BackupHidden"] = 0
    options["PkgListsToFile"] = 0
    options["DiskInfoToFile"] = 0
    options["Sparse"] = 0
    options["SingleFilesystem"] = 0
    options["FollowLinks"] = 0
    options["Incremental"] = 0
    options["Nice"] = 0
    options["RemoteHost"] = ''
    options["RemoteUsername"] = ''
    options["RemotePassword"] = ''
    options["RemotePort"] = ''
    parser = cli.ArgumentParser()
    parser.add_argument('-r', '--recursive', action='store_true')
    parser.add_argument('-i', '--hidden', action='store_true')
    parser.add_argument('-p', '--packages2file', action='store_true')
    parser.add_argument('-d', '--diskinfo2file', action='store_true')
    parser.add_argument('-s', '--sparse', action='store_true')
    parser.add_argument('-e', '--engine')
    parser.add_argument('-x', '--exclude', action='append', default=[])
    parser.add_argument('-n', '--nice')
    parser.add_argument('--destination-type')
    parser.add_argument('--remote-host')
    parser.add_argument('--remote-username')
    parser.add_argument('--remote-password')
    parser.add_argument('--remote-password-file')
    parser.add_argument('--remote-port')
    arguments = parser.parse()
    if arguments.help:
        usage()
        sys.exit(1)
    verbose = arguments.verbose
    paths = arguments.rest
    excludes = arguments.exclude
    options["Recursive"] = int(arguments.recursive)
    options["BackupHidden"] = int(arguments.hidden)
    options["PkgListsToFile"] = int(arguments.packages2file)
    options["DiskInfoToFile"] = int(arguments.diskinfo2file)
    options["Sparse"] = int(arguments.sparse)
    if arguments.engine is not None:
        if arguments.engine not in ['tar', 'tar.gz', 'tar.bz2', 'rsync']:
            cli.exitWithUsageError(_('No such engine `%s\'') % arguments.engine)
        options["Engine"] = arguments.engine
    if arguments.nice is not None:
        try:
            nice = int(arguments.nice)
        except ValueError:
            nice = None
        if nice is None or not -20 <= nice <= 19:
            cli.exitWithUsageError(_('Nice value must be an integer between -20 and 19'))
        if constants.UID != 0 and nice < 0:
            cli.exitWithUsageError(_('You must be root to set a niceness below 0'))
        options["Nice"] = arguments.nice
    if arguments.destination_type is not None:
        options["DestinationType"] = arguments.destination_type
    if arguments.remote_host is not None:
        options["RemoteHost"] = arguments.remote_host
    if arguments.remote_username is not None:
        options["RemoteUsername"] = arguments.remote_username
    # The password on the command line wins, then the file, then the environment
    password = arguments.remote_password
    if password is not None:
        print(_('Warning: other users of this computer can see a password given with --remote-password. '
                'Use --remote-password-file or the FWBACKUPS_REMOTE_PASSWORD environment variable instead.'),
              file=sys.stderr)
    if password is None and arguments.remote_password_file is not None:
        try:
            with open(arguments.remote_password_file, encoding='utf-8') as fh:
                password = fh.readline().rstrip('\r\n')
        except (OSError, UnicodeDecodeError) as error:
            cli.exitWithUsageError(_('Could not read the password file: %s') % error)
    if password is None:
        password = os.environ.get('FWBACKUPS_REMOTE_PASSWORD')
    if password is not None:
        options["RemotePassword"] = config.encodePassword(password)
    if arguments.remote_port is not None:
        options["RemotePort"] = arguments.remote_port
    options["Excludes"] = '\n'.join(excludes)
    if len(paths) < 2:
        cli.exitWithUsageError(_('Requires at least one path to backup and a destination'))
    runner = cli.BackupRunner(cli.setupLogger(verbose))
    # FIXME: Why both? Make RemoteDestination == Destination
    options["Destination"] = paths[-1]
    options["RemoteFolder"] = paths[-1]
    if "DestinationType" not in options:
        cli.exitWithUsageError(_('Destination type was not specified'))
    if "Engine" not in options:
        cli.exitWithUsageError(_('An engine was not specified'))
    onetime = config.OneTimeConf(constants.ONETIMELOC, True)
    onetime.save(paths[:-1], options)
    sys.exit(runner.run(backup.OneTimeBackupOperation, constants.ONETIMELOC))
