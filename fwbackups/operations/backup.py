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
This file contains the logic for the backup operation
"""
import dataclasses
import errno
import fcntl
import functools
import logging
import os
import re
import shlex
import shutil
import stat
import sys
import tempfile
import time
import traceback
from enum import Enum

import fwbackups
from fwbackups import (
    OperationCancelled,
    capabilities,
    config,
    diagnostics,
    diskinfo,
    hostfiles,
    operations,
    sftp,
    sshconfig,
)
from fwbackups.capabilities import Capability
from fwbackups.config import ARCHIVE_EXTENSIONS, Engine
from fwbackups.i18n import _
from fwbackups.operations import Result
from fwbackups.operations.destination import LocalDestination, fromOptions

from .. import const as constants


class BackupStatus(Enum):
    INITIALIZING = 0
    CLEANING_OLD = 1
    BACKING_UP = 2
    SENDING_TO_REMOTE = 3
    EXECING_USER_COMMAND = 4


# Never translate these: backups are found again by name, maybe in another language.
BACKUP_NAME = 'Backup'
ONETIME_NAME = 'OneTime'
# At the start of the name, so that these don't look like 'Backup-...' to anything
# that looks for finished backups.
INCOMPLETE_PREFIX = 'Incomplete-'  # still running, or cut off
PARTIAL_PREFIX = 'Partial-'  # ran to the end, but with errors
# The folder with the package lists and disk information, at the top of a backup.
# Everything else there is a file or folder of /, so this must not look like one.
LISTS_FOLDER = 'Disk and Package Information (fwbackups)'
# For large temporary files: unlike /tmp, it is normally on disk
LARGE_TEMP_FOLDER = '/var/tmp'
# All temporary files are in a folder with this name, so that backups can leave it
# out. The user ID is there because users share folders such as /var/tmp.
OWN_TEMP_NAME = 'com.diffingo.fwbackups-%i' % constants.UID

# Shared by all running one-time backups. The names of the locks of sets start
# with a dot, so this isn't one of them.
ONETIME_LOCK = constants.LOC / 'onetime.lock'

# How to call tar for each engine. Only without compression can it append (r) to an
# archive, and so add the paths one at a time.
TAR_MODES = {Engine.TAR: 'rf', Engine.TAR_GZ: 'cfz', Engine.TAR_BZ2: 'cfj'}

# Programs that compress on several CPU cores, and their option for the number of
# cores. An engine that is also in TAR_MODES can do without.
COMPRESSORS = {Engine.TAR_GZ: (Capability.PIGZ, '-p'), Engine.TAR_ZST: (Capability.ZSTD, '-T')}


class MissingProgramError(Exception):
    """The backup can't be made without a program that is not installed. The text
    says which one."""


def withoutBlankLines(excludes):
    """Returns the patterns in a list of excludes. Blank lines are left out: tar
    takes an empty pattern to match everything."""
    return [pattern for pattern in excludes if pattern.strip()]


def tarExcludes(patterns):
    """Returns the arguments that make tar leave out the same files as rsync does.
    In tar, `*' and `?' also match slashes, unless it is told not to. rsync has `**'
    for that. The option applies to the patterns after it. The tar of macOS lacks it."""
    arguments = []
    for pattern in patterns:
        if constants.DARWIN:
            arguments.append('--exclude=' + pattern)
            continue
        arguments += ['--wildcards-match-slash' if '**' in pattern else '--no-wildcards-match-slash', '--exclude=' + pattern]
    return arguments


def parseBackupName(name, setName, prefix=''):
    """Returns (date, engine) if name is a backup of the set setName with the
    given prefix, or None if it isn't"""
    # Match the date as well. Otherwise the set 'docs' would also claim the
    # backups of a set named 'docs-old'.
    match = re.fullmatch(r'%s%s-%s-(\d{4}-\d{2}-\d{2}_\d{2}-\d{2})(?:\.(%s))?' % (
        re.escape(prefix), BACKUP_NAME, re.escape(setName),
        '|'.join(re.escape(engine) for engine in Engine if engine.isArchive)), name)
    return (match.group(1), Engine(match.group(2)) if match.group(2) else Engine.RSYNC) if match else None


def listBackups(names, setName):
    """Returns the names that are finished backups of the set, newest first,
    as a list of (name, date, engine, partial)"""
    backups = []
    for name in names:
        for prefix in ['', PARTIAL_PREFIX]:
            parsed = parseBackupName(name, setName, prefix)
            if parsed:
                backups.append((name, *parsed, prefix == PARTIAL_PREFIX))
    return sorted(backups, key=lambda backup: (backup[1], not backup[3]), reverse=True)


