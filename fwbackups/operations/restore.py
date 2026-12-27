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
import functools
import os
import stat
import sys
from enum import Enum

from fwbackups import (
    OperationCancelled,
    diagnostics,
    filecopy,
    hostfiles,
    operations,
    sftp,
)
from fwbackups.config import SourceType
from fwbackups.i18n import _
from fwbackups.operations import Result
from fwbackups.operations.backup import LISTS_FOLDER
from fwbackups.operations.destination import RemoteDestination

if sys.version_info >= (3, 14):
    import tarfile
else:  # the same module, which can't read zstd before Python 3.14
    from backports.zstd import tarfile


class RestoreStatus(Enum):
    INITIALIZING = 0
    RESTORING = 1
    RECEIVING_FROM_REMOTE = 2


class ExtractionFilter:
    """Decides how to extract the members of a backup archive to the folder path.

    A backup must come back the way it was, so this allows links to anywhere and
    keeps the permissions and owner. Python's own "data" filter, the default
    since Python 3.14, stops at links to absolute paths and changes permissions."""

    def __init__(self, path):
        self.path = path
        # Looking up where a folder really is takes longer than extracting a small
        # file, and most files are in the same folder as the one before
        self._isInside = functools.lru_cache(maxsize=1024)(self._checkFolder)

    def _checkFolder(self, name):
        """Returns True if the folder name is inside of path, or path itself"""
        try:
            self._filterFolder(name)
        except tarfile.FilterError:
            return False
        return True

    def _filterFolder(self, name):
        """Raises a tarfile.FilterError if the folder name is outside of path"""
        folder = tarfile.TarInfo(name or os.curdir)
        folder.type = tarfile.DIRTYPE
        tarfile.tar_filter(folder, self.path)

    def __call__(self, member):
        """Returns the member to extract. Raises a tarfile.FilterError if it would
        end up outside of path."""
        name = os.path.normpath(member.name.lstrip('/' + os.sep))
        if name != member.name:
            member = member.replace(name=name, deep=False)
        if member.issym() or member.islnk():
            # It may replace a link that is part of the path of a known folder
            self._isInside.cache_clear()
            if name in (os.curdir, os.pardir):
                # Would replace the folder itself
                raise tarfile.OutsideDestinationError(member, self.path)
        if member.issym():
            # This replaces a link from an earlier restore and doesn't follow it, so
            # only the folder that the link is in matters
            self._filterFolder(os.path.dirname(name))
        elif member.islnk():
            # Writing to a hard link changes the file it links to, so that file has
            # to be in the folder too. Only the "data" filter checks this.
            member = member.replace(linkname=os.path.normpath(member.linkname), deep=False)
            tarfile.data_filter(member, self.path)
        elif (name == os.pardir or os.path.islink(os.path.join(self.path, name))
              or not self._isInside(os.path.dirname(name))):
            # The folder it is in doesn't tell where it ends up, or is outside
            tarfile.tar_filter(member, self.path)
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
    def __init__(self, settings, logger=None):
        """Initializes a restore operation with a config.RestoreSettings. If no logger is specified, a new one
        will be created."""
        operations.Common.__init__(self, logger)
        self.logger.info(_('Starting restore operation'))
        self.options = settings
        self.hostFiles = hostfiles.HostFiles()

    def isListsFolder(self, path):
        """Returns True if the backup is restored to / and path is the folder there
        with the package lists and disk information. That is about the backup and
        never was a folder of this computer. Most users can't write to / either."""
        return os.path.basename(path) == LISTS_FOLDER and os.path.realpath(os.path.dirname(path)) == '/'

    def checkPath(self, path):
        """Called for each path before it is restored. Returns False to leave it
        out, and raises a HidingError if it can't be restored."""
        if self.isListsFolder(path):
            self.logger.info(_("Not restoring the folder `%s', because it is only for information. You can still open it in the backup.") % LISTS_FOLDER)
            return False
        self.hostFiles.checkWrite(path)
        self.setProgress(self.progress.status, path=path)
        return True

    def restoreArchive(self):
        """Restores the local archive Source to Destination. Raises a
        CopyTreeError if files were left out."""
        errors = []
        listsFolder = os.path.join(self.options.destination, LISTS_FOLDER)
        skipped = []
        extractionFilter = ExtractionFilter(self.options.destination)

        def cancelOrFilter(member, path):
            """Called for each member, before it is extracted"""
            self.ifCancel()
            member = extractionFilter(member)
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
            self.setProgress(RestoreStatus.RESTORING, path=target)
            return member
        with ArchiveFile.open(self.options.source, 'r') as archive:
            archive.extractall(self.options.destination, filter=cancelOrFilter)
        if errors:
            raise filecopy.CopyTreeError(errors)

    def logAttributeErrors(self, errors):
        """Logs a warning if permissions or dates could not be restored. errors
        is a list with one message for each file or folder."""
        if errors:
            # Not an error: some filesystems don't support it, and no data is missing
            self.logger.warning(_('Could not restore the permissions or date of %(count)i files or folders. The first one: %(error)s') % {
                'count': len(errors), 'error': errors[0]})

    def restoreFolder(self):
        """Restores the local folder Source to Destination"""
        attributeErrors = []
        skipped = []
        try:
            filecopy.copytree(self.options.source, self.options.destination, symlinks=True, attributeErrors=attributeErrors,
                              checkCancel=self.ifCancel, checkPath=self.checkPath, skipped=skipped)
        finally:
            self.logAttributeErrors(attributeErrors)
            self.logSkipped(skipped)

    def hostHasDestination(self):
        """Returns False if nothing that is restored to Destination would reach
        this computer, because the Flatpak has a folder of its own there. Logs an
        error in that case."""
        destination = self.options.destination
        try:
            if self.hostFiles.state(destination, followLinks=True) or self.hostFiles.hasSharedFolders(destination):
                return True
        except OSError as error:
            self.logger.error(str(error))
            return False
        self.logger.error(_("Can't restore to `%s', because the Flatpak has no access to that folder of your computer. Choose another one, such as a folder in your home folder.") % destination)
        return False

    @functools.cached_property
    def remoteSource(self):
        """The backup on the server, if it is on one"""
        return RemoteDestination(self.options, self.options.remoteSource)

    def disconnect(self):
        self.remoteSource.close()

    def run(self):
        """Restores a backup. If it is cancelled, what was restored until then
        stays."""
        wasErrors = False
        self.logger.info(diagnostics.runtime_summary())
        # It may be a file or a folder
        source = self.remoteSource
        if source.folder and self.testServer(source) is None:
            return Result.FAILED
        self.ifCancel()
        # We don't want to raise a hard error, that's already in the log.
        # So we settle for returning a failure.
        if not self.hostHasDestination():
            return Result.FAILED
        # don't need source type logic, /destination/ is always a folder
        if not self.prepareDestinationFolder(self.options.destination):
            return Result.FAILED
        self.logger.info(_('Restoring to: local folder on %s') % diagnostics.describe_filesystem(self.options.destination, self.environment))
        # Receive files from remote server
        if source.folder:
            self.logger.info(_('Receiving files from server'))
            self.setProgress(RestoreStatus.RECEIVING_FROM_REMOTE)
            try:
                # download file to location where we expect source to be
                with source.connect() as remote:
                    attributeErrors = []
                    skipped = []
                    sftp.receive(remote.sftpClient, remote.folder, self.options.destination, attributeErrors,
                                 checkCancel=self.ifCancel, checkPath=self.checkPath, skipped=skipped)
                    self.logAttributeErrors(attributeErrors)
                    self.logSkipped(skipped)
                    # This is used later to terminate the restore operation early
                    remoteSourceIsFolder = remote.isFolder()
                source.close()  # restoring an archive can take long
            except Exception as error:  # noqa: BLE001 - whatever it is, the restore failed
                self.logger.error(_('Could not receive file from server: %s') % error)
                wasErrors = True
            if wasErrors or remoteSourceIsFolder:
                # We are dealing with a remote folder - our job here is done
                # Either that or an error was encountered above
                self.logger.info(_('Finished restore operation'))
                return Result.FAILED if wasErrors else Result.SUCCESS
        self.setProgress(RestoreStatus.RESTORING)
        try:
            if self.options.sourceType == SourceType.SET:  # we don't know the type
                if os.path.isfile(self.options.source):
                    self.restoreArchive()
                elif os.path.isdir(self.options.source):  # we are dealing with rsync
                    self.restoreFolder()
                else:  # oops, something is up
                    self.logger.error(_('Source `%s\' is not a file or folder!') % self.options.source)
                    return Result.FAILED

            elif self.options.sourceType in (SourceType.LOCAL_ARCHIVE, SourceType.REMOTE_ARCHIVE):
                if os.path.isfile(self.options.source):
                    self.restoreArchive()
                else:  # oops, something is up
                    self.logger.error(_('Source `%s\' is not an archive!') % self.options.source)
                    return Result.FAILED
            else:  # folders
                if not os.path.isdir(self.options.source):
                    self.logger.error(_('Source `%s\' is not a folder') % self.options.source)
                    return Result.FAILED
                if not self.prepareDestinationFolder(self.options.destination):
                    return Result.FAILED
                self.restoreFolder()

            # Clean up transfered files from remote server
            if self.options.sourceType == SourceType.REMOTE_ARCHIVE or (self.options.sourceType == SourceType.SET and self.options.remoteSource):
                os.remove(self.options.source)

        except filecopy.CopyTreeError as error:
            # Names that aren't valid UTF-8 can't be written to the log as they are
            reasons = os.fsencode(str(error)).decode('utf-8', 'replace')
            self.logger.error(_('Some files or folders could not be restored:\n%s') % reasons)
            wasErrors = True
        except OperationCancelled:
            if self.options.remoteSource:
                # The archive that was downloaded
                try:
                    os.remove(self.options.source)
                except OSError as error:
                    self.logger.warning(_('Could not remove temporary file `%(a)s\': %(b)s') % {'a': self.options.source, 'b': error})
            raise
        except Exception:  # noqa: BLE001 - logged in full
            self.logger.error('Error(s) occurred while restoring certain files or folders.\nPlease check the traceback below to determine if any files are incomplete or missing.')
            import traceback
            (etype, value, tb) = sys.exc_info()
            tracebackText = ''.join(traceback.format_exception(etype, value, tb))
            self.logger.error(_('Traceback: %s') % tracebackText)
            wasErrors = True

        # All done!
        self.logger.info(_('Finished restore operation'))
        return Result.FAILED if wasErrors else Result.SUCCESS
