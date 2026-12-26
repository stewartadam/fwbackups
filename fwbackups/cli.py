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
    prefs, error = config.readPreferences()
    if verbose or str(prefs['AlwaysShowDebug']) == '1':
        level = fwlogger.L_DEBUG
    else:
        level = fwlogger.L_INFO
    logger = fwlogger.getLogger()
    logger.setLevel(level)
    logger.setPrintToo(printToo)
    if error:
        logger.logmsg('WARNING', _('The preferences could not be read, so the default preferences are used: %s') % error)
    return logger


class _HelpFormatter(argparse.RawDescriptionHelpFormatter):
    """Keeps the line breaks of the text around the options, and translates
    the word in front of the usage line"""

    def add_usage(self, usage, actions, groups, prefix=None):
        super().add_usage(usage, actions, groups, _('Usage: ') if prefix is None else prefix)


class ArgumentParser(argparse.ArgumentParser):
    """Parses the arguments of a command-line tool and prints its help. Wrong
    usage is reported the way exitWithUsageError() does it."""

    def __init__(self, prog, usage, description, epilog):
        """prog is the name of the command. usage is its line in the help,
        description the text above the options and epilog the text below."""
        super().__init__(prog=prog, usage=usage, description=description, epilog=epilog, add_help=False,
                         formatter_class=_HelpFormatter)
        self.options = self.add_argument_group(_('Options'))
        self.add_option('-h', '--help', action='store_true', help=_('Print this message and exit'))
        self.add_option('-v', '--verbose', action='store_true', help=_('Increase verbosity (print debug messages)'))
        # The usage line and the description say what these are
        self.add_argument('rest', nargs='*', help=argparse.SUPPRESS)

    def add_option(self, *names, **settings):
        """Adds an option, as add_argument() does, to the options in the help"""
        return self.options.add_argument(*names, **settings)

    def error(self, message):
        exitWithUsageError(message)

    def parse(self, arguments=None):
        """Returns the parsed arguments, with the ones that are not options in
        `rest'. Options may come before, between and after those. Everything
        after a `--' is not an option, whatever it looks like. Prints the help
        and exits if it was asked for."""
        arguments = sys.argv[1:] if arguments is None else list(arguments)
        after = []
        if '--' in arguments:
            # parse_intermixed_args() would read these as options again
            position = arguments.index('--')
            arguments, after = arguments[:position], arguments[position + 1:]
        parsed = self.parse_intermixed_args(arguments)
        parsed.rest += after
        if parsed.help:
            self.print_help()
            sys.exit(1)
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


def run(arguments=None):
    """fwbackups-run: backs up the named sets, one after the other"""
    fwbackups.useSharedTempFolder()
    parser = ArgumentParser(
        'fwbackups-run', _('%(prog)s [OPTIONS] Set_Name(s)'),
        _('Set_Name(s) is a space-separated list of the names of the sets to back up.'),
        _("""Exit status:
  0  :  Everything was backed up
  1  :  A backup failed or was cancelled, or a set was not found
  3  :  A backup finished with errors and was saved as a partial backup"""))
    parser.add_option('-l', '--silent', action='store_true', help=_('Print messages to log file only'))
    parser.add_option('-f', '--force', action='store_true', help=_('Run the backup even if the set is disabled'))
    arguments = parser.parse(arguments)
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
    parser = ArgumentParser(
        'fwbackups-runonce', _('%(prog)s --destination-type=TYPE --engine=ENGINE [OPTIONS] Path(s) Destination'),
        _("""Path(s) is a space-separated list of the paths to back up.
Destination is the folder in which the one-time backup is placed.

The --remote options have no effect unless the destination type is
`remote (ssh)'."""),
        _("""Other users of this computer can see a password given with --remote-password
while the backup runs. To keep it private, use --remote-password-file, or put
the password in the FWBACKUPS_REMOTE_PASSWORD environment variable.""") + '\n\n' + _("""Exit status:
  0  :  Everything was backed up
  1  :  The backup failed or was cancelled
  3  :  A backup finished with errors and was saved as a partial backup"""))
    parser.add_option('-r', '--recursive', action='store_true', help=_('Perform a recursive backup'))
    parser.add_option('-i', '--hidden', action='store_true', help=_('Include hidden files in the backup'))
    parser.add_option('-p', '--packages2file', action='store_true',
                      help=_('Print installed package list to a text file'))
    parser.add_option('-d', '--diskinfo2file', action='store_true', help=_('Save the disk layout to files'))
    parser.add_option('-s', '--sparse', action='store_true', help=_('Handle sparse files efficiently'))
    parser.add_option('-e', '--engine', metavar='ENGINE',
                      help=_('Use the specified backup engine: tar, tar.gz, tar.bz2 or copy (rsync still works)'))
    parser.add_option('-x', '--exclude', action='append', default=[], metavar='PATTERN',
                      help=_('Skip files matching PATTERN. Can be given several times'))
    parser.add_option('-n', '--nice', metavar='NICE',
                      help=_('Indicate the niceness of the backup process (-20 to 19)'))
    parser.add_option('--destination-type', metavar='TYPE',
                      help=_("Destination type (`local' or `remote (ssh)')"))
    parser.add_option('--remote-host', metavar='HOSTNAME', help=_("Connect to remote host `HOSTNAME'"))
    parser.add_option('--remote-username', metavar='USERNAME', help=_('Connect as specified username'))
    parser.add_option('--remote-password', metavar='PASSWORD', help=_("Connect using password `PASSWORD'"))
    parser.add_option('--remote-password-file', metavar='FILE',
                      help=_('Connect using the password on the first line of FILE'))
    parser.add_option('--remote-port', metavar='PORT',
                      help=_('Connect on specified port (default: from ~/.ssh/config, or 22)'))
    arguments = parser.parse(arguments)
    verbose = arguments.verbose
    paths = arguments.rest
    excludes = arguments.exclude
    options["Recursive"] = int(arguments.recursive)
    options["BackupHidden"] = int(arguments.hidden)
    options["PkgListsToFile"] = int(arguments.packages2file)
    options["DiskInfoToFile"] = int(arguments.diskinfo2file)
    options["Sparse"] = int(arguments.sparse)
    if arguments.engine is not None:
        if arguments.engine not in ['tar', 'tar.gz', 'tar.bz2', 'copy', 'rsync']:
            exitWithUsageError(_('No such engine `%s\'') % arguments.engine)
        # The settings call a direct copy rsync, also when it is uploaded over
        # SFTP. Older versions only know that name.
        options["Engine"] = 'rsync' if arguments.engine == 'copy' else arguments.engine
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