def lockIfUnused(path):
    """Returns the lock file at path, opened and locked, or None if a running
    backup holds the lock or that can't be determined"""
    if fcntl is None:
        return None
    lockFile = None
    try:
        lockFile = open(path, 'w')
        fcntl.flock(lockFile, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return lockFile
    except OSError:  # includes BlockingIOError
        if lockFile is not None:
            lockFile.close()
        return None


def isOwnFolder(path):
    """Returns True if path is a folder that no other user could have put there,
    such as in /var/tmp, to read or replace what is written to it. Raises an
    OSError if it doesn't exist."""
    info = os.lstat(path)
    return stat.S_ISDIR(info.st_mode) and info.st_uid in (os.getuid(), 0)


def createOwnTempFolder(folder):
    """Creates the folder for the temporary files of fwbackups in folder, unless
    it exists. Returns its path. Raises an OSError if it can't be used."""
    path = os.path.join(folder, OWN_TEMP_NAME)
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        if not isOwnFolder(path):
            raise PermissionError(errno.EPERM, _('It is not a folder, or it belongs to another user'), path) from None
    return path


def removeLeftoverArchives(logger):
    """Removes the archives that backups to a server left in the temporary
    folder when they were cut off, for example by a crash. Leaves those of
    backups that are still running alone. Never raises an OSError."""
    # Backups that cron started may use another folder than this process, because
    # it depends on the environment
    folders = [BackupOperation(logger).getStagingFolder(), tempfile.gettempdir(), LARGE_TEMP_FOLDER]
    for folder in dict.fromkeys(os.path.join(folder, OWN_TEMP_NAME) for folder in folders):
        try:
            if not isOwnFolder(folder):
                continue
            names = os.listdir(folder)
        except FileNotFoundError:
            continue
        except OSError as error:
            logger.debug(_('Could not look for leftover archives in `%(folder)s\': %(error)s') % {'folder': folder, 'error': error})
            continue
        _removeLeftovers(logger, folder, names)


def _removeLeftovers(logger, folder, names):
    """Does the work of removeLeftoverArchives() for one folder"""
    for name in sorted(names):
        match = re.fullmatch(r'%s%s-(.+)-\d{4}-\d{2}-\d{2}_\d{2}-\d{2}(?:%s)' % (
            INCOMPLETE_PREFIX, BACKUP_NAME, '|'.join(re.escape(extension) for extension in ARCHIVE_EXTENSIONS)), name)
        if not match:
            continue
        lockPaths = [constants.LOC / ('.%s.lock' % match.group(1))]
        if match.group(1) == ONETIME_NAME:  # may also be the name of a set
            lockPaths.append(ONETIME_LOCK)
        path = os.path.join(folder, name)
        locks = []
        try:
            info = os.lstat(path)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != constants.UID:
                continue
            for lockPath in lockPaths:
                locks.append(lockIfUnused(lockPath))
            if None in locks:
                continue
            os.remove(path)
            logger.info(_('Removed `%(path)s\' (%(size)s), left behind by a backup that was interrupted') % {
                'path': path, 'size': diagnostics.format_size(info.st_size)})
        except OSError as error:
            logger.warning(_('Could not remove `%(path)s\', left behind by a backup that was interrupted: %(error)s') % {
                'path': path, 'error': error})
        finally:
            for lockFile in locks:
                if lockFile is not None:
                    lockFile.close()


class BackupOperation(operations.Common):
    """A parent class for all backups operations.

    self.dest is the backup's final name. Until the backup has run to the end
    it is written to self.workDest instead, so that a backup which was cut off
    (cancelled, killed, power loss) can't be mistaken for a finished one. If it
    finishes with errors, self.dest changes to the name of a partial backup."""

    def __init__(self, logger=None):
        """Initalizes the class. If no logger is specified, a new one will be
        created."""
        operations.Common.__init__(self, logger)
        # Set if the backup was cut off without anyone asking to cancel it
        self.interrupted = False
        self.hostFiles = hostfiles.HostFiles()
        # True while there may be an incomplete backup to clean up
        self.incompleteExists = False
        self.lockFile = None
        # The path to back up for the package lists and disk information, if there
        # are any. What is before the `/./' is a temporary folder.
        self.listsPath = None

    def incompletePath(self, path):
        """Returns the path to use for the backup 'path' until it is finished"""
        folder, name = os.path.split(path)
        return os.path.join(folder, INCOMPLETE_PREFIX + name)

    def setName(self, name, date):
        """Decides what the backup is called, now and once it is finished"""
        self.dest = os.path.join(self.options.destination, '%s-%s-%s' % (BACKUP_NAME, name, date))
        if self.options.engine.isArchive:  # then it is a file, not a folder
            self.dest += '.' + self.options.engine
        self.workDest = self.incompletePath(self.dest)

    def releaseLock(self):
        """Undoes acquireLock()"""
        if self.lockFile is not None:
            self.lockFile.close()
            self.lockFile = None

    @functools.cached_property
    def destination(self):
        """Where the backup is kept in the end. All steps share its connection."""
        return fromOptions(self.options, self.removePath)

    def disconnect(self):
        self.destination.close()

    def createPrivateLocal(self):
        """Creates an empty file or folder for the backup on this computer that
        only its owner can access. tar and rsync write to it and leave its
        permissions alone. Returns False if there was nothing to create."""
        try:
            if self.options.engine == Engine.RSYNC:
                os.mkdir(self.workDest, 0o700)
            else:
                os.close(os.open(self.workDest, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        except OSError:
            # It exists, or can't be created: then tar or rsync says why
            return False
        return True

    def removeIfEmpty(self):
        """Removes the archive or folder of the backup on this computer, but
        only if there is nothing in it"""
        try:
            if self.options.engine == Engine.RSYNC:
                os.rmdir(self.workDest)
            elif os.path.getsize(self.workDest) == 0:
                os.remove(self.workDest)
        except OSError:  # rmdir() refuses to remove a folder that isn't empty
            pass

    def hostFindsBackup(self):
        """Returns False if tar and rsync can't write to the file or folder of
        the backup on this computer. In the Flatpak they run on the host, where
        a folder such as /tmp isn't the same one: they would report success, but
        leave the backup here empty. Logs an error in that case."""
        if not constants.IS_FLATPAK or not os.path.exists(self.workDest):
            return True  # if it doesn't exist, tar or rsync says why
        if fwbackups.execute(['test', '-e', self.workDest])[0] == constants.EXIT_STATUS_OK:
            return True
        folder = os.path.dirname(self.workDest)
        if self.usesStagingFolder():
            folder = self.getStagingFolder()
            message = _("The temporary folder `%s' can't be used, because it is only visible inside the Flatpak. Choose another one in the preferences, such as a folder in your home folder.")
        else:
            message = _("The destination `%s' can't be used, because it is only visible inside the Flatpak. Choose another one, such as a folder in your home folder.")
        self.logger.error(message % folder)
        return False

    def createPrivateRemote(self, create, sftpClient, path):
        """Creates the backup path on the server with create, one of the
        sftp.createPrivate functions, before there is any data in it. Not every
        server supports permissions, so failing to is only a warning. If path
        can't be created at all, the upload fails with an error of its own."""
        try:
            create(sftpClient, path)
        except OSError as error:
            self.logger.warning(_('Could not restrict the permissions of `%(a)s\' on the server, so other users there may be able to read the backup: %(b)s') % {'a': path, 'b': error})

    def checkInterrupted(self, status):
        """Takes note if a subprocess exit status means that it was stopped
        from the outside. Unlike with other errors, the rest is missing."""
        # Negative: killed directly. 128 + signal: reported by a shell or by
        # flatpak-spawn. rsync catches signals and exits with 19 or 20.
        if status < 0 or 128 < status <= 192 or \
                (self.options.engine == Engine.RSYNC and status in (19, 20)):
            self.interrupted = True

    def finishBackup(self, retval):
        """Gives a backup that ran to the end its final name. retval is True
        if there were no errors. Returns the Result."""
        if self.interrupted:
            self.logger.error(_('The backup was interrupted before it finished.'))
            self.discardIncomplete()
            return Result.FAILED
        # It is complete from here on: don't delete it if the renaming fails
        self.incompleteExists = False
        if not retval:
            folder, name = os.path.split(self.dest)
            self.dest = os.path.join(folder, PARTIAL_PREFIX + name)
        result = Result.SUCCESS if retval else Result.PARTIAL
        name, workName = os.path.basename(self.dest), os.path.basename(self.workDest)
        if workName == name:  # updated in place
            return result
        destination = self.destination
        dest = destination.path(name)
        with destination.connect() as folder:
            found = folder.exists(workName)
            if found:
                if not destination.remote and os.path.isfile(self.workDest):
                    try:
                        self.syncFile(self.workDest)
                    except OSError as error:
                        self.logger.error(_('Could not sync `%(a)s\' to disk: %(b)s') % {'a': self.workDest, 'b': error})
                        return Result.FAILED
                if folder.exists(name):
                    self.logger.warning(_('`%s\' exists and will be overwritten.') % dest)
                folder.replace(workName, name)
        if not found:
            self.logger.error(_('No backup was created at `%s\'.') % dest)
            return Result.FAILED
        if not retval:
            self.logger.warning(_('The backup finished with errors. It was saved as partial backup `%s\'.') % dest)
        return result

    def syncFile(self, path):
        """Writes a file's data to disk, so that a power loss can't leave an
        empty file under the name of a finished backup"""
        with open(path, 'rb+') as fh:
            try:
                os.fsync(fh.fileno())
            except OSError as error:
                # Some filesystems lack fsync. Other errors can be delayed writes.
                if error.errno not in (errno.EINVAL, errno.ENOTSUP, errno.ENOSYS):
                    raise
                self.logger.debug(_('Could not sync `%(a)s\' to disk: %(b)s') % {'a': path, 'b': error})

    def discardIncomplete(self):
        """Deletes what a cancelled or interrupted backup has written so far.
        Never raises: the next backup of the set cleans up what is left."""
        if not self.incompleteExists:
            return
        self.incompleteExists = False
        try:
            # A local backup, or an archive that was going to be uploaded
            if os.path.exists(self.workDest):
                self.logger.debug(_('Removing incomplete backup `%s\'') % self.workDest)
                self.removePath(self.workDest)
            destination = self.destination
            if destination.remote:
                name = os.path.basename(self.workDest)
                with destination.connect(timeout=30) as folder:
                    if folder.exists(name):
                        self.logger.debug(_('Removing incomplete backup `%s\'') % destination.path(name))
                        folder.remove(name)
        except Exception as error:  # noqa: BLE001 - the backup has already failed
            self.logger.warning(_('Could not remove the incomplete backup: %s') % error)

    def logDiagnostics(self, trigger):
        """Logs the environment this backup runs in. See fwbackups.diagnostics:
        none of this can fail the backup, and none of it includes paths."""
        try:
            remote = self.destination.remote
            self.logger.info(diagnostics.runtime_summary())
            self.logger.info(diagnostics.run_context(trigger))
            # The rsync engine uploads over SFTP itself when the destination is remote
            engine = None if (remote and self.options.engine == Engine.RSYNC) else self.options.engine
            tools = diagnostics.tool_versions(engine, self.environment, remote=remote)
            if tools:
                self.logger.info(tools)
        except Exception as error:  # noqa: BLE001 - diagnostics must not fail the backup
            self.logger.debug(_('Could not collect environment diagnostics: %s') % error)
        try:
            options = self.options
            summary = ['engine=%s' % options.engine, 'destinationType=%s' % options.destinationType]
            # The others can be private
            summary += ['%s=%s' % (field.name, getattr(options, field.name)) for field in dataclasses.fields(options) if field.type in (bool, int)]
            summary.append('paths=%i' % len(self.paths))
            summary.append('excludes=%i' % len(withoutBlankLines(options.excludes)))
            if isinstance(options, config.SetOptions):
                summary.append('commandBefore=%s' % bool(options.commandBefore))
                summary.append('commandAfter=%s' % bool(options.commandAfter))
            self.logger.debug(_('Set options: %s') % ', '.join(summary))
        except Exception as error:  # noqa: BLE001 - diagnostics must not fail the backup
            self.logger.debug(_('Could not summarize the set options: %s') % error)

    def usesStagingFolder(self):
        """Returns True if the backup is first written to a local temporary
        folder and then uploaded (archives sent to a remote host)"""
        return self.destination.remote and self.options.engine.isArchive

    def getStagingFolder(self):
        """Returns the local temporary folder where archives are built before
        they are uploaded to a remote host. They are in OWN_TEMP_NAME in there."""
        preferences, _error = config.readPreferences()  # the log has the error already
        folder = preferences.tempDir
        if folder:
            return folder
        folder = tempfile.gettempdir()
        # /tmp is often small and in memory, and /var/tmp is meant for large files.
        # Python looks at these variables too, so /tmp may be what the user asked for.
        chosen = folder in [os.path.abspath(os.environ[name]) for name in ('TMPDIR', 'TEMP', 'TMP') if os.environ.get(name)]
        # Inside Flatpak, /var/tmp isn't the one of the host, where tar runs
        if folder == '/tmp' and not chosen and not constants.IS_FLATPAK and \
                os.path.isdir(LARGE_TEMP_FOLDER) and os.access(LARGE_TEMP_FOLDER, os.R_OK | os.W_OK | os.X_OK):
            return LARGE_TEMP_FOLDER
        return folder

    def ownTempPatterns(self):
        """Returns patterns to exclude the folders with temporary files of fwbackups:
        those of this backup, and of others that run at the same time"""
        folders = set()
        for tempFolder in {self.getStagingFolder(), tempfile.gettempdir()}:
            folder = os.path.join(os.path.abspath(tempFolder), OWN_TEMP_NAME)
            folders.add(folder)
            # The set may reach it by another path, such as /home if that is a link to
            # /var/home. tar and rsync compare the path as it is in the set.
            realFolder = os.path.realpath(folder)
            for path in self.paths:
                realPath = os.path.realpath(path)
                if os.path.commonpath([realPath, realFolder]) == realPath:
                    folders.add(os.path.normpath(os.path.join(path, os.path.relpath(realFolder, realPath))))
        # For rsync, a backslash only escapes if there is a wildcard in the pattern
        return [re.sub(r'[\\*?\[]', r'\\\g<0>', folder)
                if self.options.engine != Engine.RSYNC or re.search(r'[*?\[]', folder) else folder
                for folder in sorted(folders)]

    def logDestinationDiagnostics(self):
        """Logs the filesystem type and free space of where the backup will be
        written to. Never fails the backup."""
        try:
            if not self.destination.remote:
                self.logger.info(_('Destination: local folder on %s') % diagnostics.describe_filesystem(self.options.destination, self.environment))
                return
            if self.usesStagingFolder():
                # The whole archive is written here first, so it needs the room
                self.logger.info(_('Staging folder: local folder on %s') % diagnostics.describe_filesystem(self.getStagingFolder(), self.environment))
            with self.destination.connect(timeout=30) as folder:
                session = diagnostics.describe_ssh_session(folder.client)
                if session:
                    self.logger.debug(session)
                description = diagnostics.describe_remote_filesystem(folder.client, folder.folder)
                if description:
                    self.logger.info(_('Destination: remote folder (SSH) on %s') % description)
                else:
                    self.logger.info(_('Destination: remote folder (SSH); the server did not report its filesystem or free space'))
        except Exception as error:  # noqa: BLE001 - diagnostics must not fail the backup
            self.logger.debug(_('Could not collect destination diagnostics: %s') % error)

    def logSummary(self, startTime):
        """Logs how long the backup took and, where it is cheap to tell, how
        large it is and how much space is left. Never fails the backup."""
        try:
            parts = [_('Backup took %s') % diagnostics.format_duration(time.time() - startTime)]
            if not self.destination.remote:
                # Only archives: sizing a folder means walking all of it
                if self.options.engine.isArchive and os.path.isfile(self.dest):
                    parts.append(_('archive size %s') % diagnostics.format_size(os.path.getsize(self.dest)))
                free = diagnostics.free_space(self.options.destination, self.environment)
                if free:
                    parts.append(_('%s free at the destination') % free)
            self.logger.info('; '.join(parts))
        except Exception as error:  # noqa: BLE001 - diagnostics must not fail the backup
            self.logger.debug(_('Could not summarize the backup: %s') % error)

    def checkPaths(self, paths):
        """Logs an error for each path that is missing or cannot be read.
        Returns True if all paths can be read. The backup still runs for the
        remaining paths, but must then be reported as failed."""
        if constants.IS_FLATPAK:
            # Not the same as what can be read in here. tar and rsync run on the host.
            readable = hostfiles.readableOnHost(paths)
        else:
            readable = [os.access(path, os.R_OK) for path in paths]
        # Some backups also need fwbackups itself to look inside of the folders
        looksInside = not self.options.recursive if self.options.engine != Engine.RSYNC else self.destination.remote
        allReadable = True
        for path, isReadable in zip(paths, readable):
            if not isReadable:
                allReadable = False
                self.logger.error(_("Path `%s' is missing or cannot be read. The backup will be incomplete.") % path)
            elif looksInside and self.hostFiles.find(path) is None:
                allReadable = False
                self.logger.error(_("The Flatpak has no access to path `%s' of your computer. The backup will be incomplete.") % path)
        return allReadable

    def checkUpload(self, path):
        """Raises an error if the Flatpak can't access path, which is in a folder
        that is uploaded. Returns False if it can be left out without an error."""
        try:
            self.hostFiles.checkRead(path, self.options.followLinks)
        except hostfiles.HidingError:
            if not self.hostFiles.isInstalledApps(path):
                raise
            self.logger.info(_("Left out `%s', because it only has installed Flatpak apps and the Flatpak has no access to it.") % path)
            return False
        # Without the folder where the Flatpak sees files of the host
        self.setProgress(BackupStatus.BACKING_UP, path=path.removeprefix(hostfiles.HOST_FOLDER))
        return True

    def runListCommand(self, command, stdoutfd):
        """Runs a shell command that prints a list. Returns its exit status, or
        None if it could not be started, and what it printed as errors."""
        try:
            sub = fwbackups.executeSub(command, env=self.environment, shell=True, stdoutfd=stdoutfd, text=False)
        except OSError as error:
            return None, str(error)
        errors = sub.communicate()[1]
        return sub.returncode, errors.decode('utf-8', errors='replace').strip()

    def createListsFolder(self):
        """Creates the temporary folder for the package lists and disk information,
        unless it exists. Returns its path."""
        if self.listsPath is None:
            path = os.path.join(tempfile.mkdtemp(prefix='lists-', dir=createOwnTempFolder(tempfile.gettempdir())), os.curdir, LISTS_FOLDER)
            self.listsPath = path  # also remove the parent if mkdir fails
            os.mkdir(path, 0o700)
        return self.listsPath

    def createPkgLists(self):
        """Create the pkg lists in tempdir. A list that could not be made has the
        reason in it. Returns their paths."""
        pkgListFiles = []
        try:
            self.writePkgLists(pkgListFiles)
        except OSError as error:  # such as a full disk: the backup can do without
            self.logger.warning(_('Could not save the package list, so the backup may not have all of it: %s') % error)
        return pkgListFiles

    def writePkgLists(self, pkgListFiles):
        """Writes at least one file, and adds the paths to pkgListFiles"""
        tools = [(Capability.RPM, 'rpm', 'rpm -qa'),
                 (Capability.PACMAN, 'Pacman', 'pacman -Qq'),
                 (Capability.DPKG, 'dpkg', 'dpkg -l')]
        problems = []
        listed = False

        def create(name):
            path = os.path.join(self.createListsFolder(), name)
            fh = open(path, 'w', encoding='utf-8', opener=lambda path, flags: os.open(path, flags, 0o600))
            pkgListFiles.append(path)
            return path, fh

        def addProblem(fh, tool, reason):
            fh.write(_('fwbackups could not get this information from %s:') % tool + '\n\n' + reason + '\n')
            problems.append('%s: %s' % (tool, reason.splitlines()[0]))

        notFound = _('No supported package manager was found.')
        try:
            available = capabilities.detect(self.environment)
        except capabilities.DetectionError as error:  # such as why the host can't be reached
            available = set()
            notFound = str(error)
        for tool, name, command in tools:
            if tool not in available:
                continue
            path, fh = create('%s - Package list.txt' % name)
            with fh:
                status, errors = self.runListCommand(command, fh)
                size = os.path.getsize(path)
                if status == 0 and size:
                    listed = True
                    continue
                if size:  # keep what it did print
                    fh.write('\n')
                addProblem(fh, tool, errors or _('It printed no packages (exit status %s).') % status)
        if not pkgListFiles:
            with create('Package list.txt')[1] as fh:
                addProblem(fh, ', '.join(tool for tool, _name, _command in tools), notFound)
        for problem in problems:
            # Another package manager may be installed without being used for the system
            self.logger.log(logging.INFO if listed else logging.WARNING, _('Could not get the package list. The file in the backup has the reason: %s') % problem)

    def createDiskInfo(self):
        """Save the disk layout to files in a folder in tempdir. Returns their paths."""
        try:
            paths, problems, saved = diskinfo.save(self.createListsFolder(), self.environment)
        except OSError as error:  # such as a full disk: the backup can do without
            paths, problems, saved = [], [str(error)], False
        if not saved:
            self.logger.warning(_('Could not get the disk information, so the backup does not have it: %s') % '; '.join(problems))
        elif problems:
            self.logger.info(_('The backup does not have all disk information: %s') % '; '.join(problems))
        return paths

    def compressor(self):
        """Returns the command that tar has to run to compress the archive, or None if
        tar can do it as in TAR_MODES. Raises a MissingProgramError if it can't."""
        if self.options.engine not in COMPRESSORS:
            return None
        program, coresOption = COMPRESSORS[self.options.engine]
        optional = self.options.engine in TAR_MODES
        # Leave a core for everything else that the user is doing
        cores = max((os.process_cpu_count() or 1) - 1, 1)
        if cores == 1 and optional:
            return None  # not faster than what tar uses by itself
        try:
            if program in capabilities.detect(self.environment):
                problem = None
            else:
                problem = _('%s is not installed on this computer.') % program
        except capabilities.DetectionError as error:
            problem = _('Could not check if %(program)s is installed: %(error)s') % {'program': program, 'error': error}
        if problem:
            if not optional:
                raise MissingProgramError(problem)
            self.logger.debug(problem)
            return None
        self.logger.info(_('Compressing with %(program)s, CPU cores used at most: %(count)i') % {'program': program, 'count': cores})
        return '%s %s%i' % (program, coresOption, cores)

    def parseCommand(self):
        """Returns the command for the engine and options of this backup, as a
        list of arguments. The paths to back up still have to be added."""
        if self.destination.remote:
            self.workDest = os.path.join(self.getStagingFolder(), OWN_TEMP_NAME, os.path.basename(self.incompletePath(self.dest)))
        if self.options.engine == Engine.RSYNC:
            # Always with -r: without it, rsync skips folders altogether. If
            # subfolders are not wanted, backupPaths() excludes them.
            command = ['rsync', '-r', '-g', '-o', '-p', '-t', '-R']
            if self.options.incremental:
                command += ['-u', '--del']
            if not self.options.backupHidden:
                command.append('--exclude=.*')
            if self.options.singleFilesystem:
                command.append('--one-file-system')
            if self.options.sparse:
                command.append('-S')
            if self.options.followLinks:
                command.append('-L')
            else:
                command.append('-l')
            for pattern in self.ownTempPatterns():
                # Unlike --exclude, this lets --del remove what an earlier version copied
                command.append('--filter=hide ' + pattern)
            command += ['--exclude=' + pattern for pattern in withoutBlankLines(self.options.excludes)]
        else:
            compressor = self.compressor()
            if compressor:
                command = ['tar', 'cf', self.workDest, '--use-compress-program=' + compressor]
            else:
                command = ['tar', TAR_MODES[self.options.engine], self.workDest]
            if not self.options.recursive:
                command.append('--no-recursion')
            if not self.options.backupHidden:
                command.append('--exclude=.*')
            if self.options.sparse:
                command.append('-S')
            if self.options.followLinks:
                command.append('-h')
            if self.options.singleFilesystem:
                if constants.DARWIN:
                    self.logger.error(_('Do not cross filesystem boundaries was enabled, but MacOS tar does not support this. Disable this option in your backup configuration and try again.'))
                    raise ValueError
                command.append('--one-file-system')
            command += ['--exclude=' + pattern for pattern in self.ownTempPatterns()]
            command += tarExcludes(withoutBlankLines(self.options.excludes))
        return command

    def deleteListFiles(self, pkgListfiles):
        """Delete the list files in the tempdir"""
        for file in pkgListfiles:
            try:
                os.remove(file)
            except OSError as error:  # no reason to give up a finished backup
                self.logger.warning(_('Could not remove temporary file `%(a)s\': %(b)s') % {'a': file, 'b': error})
        if self.listsPath:
            shutil.rmtree(self.listsPath.split('/./')[0], ignore_errors=True)

    def checkRemoteServer(self):
        """Checks if the server can be reached and has the destination folder"""
        isFolder = self.testServer(self.destination)
        if isFolder is False:
            self.logger.error(_('Connecting succeeded, but the SFTP destination path "%s" is not a folder.') % self.options.remoteFolder)
        return bool(isFolder)

    def pathsToArchive(self, paths):
        """Returns the paths to archive and whether all folders could be read. If subfolders are not
        included, tar doesn't look inside folders at all. So each folder is
        followed by what is directly in it, other than its subfolders."""
        if self.options.recursive:
            return paths, True
        readable = True
        followLinks = bool(self.options.followLinks)
        result = []
        for path in paths:
            result.append(path)
            place = self.hostFiles.find(path)
            if place is None:
                readable = False
                self.logger.error(_("Path `%s' is missing or cannot be read. The backup will be incomplete.") % path)
            elif os.path.isdir(place) and (followLinks or not os.path.islink(place)):
                try:
                    with os.scandir(place) as entries:
                        result += sorted(os.path.join(path, entry.name) for entry in entries if not entry.is_dir(follow_symlinks=followLinks))
                except OSError as error:
                    readable = False
                    self.logger.error(_("Could not list `%(path)s': %(error)s") % {'path': path, 'error': error})
        return result, readable

    def tarArguments(self, paths):
        """Returns the arguments that make tar add the paths, and the text to
        send to its stdin (or None), and whether all folders could be read"""
        lists = []
        if self.listsPath in paths:
            paths = [path for path in paths if path != self.listsPath]
            # At the top of the archive, not under the path of the temporary folder.
            # -C has no effect on the other paths, because they are absolute.
            lists = ['-C', self.listsPath.split('/./')[0]]
            lists += [os.path.join(LISTS_FOLDER, name) for name in sorted(os.listdir(self.listsPath))]
            if not paths:
                return lists, None, True
        if self.options.recursive:
            return [*paths, *lists], None, True
        files, readable = self.pathsToArchive(paths)
        # The files in a folder may not all fit on a command line
        return ['--null', '-T', '-', *lists], '\0'.join(files), readable

    def runCommand(self, command, **kwargs):
        """Runs a command and waits for it to finish, while letting it be
        cancelled. Returns its exit status and what it printed to stderr. See
        fwbackups.executeSub() for the command and the other arguments."""
        sub = fwbackups.executeSub(command, env=self.environment, text=False, **kwargs)
        self.pids.append(sub.pid)
        self.logger.debug(_('Starting subprocess with PID %s') % sub.pid)
        errors = b''
        stderr = sub.stderr.fileno()
        # Don't wait for the end of stderr: something that the command left
        # running in the background can keep it open
        os.set_blocking(stderr, False)
        while True:
            finished = sub.poll() is not None
            try:
                while data := os.read(stderr, 65536):
                    errors += data
            except BlockingIOError:  # nothing more for now
                pass
            if finished:
                break
            time.sleep(0.01)
        self.pids.remove(sub.pid)
        sub.stderr.close()
        self.logger.debug(_('Subprocess with PID %(a)s exited with status %(b)s') % {'a': sub.pid, 'b': sub.returncode})
        # It can have file names in it that aren't valid text
        return sub.returncode, errors.decode('utf-8', 'replace')

    def runBackupCommand(self, command, path, stdin=None):
        """Runs a backup command, a list of arguments, see runCommand(). Logs
        its exit status and anything it printed to stderr. Returns True if it
        exited successfully. The text in stdin, if any, is sent to the command."""
        command = ['nice', '-n', str(self.options.nice), *command]
        self.logger.debug(_('Running command: %s') % shlex.join(command))
        # The command shares the lock of the set: if fwbackups is killed, it keeps
        # writing, and no other backup of the set may start until it has ended.
        locks = (self.lockFile.fileno(),) if self.lockFile else ()
        with tempfile.TemporaryFile() as stdinFile:
            # Not a pipe: writing to one waits until the command reads it
            stdinFile.write(os.fsencode(stdin or ''))
            stdinFile.seek(0)
            retval, errors = self.runCommand(command, pass_fds=locks, stdinfd=stdinFile)
        self.commandStatuses.append(retval)
        # Backup paths are absolute, so tar says "Removing leading `/' from member
        # names" for every archive. It tells us nothing, so leave it out.
        output = ''.join(line for line in errors.splitlines(True) if 'Removing leading' not in line).strip()
        if retval != constants.EXIT_STATUS_OK:
            self.checkInterrupted(retval)
            self.logger.error('An error occurred while backing up path \'%s\'.\nPlease check the error output below to determine if any files are incomplete or missing.' % str(path))
            self.logger.error(_('Process exited with status %(a)s. Errors: %(b)s') % {'a': str(retval), 'b': output})
            return False
        if output:
            # e.g. tar: "file changed as we read it", "socket ignored"
            self.logger.info(_('The backup command succeeded, but printed these messages:\n%s') % output)
        return True

    def logCommandStatuses(self):
        """Logs the exit statuses of the backup commands that ran, in one line"""
        if not self.commandStatuses:
            return
        counts = {}
        for status in self.commandStatuses:
            counts[status] = counts.get(status, 0) + 1
        summary = ', '.join(_('%(status)s (%(count)i times)') % {'status': status, 'count': count} if count > 1 else str(status)
                            for status, count in sorted(counts.items(), key=lambda item: str(item[0])))
        tool = 'rsync' if self.options.engine == Engine.RSYNC else 'tar'
        self.logger.info(_('Exit status of %(tool)s: %(statuses)s') % {'tool': tool, 'statuses': summary})

    def startPath(self, number, total, path, shownPath=None):
        """Says which path is backed up now. shownPath is for the window, if each file
        in there is reported too."""
        self.setProgress(BackupStatus.BACKING_UP, current=number, total=total, path=shownPath)
        self.logger.debug(_('Backing up path %(a)i/%(b)i: %(c)s') % {'a': number, 'b': total, 'c': path})

    def uploadPaths(self, paths):
        """Copies the paths to a folder on the server, like rsync does to a local one.
        Returns False if some files are missing there."""
        wasAnError = False
        with self.destination.connect() as folder:
            sftpClient = folder.sftpClient
            self.logger.debug(_('Connected to SFTP server {RemoteHost}; backing up paths directly to remote host.').format(RemoteHost=self.options.remoteHost))
            uploaded = {}
            skipped = []
            remoteDest = folder.path(os.path.basename(self.workDest))
            excludes = self.ownTempPatterns() + withoutBlankLines(self.options.excludes)
            attributes = sftp.AttributeCopier(sftpClient)
            self.createPrivateRemote(sftp.createPrivateFolder, sftpClient, remoteDest)
            for number, path in enumerate(paths, 1):
                if self.toCancel:
                    # Check if we need to cancel in between paths
                    # If so, break and close the SFTP session
                    # Immediately after, self.ifCancel() is run.
                    break
                self.startPath(number, len(paths), path, None if path == self.listsPath else path)
                if path == self.listsPath:
                    try:
                        sftp.put(sftpClient, os.path.normpath(path), remoteDest, excludes=excludes, stats=uploaded,
                                 attributes=attributes, localRoot=os.path.normpath(path.split('/./')[0]),
                                 update=self.options.incremental)
                    except OSError as error:
                        wasAnError = True
                        self.logger.error(_("Could not upload all of path `%(a)s' to the server:\n%(b)s") % {'a': path, 'b': error})
                    continue
                place = self.hostFiles.find(path)
                if place is None:
                    if not self.hostFiles.hasSharedFolders(path):
                        wasAnError = True
                        self.logger.error(_("Path `%s' is missing or cannot be read. The backup will be incomplete.") % path)
                        continue
                    place = path  # such as /, where some folders can be accessed
                localRoot = '' if place == path else hostfiles.HOST_FOLDER
                try:
                    if os.path.islink(place):
                        self.hostFiles.checkRead(place, self.options.followLinks)
                    sent = sftp.put(sftpClient, place, os.path.normpath(remoteDest + os.sep + os.path.dirname(path)),
                                    symlinks=not self.options.followLinks, excludes=excludes, stats=uploaded,
                                    hidden=self.options.backupHidden, recursive=self.options.recursive, attributes=attributes,
                                    singleFilesystem=self.options.singleFilesystem,
                                    localRoot=localRoot, checkPath=self.checkUpload, skipped=skipped,
                                    update=self.options.incremental)
                    if not sent:
                        raise OSError(_('It is not a file or folder, or the folder for it could not be created on the server.'))
                except OSError as error:
                    # Carry on with the other paths, but the backup is incomplete
                    wasAnError = True
                    self.logger.error(_("Could not upload all of path `%(a)s' to the server:\n%(b)s") % {'a': path, 'b': error})
                if os.path.exists(place):
                    attributes.addParents(path, remoteDest, localRoot)
            if not self.toCancel:
                attributes.finish(remoteDest)
                # Raises an error if files are missing because the connection
                # was lost: then the backup was cut off, not finished with errors
                sftpClient.stat(folder.folder)
            if attributes.errors:
                # Not an error: some servers don't support it, and no data is missing
                self.logger.warning(_('Could not keep the permissions or date of %(count)i files or folders on the server. The first one: %(error)s') % {
                    'count': len(attributes.errors), 'error': attributes.errors[0]})
            # Without the folder where the Flatpak sees files of the host
            self.logSkipped([path.removeprefix(hostfiles.HOST_FOLDER) for path in skipped])
            if self.options.incremental:
                self.logger.info(_('%i files were on the server already and have not changed') % uploaded.get('unchanged', 0))
            self.logger.info(_('Uploaded %(files)i files to the server: %(local)s sent, %(remote)s received') % {
                'files': uploaded.get('files', 0),
                'local': diagnostics.format_size(uploaded.get('localBytes', 0)),
                'remote': diagnostics.format_size(uploaded.get('remoteBytes', 0))})
        return not wasAnError

    def uploadArchive(self):
        """Moves the archive to the server. Returns False if that failed."""
        with self.destination.connect() as folder:
            try:
                uploaded = {}
                self.createPrivateRemote(sftp.createPrivateFile, folder.sftpClient, folder.path(os.path.basename(self.workDest)))
                if not sftp.put(folder.sftpClient, self.workDest, folder.folder, stats=uploaded):
                    raise OSError(_('The destination folder on the server could not be used.'))
                self.logger.info(_('Uploaded the archive to the server: %(local)s sent, %(remote)s received') % {
                    'local': diagnostics.format_size(uploaded.get('localBytes', 0)),
                    'remote': diagnostics.format_size(uploaded.get('remoteBytes', 0))})
                os.remove(self.workDest)
            except Exception as error:  # noqa: BLE001 - whatever it is, the upload failed
                self.interrupted = True  # the uploaded file is cut off
                self.destination.close()  # it may be why this failed
                self.logger.error(_('Could not upload the archive to the server: %s') % error)
                self.logger.debug(''.join(traceback.format_exception(error)))
                return False
        return True

    def backupPaths(self, paths, command):
        """Does the actual copying dirty work"""
        if len(paths) == 0:
            return True
        self.incompleteExists = self.workDest != self.dest
        wasAnError = False
        self.commandStatuses = []
        if self.usesStagingFolder():
            try:
                createOwnTempFolder(self.getStagingFolder())
            except OSError as error:
                self.logger.error(_("The temporary folder `%(folder)s' can't be used: %(error)s") % {'folder': self.getStagingFolder(), 'error': error})
                return False
        # An rsync backup to a server doesn't write anything on this computer
        created = (self.options.engine != Engine.RSYNC or not self.destination.remote) and \
            self.createPrivateLocal()
        if not self.hostFindsBackup():
            if created:
                self.removeIfEmpty()
            return False
        if self.options.engine.isArchive:
            if self.options.engine == Engine.TAR:
                groups = [[path] for path in paths]
            else:
                self.logger.info(_('Using %s: Must backup all paths at once - Progress notification will be disabled.') % self.options.engine)
                groups = [paths]
            for number, group in enumerate(groups, 1):
                self.ifCancel()
                path = ' '.join(group)
                self.startPath(number, len(groups), path)
                arguments, stdin, readable = self.tarArguments(group)
                if not readable:
                    wasAnError = True
                if not self.runBackupCommand(command + arguments, path, stdin):
                    wasAnError = True
        else:
            # in this case, self.{folderdest,dest} both need to be created
            if self.destination.remote:
                if not self.uploadPaths(paths):
                    wasAnError = True
            else:  # destination is local
                for number, path in enumerate(paths, 1):
                    self.ifCancel()
                    self.startPath(number, len(paths), path)
                    pathCommand = list(command)
                    if not self.options.recursive:
                        # With -R, rsync leaves out what is before a `/./' in the path
                        folder = os.path.normpath('/' + path.split('/./', 1)[-1].lstrip('/')).rstrip('/')
                        # Escape wildcards in the path; only the last * is one
                        folder = re.sub(r'[\\*?\[]', r'\\\g<0>', folder)
                        pathCommand.append('--exclude=%s/*/' % folder)
                    if not self.runBackupCommand([*pathCommand, path, self.workDest], path):
                        wasAnError = True

        self.logCommandStatuses()
        self.ifCancel()
        if created and wasAnError:
            # If tar or rsync failed before writing anything, what was created
            # for it is still empty, and must not pass for a backup
            self.removeIfEmpty()
        # A test is included to ensure sure the archive actually exists, as if
        # wasAnError = True the archive might not even exist.
        if self.options.engine.isArchive and self.destination.remote:
            if not os.path.exists(self.workDest):
                self.logger.log(logging.WARNING if wasAnError else logging.ERROR, _("Could not sent backup archive to remote server because temporary destination '{dest}' was not found").format(dest=self.workDest))
                wasAnError = True
            else:
                self.logger.debug(_('Sending files to server via SFTP'))
                self.setProgress(BackupStatus.SENDING_TO_REMOTE)
                if not self.uploadArchive():
                    wasAnError = True

        self.ifCancel()
        return (not wasAnError)

    def prepare(self):
        """Called before there is anything of the backup at the destination.
        Returns False, after logging why, if it can't be made."""
        return True

    def makeBackup(self):
        """Makes the backup and returns the Result. If this raises an exception, such
        as OperationCancelled, discardIncomplete() has to be called."""
        paths = self.paths
        if not paths:
            self.logger.warning(_('There are no paths to backup!'))
            return Result.FAILED
        pathsReadable = self.checkPaths(paths)
        self.ifCancel()

        # check if server settings are OK
        if self.destination.remote and not self.checkRemoteServer():
            return Result.FAILED
        if not (self.options.engine == Engine.RSYNC and self.options.incremental) and \
                not self.destination.remote and \
                not self.prepareDestinationFolder(self.options.destination):
            return Result.FAILED
        self.ifCancel()
        try:
            command = self.parseCommand()
        except MissingProgramError as error:
            self.logger.error(_("Can't make a %(engine)s backup: %(reason)s") % {'engine': self.options.engine, 'reason': error})
            return Result.FAILED
        if not self.prepare():
            return Result.FAILED
        self.ifCancel()
        # After old backups were removed, so the free space is what the backup gets
        self.logDestinationDiagnostics()
        self.ifCancel()

        self.setProgress(BackupStatus.INITIALIZING)
        pkgListfiles = []
        try:
            if self.options.pkgListsToFile:
                pkgListfiles += self.createPkgLists()
            if self.options.diskInfoToFile:
                pkgListfiles += self.createDiskInfo()
            self.ifCancel()
            if pkgListfiles and os.listdir(self.listsPath):
                paths.append(self.listsPath)
            # Now that the paths & commands are set up...
            retval = self.backupPaths(paths, command) and pathsReadable
        finally:
            self.deleteListFiles(pkgListfiles)
        self.ifCancel()
        result = self.finishBackup(retval)

        if not self.destination.remote:
            try:
                octal_permissions = 0o700 if os.path.isdir(self.dest) else 0o600
                os.chmod(self.dest, octal_permissions)
            except OSError:
                pass  # might be ntfs
        return result

######################
######################


class OneTimeBackupOperation(BackupOperation):
    def __init__(self, settings, logger=None):
        """Initializes a one-time backup operation with a config.OneTimeSettings. If
        no logger is specified, a new one will be created."""
        BackupOperation.__init__(self, logger)
        self.logger.info(_('Starting one-time backup operation'))
        self.paths = sorted(settings.paths)
        self.options = settings.options
        # Parse backup folder format
        date = time.strftime('%Y-%m-%d_%H-%M')
        self.setName(ONETIME_NAME, date)

    def incompleteInUse(self):
        """Returns True if the name to write to is already taken. It has the
        time in it, so most likely by a backup that is still running."""
        if os.path.exists(self.workDest):
            return True
        if not self.destination.remote:
            return False
        with self.destination.connect() as folder:
            return folder.exists(os.path.basename(self.workDest))

    def acquireLock(self):
        """Tells removeLeftoverArchives() that a one-time backup is running,
        until releaseLock() is called. Other one-time backups can still run."""
        if fcntl is None:
            return
        try:
            self.lockFile = open(ONETIME_LOCK, 'w')
            fcntl.flock(self.lockFile, fcntl.LOCK_SH)
        except OSError:  # then it can't remove anything either
            self.releaseLock()

    def prepare(self):
        """Checks that no other backup is using the same name"""
        if self.incompleteInUse():
            self.logger.error(_('Another one-time backup to this destination was started in the same minute. Please try again in a minute.'))
            return False
        return True

    def run(self):
        """One-time backup"""
        startTime = time.time()
        self.acquireLock()
        try:
            self.logDiagnostics(diagnostics.Trigger.ONE_TIME)
            result = self.makeBackup()
        except BaseException:  # including when cancelled
            self.discardIncomplete()
            raise
        finally:
            self.releaseLock()
        self.logSummary(startTime)
        self.logger.info(_('Finished one-time backup'))
        return result

######################
######################


class SetBackupOperation(BackupOperation):
    """Automated set backup operation"""
    def __init__(self, setPath, logger=None, forceRun=False, trigger=diagnostics.Trigger.SCHEDULE):
        """Initializes the automatic backup operation of set defined at setPath.
        If no logger is supplied, a new one will be created. trigger is the
        diagnostics.Trigger that started the backup, for the log."""
        BackupOperation.__init__(self, logger)
        self.trigger = trigger
        self.config = config.BackupSetConf(setPath)
        self.paths = self.config.getPaths()
        self.options = self.config.getOptions()
        if forceRun:
            self.options = dataclasses.replace(self.options, enabled=True)
        # Parse backup folder format
        # date stored as class variable due to re-use in user commands later
        self.date = time.strftime('%Y-%m-%d_%H-%M')
        self.setName(self.config.getSetName(), self.date)

    def tokens_replace(self, text, date, successful=None):
        """Replace tokens in the supplied text"""
        tokens = {'backup': os.path.basename(self.dest),
                  'set': self.config.getSetName(),
                  'date': date,
                  'remote_host': self.options.remoteHost,
                  'remote_username': self.options.remoteUsername,
                  'remote_password': self.options.remotePassword,
                  'remote_port': str(self.options.remotePort or ''),
                  }
        # Only create the success token if we explicitly set to True/False
        if successful is not None:
            if successful:
                tokens['successful'] = 1
            else:
                tokens['successful'] = 0
        # Adjust destination folder for remote backups
        if self.destination.remote:
            tokens['destination'] = self.options.remoteFolder
            # What is empty comes from the SSH configuration
            host = self.options.remoteHost
            tokens['remote_username'] = self.options.remoteUsername or sshconfig.configuredUsername(host)
            tokens['remote_port'] = str(self.options.remotePort or sshconfig.configuredPort(host, self.options.remoteUsername))
        else:
            tokens['destination'] = self.options.destination

        def replace_match(m):
            """Replace non-escaped tokens with values at the beginning of a string"""
            return r"%s" % tokens[m.group(1)]

        def replace_match_escape(m):
            """Replace non-escaped tokens with values after the beginning of a string"""
            return r"%s%s" % (m.group(1), tokens[m.group(2)])

        for token, sub in list(tokens.items()):
            text = re.sub(r"^\[(%s)\]" % token, replace_match, text)
            text = re.sub(r"([^\\]+?)\[(%s)\]" % token, replace_match_escape, text)
            # Replace escaped tokens into their non-escaped form
            text = text.replace(r"\[%s]" % token, "[%s]" % token)
        return text

    def execute_user_command(self, command):
        """Runs a command that the user entered"""
        retval, errors = self.runCommand(command, shell=True)
        # Something wrong?
        if retval != constants.EXIT_STATUS_OK:
            self.logger.error(_('Command returned with a non-zero exit status!'))
            self.logger.error(_('Process exited with status %(a)s. Errors: %(b)s') % {'a': str(retval), 'b': errors})

    def acquireLock(self):
        """Marks this set as being backed up until releaseLock() is called.
        Returns False if another process is backing it up right now."""
        # True if anything incomplete is known to be a leftover
        self.onlyRun = False
        # The system drops the lock when the process ends, however it ends
        try:
            # Not the configuration itself: saving a set replaces that file
            self.lockFile = open(constants.LOC / ('.%s.lock' % self.config.getSetName()), 'w')
            fcntl.flock(self.lockFile, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.onlyRun = True
        except BlockingIOError:
            self.releaseLock()
            return False
        except OSError as error:  # not supported by every filesystem
            self.releaseLock()
            self.logger.warning(_('Could not check if another backup of this set is running, so incomplete backups will not be cleaned up: %s') % error)
        return True

    def updatesInPlace(self):
        """Returns True if each backup updates the previous one"""
        return self.options.engine == Engine.RSYNC and self.options.incremental

    def listDestination(self):
        """Returns the names of all files and folders at the destination"""
        with self.destination.connect() as folder:
            return folder.listNames()

    def removeBackups(self, names, destination=None):
        """Removes the named backups from the destination, or from another one"""
        if not names:
            return
        with (destination or self.destination).connect() as folder:
            for name in names:
                self.logger.debug(_('Removing old backup `%s\'') % folder.path(name))
                folder.remove(name)

    def findLeftovers(self, listing):
        """Returns the names in listing that interrupted backups of this set
        left behind, newest first"""
        if not self.onlyRun:
            return []
        return sorted([name for name in listing if parseBackupName(name, self.config.getSetName(), INCOMPLETE_PREFIX)], reverse=True)

    def removeSurplus(self, includingFull):
        """Removes old backups until only OldToKeep are left, the oldest partial
        backups first. A full backup is only removed if includingFull is True:
        that is once the new backup turned out to be a full one as well."""
        names = [backup[0] for backup in reversed(self.oldBackups) if backup[3]]
        if includingFull:
            names += [backup[0] for backup in reversed(self.oldBackups) if not backup[3]]
        self.removeOld(names[:max(len(self.oldBackups) - self.options.oldToKeep, 0)])

    def removeOld(self, names):
        """Removes the named backups and forgets about them"""
        self.removeBackups(names)
        self.oldBackups = [backup for backup in self.oldBackups if backup[0] not in names]
        self.removedCount += len(names)

    def prepare(self):
        """Removes what is left of interrupted backups, and old backups that have to go"""
        self.setProgress(BackupStatus.CLEANING_OLD)
        self.oldBackups = []
        self.removedCount = 0
        if self.updatesInPlace():
            self.prepareInPlace()
        else:
            self.prepareDestination()
        return True

    def prepareDestination(self):
        """Makes room for the new backup. Partial backups that have to go in any
        case are removed now; full ones have to wait, see finishBackup()"""
        if self.destination.remote:
            staging = os.path.join(self.getStagingFolder(), OWN_TEMP_NAME)
            if os.path.exists(staging) and isOwnFolder(staging):
                self.removeBackups(self.findLeftovers(os.listdir(staging)), LocalDestination(staging, self.removePath))
        listing = self.listDestination()
        self.removeBackups(self.findLeftovers(listing))
        # A backup from this same minute isn't an old one: it gets replaced
        self.oldBackups = [backup for backup in listBackups(listing, self.config.getSetName())
                           if backup[0] != os.path.basename(self.dest)]
        self.removeSurplus(includingFull=False)
        if not self.destination.remote and os.path.exists(self.workDest):
            # From another run in this same minute; tar would append to it
            self.removePath(self.workDest)

    def prepareInPlace(self):
        """Finds the folder that an incremental backup has to update"""
        with self.destination.connect() as folder:
            listing = folder.listNames()
            self.oldBackups = listBackups(listing, self.config.getSetName())
            # May also be a partial backup: this run completes it
            previous = [backup for backup in self.oldBackups if backup[2] == Engine.RSYNC and folder.isFolder(backup[0])]
            leftovers = [name for name in self.findLeftovers(listing) if folder.isFolder(name)]
            workFolder, workName = os.path.split(self.workDest)
            if previous:
                # Keeps its name until the update is finished. If that is cut off,
                # it is still there to restore from and for the next run to update.
                self.oldBackups.remove(previous[0])
                self.workDest = os.path.join(workFolder, previous[0][0])
                self.logger.debug(_('Updating the previous backup `%s\'') % folder.path(previous[0][0]))
            elif leftovers:
                # The first backup was cut off: continue instead of starting over
                self.logger.debug(_('Continuing the incomplete backup `%s\'') % folder.path(leftovers[0]))
                folder.replace(leftovers[0], workName)

    def finishBackup(self, retval):
        """Gives the backup its final name, then removes the old backups that
        had to be kept until now"""
        result = BackupOperation.finishBackup(self, retval)
        if result:
            try:
                if not self.updatesInPlace():
                    self.removeSurplus(includingFull=True)
                else:  # the updated folder replaces them all
                    self.removeOld([backup[0] for backup in self.oldBackups])
                    self.removeBackups(self.findLeftovers(self.listDestination()))
            except Exception as error:  # noqa: BLE001 - the backup itself is fine
                self.logger.warning(_('Could not remove old backups: %s') % error)
        if not self.interrupted:
            self.logger.info(_('Old backups: %(removed)i removed, %(kept)i kept') % {'removed': self.removedCount, 'kept': len(self.oldBackups)})
        return result

    def discardIncomplete(self):
        """Deletes an incomplete backup, unless the next run can continue it"""
        if not self.updatesInPlace():
            BackupOperation.discardIncomplete(self)

    def run(self):
        """Start the backup process. Should be called after executing user command."""
        if not self.options.enabled:  # set is disabled
            return Result.SUCCESS
        if not self.acquireLock():
            self.logger.warning(_('Another backup of set `%s\' is still running, so this one was skipped.') % self.config.getSetName())
            return Result.FAILED
        try:
            return self.runBackup()
        finally:
            self.releaseLock()

    def runBackup(self):
        """Back up the set, between its user commands"""
        self.logger.info(_('Starting automatic backup operation of set `%s\'') % self.config.getSetName())
        startTime = time.time()
        self.logDiagnostics(self.trigger)

        if self.options.commandBefore:
            self.setProgress(BackupStatus.EXECING_USER_COMMAND)
            # Find tokens and substitute them
            tokenized_command = self.tokens_replace(self.options.commandBefore, self.date)
            self.logger.info(_('Running the command before the backup'))
            self.execute_user_command(tokenized_command)

        try:
            result = self.makeBackup()
        except OperationCancelled:
            # the only time we skip the after command
            self.discardIncomplete()
            raise
        except Exception:  # noqa: BLE001 - logged in full, and the command after the backup still runs
            result = Result.FAILED
            (etype, value, tb) = sys.exc_info()
            self.traceback = ''.join(traceback.format_exception(etype, value, tb))
            self.logger.warning(_('There was an error while performing the backup!'))
            self.logger.error(self.traceback)
            # just incase we have leftover stuff running
            self.cancelOperation()
            self.discardIncomplete()

        if self.options.commandAfter:
            self.setProgress(BackupStatus.EXECING_USER_COMMAND)
            # Find tokens and substitute them
            tokenized_command = self.tokens_replace(self.options.commandAfter, self.date, bool(result))
            self.logger.info(_('Running the command after the backup'))
            self.execute_user_command(tokenized_command)

        # All done!
        self.logSummary(startTime)
        self.logger.info(_("Finished automatic backup operation of set '%s'") % self.config.getSetName())
        return result
