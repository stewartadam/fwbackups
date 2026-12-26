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
"""What the command-line tools, fwbackups-run and fwbackups-runonce, share"""
import argparse
import os
import signal
import sys
import time
import traceback

import fwbackups

from . import config, fwlogger
from . import const as constants
from .i18n import _
from .operations import Result, backup


def exitWithUsageError(error):
    """Reports that the command was not used correctly, and exits"""
    print(_('Error: %s') % error)
    print(_('Run with --help for usage information.'))
    sys.exit(constants.EXIT_STATUS_FAILED)


def setupLogger(verbose=False, printToo=True):
    """Creates the settings folder if needed and returns the logger, set up as
    the preferences and the arguments say. Exits if there can't be a folder."""
    try:
        config._setupConf()
    except config.ConfigError as error:
        print(_('Error: %s') % error, file=sys.stderr)
        sys.exit(constants.EXIT_STATUS_FAILED)
    prefs = config.PrefsConf(create=True)
    if verbose or int(prefs.get('Preferences', 'AlwaysShowDebug')) == 1:
        level = fwlogger.L_DEBUG
    else:
        level = fwlogger.L_INFO
    logger = fwlogger.getLogger()
    logger.setLevel(level)
    logger.setPrintToo(printToo)
    return logger


class ArgumentParser(argparse.ArgumentParser):
    """Parses the arguments of a command-line tool. The tool prints its own
    help, and wrong usage is reported the way exitWithUsageError() does it."""

    def __init__(self):
        super().__init__(add_help=False)
        self.add_argument('-h', '--help', action='store_true')
        self.add_argument('-v', '--verbose', action='store_true')
        self.add_argument('rest', nargs='*')

    def error(self, message):
        exitWithUsageError(message)

    def parse(self, arguments=None):
        """Returns the parsed arguments, with the ones that are not options in
        `rest'. Options may come before, between and after those. Everything
        after a `--' is not an option, whatever it looks like."""
        arguments = sys.argv[1:] if arguments is None else list(arguments)
        after = []
        if '--' in arguments:
            # parse_intermixed_args() would read these as options again
            position = arguments.index('--')
            arguments, after = arguments[:position], arguments[position + 1:]
        parsed = self.parse_intermixed_args(arguments)
        parsed.rest += after
        return parsed


class BackupRunner:
    """Runs backup operations one after the other, and cancels the current one
    on SIGINT (ctrl + c) and SIGTERM. terminated tells if a SIGTERM came, for
    example when logging out: don't start another backup then."""

    def __init__(self, logger):
        self.logger = logger
        self.operation = None
        self.terminated = False
        signal.signal(signal.SIGINT, self._handleStop)
        signal.signal(signal.SIGTERM, self._handleTerminate)

    def _handleStop(self, signum, frame):
        if self.operation is not None:
            self.operation.cancelOperation()

    def _handleTerminate(self, signum, frame):
        self.terminated = True
        self._handleStop(signum, frame)

    def run(self, operationClass, *args, **kwargs):
        """Creates an operation with these arguments, runs it until it is done
        and returns the exit status for its result"""
        try:
            self.operation = operationClass(*args, logger=self.logger, **kwargs)
        except Exception:
            # Print this even if the messages are only for the log file
            printToo = self.logger.getPrintToo()
            self.logger.setPrintToo(True)
            self.logger.logmsg('WARNING', _("An error occurred while initializing the backup operation!"))
            self.logger.logmsg('ERROR', traceback.format_exc())
            self.logger.setPrintToo(printToo)
            return constants.EXIT_STATUS_FAILED
        thread = fwbackups.runFuncAsThread(self.operation.start)
        while thread.is_alive():
            time.sleep(0.1)
        self.logger.logmsg('DEBUG', _('Thread returned with retval %s') % thread.retval)
        if thread.retval == -1:
            self.logger.logmsg('WARNING', _('There was an error while performing the backup!'))
            self.logger.logmsg('ERROR', thread.traceback)
        return self._exitStatus(thread.retval)

    def _exitStatus(self, retval):
        if retval is Result.SUCCESS:
            return constants.EXIT_STATUS_OK
        if retval is Result.PARTIAL:
            return constants.EXIT_STATUS_PARTIAL
        return constants.EXIT_STATUS_FAILED


def _runUsage():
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


def run(arguments=None):
    """fwbackups-run: backs up the named sets, one after the other"""
    fwbackups.useSharedTempFolder()
    parser = ArgumentParser()
    parser.add_argument('-l', '--silent', action='store_true')
    parser.add_argument('-f', '--force', action='store_true')
    arguments = parser.parse(arguments)
    if arguments.help:
        _runUsage()
        sys.exit(1)
    verbose = arguments.verbose
    printToo = not arguments.silent
    forceRun = arguments.force
    sets = arguments.rest
    if not len(sets) >= 1:
        exitWithUsageError(_('Invalid usage: Requires at least one set name to backup'))
    runner = BackupRunner(setupLogger(verbose, printToo))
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


def _runOnceUsage():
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


def runOnce(arguments=None):
    """fwbackups-runonce: backs up paths to a destination with the given options"""
    fwbackups.useSharedTempFolder()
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
    parser = ArgumentParser()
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
    arguments = parser.parse(arguments)
    if arguments.help:
        _runOnceUsage()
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
            exitWithUsageError(_('No such engine `%s\'') % arguments.engine)
        options["Engine"] = arguments.engine
    if arguments.nice is not None:
        try:
            nice = int(arguments.nice)
        except ValueError:
            nice = None
        if nice is None or not -20 <= nice <= 19:
            exitWithUsageError(_('Nice value must be an integer between -20 and 19'))
        if constants.UID != 0 and nice < 0:
            exitWithUsageError(_('You must be root to set a niceness below 0'))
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
            exitWithUsageError(_('Could not read the password file: %s') % error)
    if password is None:
        password = os.environ.get('FWBACKUPS_REMOTE_PASSWORD')
    if password is not None:
        options["RemotePassword"] = config.encodePassword(password)
    if arguments.remote_port is not None:
        options["RemotePort"] = arguments.remote_port
    options["Excludes"] = '\n'.join(excludes)
    if len(paths) < 2:
        exitWithUsageError(_('Requires at least one path to backup and a destination'))
    runner = BackupRunner(setupLogger(verbose))
    # FIXME: Why both? Make RemoteDestination == Destination
    options["Destination"] = paths[-1]
    options["RemoteFolder"] = paths[-1]
    if "DestinationType" not in options:
        exitWithUsageError(_('Destination type was not specified'))
    if "Engine" not in options:
        exitWithUsageError(_('An engine was not specified'))
    onetime = config.OneTimeConf(constants.ONETIMELOC, True)
    onetime.save(paths[:-1], options)
    sys.exit(runner.run(backup.OneTimeBackupOperation, constants.ONETIMELOC))
