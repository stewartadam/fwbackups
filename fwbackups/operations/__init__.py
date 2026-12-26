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
This file contains generic code needed for all of the operations
"""
__all__ = ['backup', 'restore']

import os
import shutil
import traceback
from dataclasses import dataclass, replace
from enum import Enum

import fwbackups
from fwbackups import OperationCancelled, config, sftp
from fwbackups.i18n import _


class Result(Enum):
    """How an operation ended. Only SUCCESS counts as true."""
    SUCCESS = 'success'
    PARTIAL = 'partial'  # a backup that ran to the end, but with errors
    FAILED = 'failed'
    CANCELLED = 'cancelled'

    def __bool__(self):
        return self is Result.SUCCESS


@dataclass(frozen=True)
class Progress:
    """What an operation is doing. status is a BackupStatus or RestoreStatus, or None
    before it starts. While there are paths to back up, current is the number of the
    one it is at, out of total. path is the file or folder that is copied now, if that
    is known."""
    status: Enum = None
    current: int = 0
    total: int = 0
    path: str = None


class Common:
    """Base class for all operations"""
    # Options that getOptions() converts, besides those of the SSH connection
    BOOLEAN_OPTIONS = ()
    INTEGER_OPTIONS = ()

    def __init__(self, logger=None, printToo=True):
        """Initializes elements common to all operations. If no logger is specified,
        a new one will be created."""
        # Initialize a logger if none passed
        if not logger:
            from fwbackups import fwlogger
            self.logger = fwlogger.getLogger()
        else:
            self.logger = logger
        self.progress = Progress()
        # Called with the Progress whenever it changes, in the thread of the operation
        self.onProgress = None
        # No pids to kill, we're not cancelling
        self.pids = []
        self.toCancel = False
        # Execute commands with this environment.
        self.environment = {'PATH': os.getenv('PATH')}

    def getOptions(self, conf):
        """Loads all the options from a configuration file, which stores them as
        text, and returns them in a dictionary with the types that operations use"""
        options = conf.getOptions()
        if options['RemotePort']:  # else it comes from the SSH configuration
            options['RemotePort'] = int(options['RemotePort'])
        options['RemotePassword'] = config.decodePassword(options['RemotePassword'])
        for option in self.BOOLEAN_OPTIONS:
            options[option] = options[option] in [1, '1', True, 'True']
        for option in self.INTEGER_OPTIONS:
            options[option] = int(float(options[option]))  # the window saves some as `5.0'
        return options

    def start(self):
        """Runs the operation and returns its Result. Anything unexpected is
        raised, but cancelling isn't."""
        try:
            return self.run()
        except OperationCancelled:
            return Result.CANCELLED
        finally:
            self.disconnect()

    def disconnect(self):
        """Closes the connection to the server, if any. May be subclassed."""

    def run(self):
        """Does the work of start(). Must be subclassed."""
        raise NotImplementedError(_('This function is designed to be subclassed'))

    def cancelOperation(self):
        """Requests the current operation stops as soon as possible"""
        self.logger.info(_('Canceling the current operation!'))
        if self.pids:
            for process in self.pids:
                try:
                    self.logger.debug(_('Stopping process with ID %s') % process)
                    fwbackups.kill(process, 9)
                except Exception as error:
                    self.logger.warning(_('Could not stop process %s: %s') % (process, error))
                    continue
        self.toCancel = True

    def ifCancel(self, fh=None):
        """Checks if another thread requested the operation be cancelled via
        cancelOperation(). If a file-handle 'fh' is given, it will be closed."""
        if self.toCancel:
            self.logger.info(_('The operation has been cancelled.'))
            if fh is not None:
                fh.close()
            raise OperationCancelled

    def setProgress(self, status, **changes):
        """Changes the progress, and tells onProgress about it"""
        self.progress = replace(self.progress, status=status, **changes)
        if self.onProgress is not None:
            self.onProgress(self.progress)

    def onError(self, func, path, error):
        """Handles errors when performing file operations. May be subclassed."""
        self.logger.warning(_('Error handling file `%s\'') % path)
        self.logger.debug(_('Output:\n%s') % ('func:%s\nerror:%r' % (func, error)))

    def removePath(self, path):
        """Deletes a local file or link, or a folder with everything in it.
        Whatever can't be deleted is passed to onError(), and stays."""
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path, onexc=self.onError)
            return
        try:
            os.remove(path)
        except OSError as error:
            self.onError(os.remove, path, error)

    def logSkipped(self, paths):
        """Logs which paths were left out because they aren't files or folders"""
        # Names that aren't valid UTF-8 can't be written to the log as they are
        names = [os.fsencode(path).decode('utf-8', 'replace') for path in paths]
        for name in names:
            self.logger.debug(_("Left out `%s', because it is not a file or folder") % name)
        if names:
            # Not a warning: they have no data, and most home folders have some
            self.logger.info(_('Left out %(count)i sockets, pipes, devices or broken links. The first one: %(path)s') % {
                'count': len(names), 'path': names[0]})

    def testServer(self, destination):
        """Connects to a RemoteDestination. Returns whether its folder is one. If
        there is no connection, logs an error and returns None."""
        host = self.options['RemoteHost']
        self.logger.debug(_('Attempting to connect to SFTP server %s...') % host)
        try:
            with destination.connect(timeout=10) as folder:
                isFolder = folder.isFolder()
        except Exception as error:
            self.logger.error('\n'.join(sftp.describeError(error, host)))
            self.logger.debug(_('Connecting to SFTP server {RemoteHost} failed:').format(RemoteHost=host) + "\n" + traceback.format_exc())
            return None
        self.logger.debug(_('Connecting to SFTP host {RemoteHost} succeeded.').format(RemoteHost=host))
        return isFolder

    def prepareDestinationFolder(self, folder, createNonExistant=True):
        """Prepare a destination folder for an operation"""
        if os.path.exists(folder):
            self.logger.debug(_('Destination folder `%s\' exists') % folder)
        # folder doesn't exist; try to create if specified
        elif createNonExistant:
            try:
                os.mkdir(folder, 0o755)
                self.logger.debug(_("Created destination folder `%s'") % folder)
            except OSError as error:
                self.logger.error(_("The destination folder `%(a)s' could not be created: %(b)s") % {'a': folder, 'b': error})
                return False
        # make sure the folder is writable
        if not fwbackups.CheckPerms(folder):
            self.logger.warning(_("You do not have read and write permissions on the destination `%s' - if you backed up system files, this operation may fail.") % folder)
        return True
