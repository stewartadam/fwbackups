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
This file contains the logic for the restore operation
"""
import os
import stat
import tarfile
import time
from enum import Enum

import fwbackups
from fwbackups import (
    OperationCancelled,
    config,
    diagnostics,
    filecopy,
    hostfiles,
    operations,
    sftp,
)
from fwbackups.i18n import _
from fwbackups.operations import Result
from fwbackups.operations.backup import LISTS_FOLDER


class RestoreStatus(Enum):
    INITIALIZING = 0
    RESTORING = 1
    RECEIVING_FROM_REMOTE = 2


def extractionFilter(member, path):
    """Decides how to extract a member of a backup archive to the folder path.
    Raises a tarfile.FilterError if it would end up outside of that folder.

    A backup must come back the way it was, so this allows links to anywhere and
    keeps the permissions and owner. Python's own "data" filter, the default
    since Python 3.14, stops at links to absolute paths and changes permissions."""
    member = member.replace(name=os.path.normpath(member.name.lstrip('/' + os.sep)), deep=False)
    if (member.issym() or member.islnk()) and member.name in (os.curdir, os.pardir):
        # Would replace the folder itself
        raise tarfile.OutsideDestinationError(member, path)
    if member.issym():
        # This replaces a link from an earlier restore and doesn't follow it, so
        # only the folder that the link is in matters
        folder = tarfile.TarInfo(os.path.dirname(member.name) or os.curdir)
        folder.type = tarfile.DIRTYPE
        tarfile.tar_filter(folder, path)
    elif member.islnk():
        # Writing to a hard link changes the file it links to, so that file has
        # to be in the folder too. Only the "data" filter checks this.
        member = member.replace(linkname=os.path.normpath(member.linkname), deep=False)
        tarfile.data_filter(member, path)
    else:
        tarfile.tar_filter(member, path)
    return member


class ArchiveFile(tarfile.TarFile):
    """A backup archive that replaces what is read-only from an earlier restore.
    TarFile stops at the first such file, and leaves out the rest."""

    def makefile(self, tarinfo, targetpath):
        """Extracts a file. The path was already checked by the filter."""
        if os.path.lexists(targetpath) and not os.path.isdir(targetpath):
            try:
                os.remove(targetpath)
            except OSError:
                pass  # it may still be possible to write to it, or else that says why
        super().makefile(tarinfo, targetpath)

    def makedir(self, tarinfo, targetpath):
        """Extracts a folder, without what is in it. TarFile sets its permissions
        at the very end."""
        super().makedir(tarinfo, targetpath)
        try:
            os.chmod(targetpath, os.stat(targetpath).st_mode | stat.S_IRWXU)
        except OSError:
            pass  # not supported everywhere, and it may be writable as it is


class RestoreOperation(operations.Common):
    def __init__(self, restorePath, logger=None):
        """Initializes a restore operation. If no logger is specified, a new one
        will be created."""
        operations.Common.__init__(self, logger)
        self.logger.logmsg('INFO', _('Starting restore operation'))
        self.config = config.RestoreConf(restorePath)
        self.options = self.getOptions(self.config)
        self.hostFiles = hostfiles.HostFiles()
        self.options['Engine'] = 'null'  # workaround so prepareDestinationFolder doesn't complain

    def isListsFolder(self, path):
        """Returns True if the backup is restored to / and path is the folder there
        with the package lists and disk information. That is about the backup and
        never was a folder of this computer. Most users can't write to / either."""
        return os.path.basename(path) == LISTS_FOLDER and os.path.realpath(os.path.dirname(path)) == '/'

    def checkPath(self, path):
        """Called for each path before it is restored. Returns False to leave it
        out, and raises a HidingError if it can't be restored."""
        if self.isListsFolder(path):
            self.logger.logmsg('INFO', _("Not restoring the folder `%s', because it is only for information. You can still open it in the backup.") % LISTS_FOLDER)
            return False
        self.hostFiles.checkWrite(path)
        return True

    def restoreArchive(self):
        """Restores the local archive Source to Destination. Raises a
        CopyTreeError if files were left out."""
        errors = []
        listsFolder = os.path.join(self.options['Destination'], LISTS_FOLDER)
        skipped = []

        def cancelOrFilter(member, path):
            """Called for each member, before it is extracted"""
            self.ifCancel()
            member = extractionFilter(member, path)
            target = os.path.join(path, member.name)
            if member.name.split('/')[0] == LISTS_FOLDER and self.isListsFolder(listsFolder):
                if not skipped:
                    self.checkPath(listsFolder)  # logs it, once for all of its files
                skipped.append(target)
                return None
            try:
                self.hostFiles.checkWrite(target)
            except hostfiles.HidingError as error:
                # Folders on the way to files that can be restored, such as / itself
                if not (member.isdir() and self.hostFiles.hasSharedFolders(target)):
                    errors.append('%s: %s' % (target, error))
                return None
            return member
        with ArchiveFile.open(self.options['Source'], 'r') as archive:
            archive.extractall(self.options['Destination'], filter=cancelOrFilter)
        if errors:
            raise filecopy.CopyTreeError(errors)

    def logAttributeErrors(self, errors):
        """Logs a warning if permissions or dates could not be restored. errors
        is a list with one message for each file or folder."""
        if errors:
            # Not an error: some filesystems don't support it, and no data is missing
            self.logger.logmsg('WARNING', _('Could not restore the permissions or date of %(count)i files or folders. The first one: %(error)s') % {
                'count': len(errors), 'error': errors[0]})

    def restoreFolder(self):
        """Restores the local folder Source to Destination"""
        attributeErrors = []
        try:
            filecopy.copytree(self.options['Source'], self.options['Destination'], symlinks=True, attributeErrors=attributeErrors,
                              checkCancel=self.ifCancel, checkPath=self.checkPath)
        finally:
            self.logAttributeErrors(attributeErrors)

    def hostHasDestination(self):
        """Returns False if nothing that is restored to Destination would reach
        this computer, because the Flatpak has a folder of its own there. Logs an
        error in that case."""
        destination = self.options['Destination']
        try:
            if self.hostFiles.state(destination, followLinks=True) or self.hostFiles.hasSharedFolders(destination):
                return True
        except OSError as error:
            self.logger.logmsg('ERROR', str(error))
            return False
        self.logger.logmsg('ERROR', _("Can't restore to `%s', because the Flatpak has no access to that folder of your computer. Choose another one, such as a folder in your home folder.") % destination)
        return False

    def run(self):
        """Restores a backup. If it is cancelled, what was restored until then
        stays."""
        wasErrors = False
        self.logger.logmsg('INFO', diagnostics.runtime_summary())
        if self.options['RemoteSource']:  # check if server settings are OK
            self.logger.logmsg('DEBUG', _('Attempting to connect to server'))
            thread = fwbackups.runFuncAsThread(sftp.testConnection,
                                               self.options['RemoteHost'], self.options['RemoteUsername'],
                                               self.options['RemotePassword'], self.options['RemotePort'],
                                               self.options['RemoteSource'])
            while thread.retval is None:
                time.sleep(0.1)
            # Check for errors, if any
            import socket

            if thread.retval is True:
                pass
            elif isinstance(thread.exception, sftp.AuthenticationError):
                self.logger.logmsg('ERROR', _('A connection was established, but authentication ' +
                                              'failed. Please verify the username and password ' +
                                              'and try again.'))
                return Result.FAILED
            elif isinstance(thread.exception, socket.timeout):
                self.logger.logmsg('ERROR', _('A connection to the server has timed out. ' +
                                              'Please verify your settings and try again.'))
                return Result.FAILED
            elif isinstance(thread.exception, (socket.gaierror, socket.error)):
                self.logger.logmsg('ERROR', _('A connection to the server could not be established.\n' +
                                              'Error %(a)s: %(b)s' +
                                              '\nPlease verify your settings and try again.') % {'a': type(thread.exception), 'b': str(thread.exception)})
                return Result.FAILED
            elif isinstance(thread.exception, sftp.SSHError):
                self.logger.logmsg('ERROR', _('A connection to the server could not be established ' +
                                              'because an error occurred: %s' +
                                              '\nPlease verify your settings and try again.') % str(thread.exception))
                return Result.FAILED
        self.ifCancel()
        # source types:     'set' 'local archive' 'local folder'
        #                   'remote archive (SSH)', 'remote folder (SSH)'

        # We don't want to raise a hard error, that's already in the log.
        # So we settle for returning a failure.
        if not self.hostHasDestination():
            return Result.FAILED
        # don't need source type logic, /destination/ is always a folder
        if not self.prepareDestinationFolder(self.options['Destination']):
            return Result.FAILED
        self.logger.logmsg('INFO', _('Restoring to: local folder on %s') % diagnostics.describe_filesystem(self.options['Destination'], self.environment))
        # Receive files from remote server
        if self.options['RemoteSource']:
            self.logger.logmsg('INFO', _('Receiving files from server'))
            self._status = RestoreStatus.RECEIVING_FROM_REMOTE  # receiving files
            try:
                # download file to location where we expect source to be
                client, sftpClient = sftp.connect(self.options['RemoteHost'], self.options['RemoteUsername'], self.options['RemotePassword'], self.options['RemotePort'])
                try:
                    attributeErrors = []
                    sftp.receive(sftpClient, self.options['RemoteSource'], self.options['Destination'], attributeErrors,
                                 checkCancel=self.ifCancel, checkPath=self.checkPath)
                    self.logAttributeErrors(attributeErrors)
                    # This is used later to terminate the restore operation early
                    remoteSourceIsFolder = sftp.isFolder(sftpClient, self.options['RemoteSource'])
                finally:
                    sftpClient.close()
                    client.close()
            except Exception as error:
                self.logger.logmsg('ERROR', _('Could not receive file from server: %s') % error)
                wasErrors = True
            if wasErrors or remoteSourceIsFolder:
                # We are dealing with a remote folder - our job here is done
                # Either that or an error was encountered above
                self.logger.logmsg('INFO', _('Finished restore operation'))
                return Result.FAILED if wasErrors else Result.SUCCESS
        self._status = RestoreStatus.RESTORING  # restoring
        try:
            if self.options['SourceType'] == 'set':  # we don't know the type
                if os.path.isfile(self.options['Source']):
                    self.restoreArchive()
                elif os.path.isdir(self.options['Source']):  # we are dealing with rsync
                    self.restoreFolder()
                else:  # oops, something is up
                    self.logger.logmsg('ERROR', _('Source `%s\' is not a file or folder!') % self.options['Source'])
                    return Result.FAILED

            elif self.options['SourceType'] == 'local archive' or self.options['SourceType'] == 'remote archive (SSH)':
                if os.path.isfile(self.options['Source']):
                    self.restoreArchive()
                else:  # oops, something is up
                    self.logger.logmsg('ERROR', _('Source `%s\' is not an archive!') % self.options['Source'])
                    return Result.FAILED
            else:  # folders
                if not os.path.isdir(self.options['Source']):
                    self.logger.logmsg('ERROR', _('Source `%s\' is not a folder') % self.options['Source'])
                    return Result.FAILED
                if not self.prepareDestinationFolder(self.options['Destination']):
                    return Result.FAILED
                self.restoreFolder()

            # Clean up transfered files from remote server
            if self.options['SourceType'] == 'remote archive (SSH)' or (self.options['SourceType'] == 'set' and self.options['RemoteSource']):
                os.remove(self.options['Source'])

        except filecopy.CopyTreeError as error:
            # Names that aren't valid UTF-8 can't be written to the log as they are
            reasons = os.fsencode(str(error)).decode('utf-8', 'replace')
            self.logger.logmsg('ERROR', _('Some files or folders could not be restored:\n%s') % reasons)
            wasErrors = True
        except OperationCancelled:
            if self.options['RemoteSource']:
                # The archive that was downloaded
                try:
                    os.remove(self.options['Source'])
                except OSError as error:
                    self.logger.logmsg('WARNING', _('Could not remove temporary file `%(a)s\': %(b)s') % {'a': self.options['Source'], 'b': error})
            raise
        except BaseException:
            self.logger.logmsg('ERROR', 'Error(s) occurred while restoring certain files or folders.\nPlease check the traceback below to determine if any files are incomplete or missing.')
            import sys
            import traceback
            (etype, value, tb) = sys.exc_info()
            tracebackText = ''.join(traceback.format_exception(etype, value, tb))
            self.logger.logmsg('ERROR', _('Traceback: %s') % tracebackText)
            wasErrors = True

        # All done!
        self.logger.logmsg('INFO', _('Finished restore operation'))
        return Result.FAILED if wasErrors else Result.SUCCESS
