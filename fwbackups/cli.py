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
import signal
import sys
import time
import traceback

import fwbackups

from . import config, fwlogger
from . import const as constants
from .i18n import _
from .operations import Result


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
        print(_('Error: %s') % error.value, file=sys.stderr)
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
