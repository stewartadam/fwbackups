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
The fwbackups logger
"""
import logging
import threading

from fwbackups.i18n import _

from . import const as constants

# The log page finds the severity of a line by its position, see write_log_line()
FORMATTER = logging.Formatter('%(asctime)s :: %(levelname)s : %(message)s', datefmt='%b %d %H:%M:%S')

_setupLock = threading.Lock()


def getLogger():
    """Retrieve the fwbackups logger, which writes to the log file"""
    logger = logging.getLogger('fwbackups-main')
    with _setupLock:
        if not logger.handlers:
            try:
                handler = logging.FileHandler(constants.LOGLOC, 'a', encoding="UTF-8")
            except OSError as error:
                from fwbackups import fwbackupsError
                raise fwbackupsError(_('Could not set up the logger: %s') % str(error)) from error
            handler.setFormatter(FORMATTER)
            logger.addHandler(handler)
            logger.setLevel(logging.DEBUG)
    return logger


def setPrintToo(printToo):
    """If printToo is True, print messages to stdout as we log them. Returns what it
    was before."""
    logger = getLogger()
    before = _printHandler in logger.handlers
    if printToo:
        logger.addHandler(_printHandler)
    else:
        logger.removeHandler(_printHandler)
    return before


def shutdown():
    """Shut down the logging system"""
    logging.shutdown()


class PrintHandler(logging.Handler):
    """Prints messages to stdout"""

    def emit(self, record):
        print(self.format(record))


class CallbackHandler(logging.Handler):
    """Calls a function with the record of each message, after it was written to the
    log file. The function runs in the thread that logged the message."""

    def __init__(self, function):
        super().__init__()
        self.function = function

    def emit(self, record):
        self.function(record)


class LogReader:
    """Reads a log file in steps, while this and other processes write to it"""

    def __init__(self, path):
        self.path = path
        self.position = 0
        self.lastLine = b''

    def read(self):
        """Returns the complete lines added since the last call, or None if what was
        read before is no longer there: the file was cleared, replaced or removed."""
        try:
            with open(self.path, 'rb') as fh:
                fh.seek(self.position - len(self.lastLine))
                if fh.read(len(self.lastLine)) != self.lastLine:
                    return None
                data = fh.read()
        except FileNotFoundError:
            return None if self.position else []
        # The rest of an unfinished line comes with a later call
        data = data[:data.rfind(b'\n') + 1]
        if not data:
            return []
        self.position += len(data)
        lines = data[:-1].split(b'\n')
        self.lastLine = lines[-1] + b'\n'
        return [line.decode('UTF-8', 'replace') for line in lines]


_printHandler = PrintHandler()
_printHandler.setFormatter(FORMATTER)
