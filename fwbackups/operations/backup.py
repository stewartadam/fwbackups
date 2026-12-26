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
import errno
import fcntl
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from enum import Enum

import fwbackups
from fwbackups import (
    config,
    diagnostics,
    diskinfo,
    hostfiles,
    operations,
    sftp,
    sshconfig,
)
from fwbackups.i18n import _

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


def parseExcludes(text):
    """Returns the list of patterns in a set's Excludes option, which has one
    per line. Blank lines are left out: tar takes an empty pattern to match
    everything."""
    return [line for line in (text or '').split('\n') if line.strip()]


def parseBackupName(name, setName, prefix=''):
    """Returns (date, engine) if name is a backup of the set setName with the
    given prefix, or None if it isn't"""
    # Match the date as well. Otherwise the set 'docs' would also claim the
    # backups of a set named 'docs-old'.
    match = re.fullmatch(r'%s%s-%s-(\d{4}-\d{2}-\d{2}_\d{2}-\d{2})(?:\.(tar|tar\.gz|tar\.bz2))?' % (
        re.escape(prefix), BACKUP_NAME, re.escape(setName)), name)
    return (match.group(1), match.group(2) or 'rsync') if match else None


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
            logger.logmsg('DEBUG', _('Could not look for leftover archives in `%(folder)s\': %(error)s') % {'folder': folder, 'error': error})
            continue
        _removeLeftovers(logger, folder, names)


def _removeLeftovers(logger, folder, names):
    """Does the work of removeLeftoverArchives() for one folder"""
    for name in sorted(names):
        match = re.fullmatch(r'%s%s-(.+)-\d{4}-\d{2}-\d{2}_\d{2}-\d{2}\.tar(\.gz|\.bz2)?' % (INCOMPLETE_PREFIX, BACKUP_NAME), name)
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
            logger.logmsg('INFO', _('Removed `%(path)s\' (%(size)s), left behind by a backup that was interrupted') % {
                'path': path, 'size': diagnostics.format_size(info.st_size)})
        except OSError as error:
            logger.logmsg('WARNING', _('Could not remove `%(path)s\', left behind by a backup that was interrupted: %(error)s') % {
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
    BOOLEAN_OPTIONS = ('Recursive', 'PkgListsToFile', 'DiskInfoToFile', 'BackupHidden',
                       'FollowLinks', 'Sparse', 'SingleFilesystem', 'Incremental')
    INTEGER_OPTIONS = ('Nice',)

    def __init__(self, logger=None):
        """Initalizes the class. If no logger is specified, a new one will be
        created."""
        operations.Common.__init__(self, logger)
        # Set if the backup was cut off without anyone asking to cancel it
        self.interrupted = False
        # Set once the backup was saved as a partial backup
        self.partial = False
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

    def releaseLock(self):
        """Undoes acquireLock()"""
        if self.lockFile is not None:
            self.lockFile.close()
            self.lockFile = None

    def connectRemote(self, timeout=120):
        """Connects to the set's remote host. Returns (client, sftpClient)"""
        return sftp.connect(self.options['RemoteHost'], self.options['RemoteUsername'], self.options['RemotePassword'], self.options['RemotePort'], timeout=timeout)

    def createPrivateLocal(self):
        """Creates an empty file or folder for the backup on this computer that
        only its owner can access. tar and rsync write to it and leave its
        permissions alone. Returns False if there was nothing to create."""
        try:
            if self.options['Engine'] == 'rsync':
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
            if self.options['Engine'] == 'rsync':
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
        self.logger.logmsg('ERROR', message % folder)
        return False

    def createPrivateRemote(self, create, sftpClient, path):
        """Creates the backup path on the server with create, one of the
        sftp.createPrivate functions, before there is any data in it. Not every
        server supports permissions, so failing to is only a warning. If path
        can't be created at all, the upload fails with an error of its own."""
        try:
            create(sftpClient, path)
        except OSError as error:
            self.logger.logmsg('WARNING', _('Could not restrict the permissions of `%(a)s\' on the server, so other users there may be able to read the backup: %(b)s') % {'a': path, 'b': error})

    def checkInterrupted(self, status):
        """Takes note if a subprocess exit status means that it was stopped
        from the outside. Unlike with other errors, the rest is missing."""
        # Negative: killed directly. 128 + signal: reported by a shell or by
        # flatpak-spawn. rsync catches signals and exits with 19 or 20.
        if status < 0 or 128 < status <= 192 or \
                (self.options['Engine'] == 'rsync' and status in (19, 20)):
            self.interrupted = True

    def finishBackup(self, retval):
        """Gives a backup that ran to the end its final name. Returns True if
        the backup was successful."""
        if self.interrupted:
            self.logger.logmsg('ERROR', _('The backup was interrupted before it finished.'))
            self.discardIncomplete()
            return False
        # It is complete from here on: don't delete it if the renaming fails
        self.incompleteExists = False
        finalName = os.path.basename(self.dest)
        if not retval:
            self.dest = os.path.join(os.path.dirname(self.dest), PARTIAL_PREFIX + finalName)
        if self.workDest == self.dest:  # updated in place
            self.partial = not retval
            return retval
        if self.options['DestinationType'] == 'remote (ssh)':
            dest = os.path.join(self.options['RemoteFolder'], os.path.basename(self.dest))
            workDest = self.incompletePath(os.path.join(self.options['RemoteFolder'], finalName))
            client, sftpClient = self.connectRemote()
            try:
                found = sftp.exists(sftpClient, workDest)
                if found:
                    if sftp.exists(sftpClient, dest):
                        self.logger.logmsg('WARNING', _('`%s\' exists and will be overwritten.') % dest)
                        sftp.remove(sftpClient, dest)
                    sftpClient.rename(workDest, dest)
            finally:
                sftpClient.close()
                client.close()
        else:
            dest = self.dest
            found = os.path.exists(self.workDest)
            if found:
                if os.path.isfile(self.workDest):
                    try:
                        self.syncFile(self.workDest)
                    except OSError as error:
                        self.logger.logmsg('ERROR', _('Could not sync `%(a)s\' to disk: %(b)s') % {'a': self.workDest, 'b': error})
                        return False
                if os.path.exists(dest):
                    self.logger.logmsg('WARNING', _('`%s\' exists and will be overwritten.') % dest)
                    if os.path.isdir(dest):
                        self.removePath(dest)
                os.replace(self.workDest, dest)
        if not found:
            self.logger.logmsg('ERROR', _('No backup was created at `%s\'.') % dest)
            return False
        if not retval:
            self.partial = True
            self.logger.logmsg('WARNING', _('The backup finished with errors. It was saved as partial backup `%s\'.') % dest)
        return retval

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
                self.logger.logmsg('DEBUG', _('Could not sync `%(a)s\' to disk: %(b)s') % {'a': path, 'b': error})

    def discardIncomplete(self):
        """Deletes what a cancelled or interrupted backup has written so far.
        Never raises: the next backup of the set cleans up what is left."""
        if not self.incompleteExists:
            return
        self.incompleteExists = False
        try:
            # A local backup, or an archive that was going to be uploaded
            if os.path.exists(self.workDest):
                self.logger.logmsg('DEBUG', _('Removing incomplete backup `%s\'') % self.workDest)
                self.removePath(self.workDest)
            if self.options['DestinationType'] == 'remote (ssh)':
                remoteBackup = os.path.join(self.options['RemoteFolder'], os.path.basename(self.workDest))
                client, sftpClient = self.connectRemote(timeout=30)
                try:
                    if sftp.exists(sftpClient, remoteBackup):
                        self.logger.logmsg('DEBUG', _('Removing incomplete backup `%s\'') % remoteBackup)
                        sftp.remove(sftpClient, remoteBackup)
                finally:
                    sftpClient.close()
                    client.close()
        except Exception as error:
            self.logger.logmsg('WARNING', _('Could not remove the incomplete backup: %s') % error)

    def parsePaths(self, config):
        """Get the list of paths in the configuration file. Returns a list of paths to backup"""
        return list(config.getPaths())

    def logDiagnostics(self, trigger):
        """Logs the environment this backup runs in. See fwbackups.diagnostics:
        none of this can fail the backup, and none of it includes paths."""
        try:
            remote = self.options['DestinationType'] == 'remote (ssh)'
            self.logger.logmsg('INFO', diagnostics.runtime_summary())
            self.logger.logmsg('INFO', diagnostics.run_context(trigger))
            # The rsync engine uploads over SFTP itself when the destination is remote
            engine = None if (remote and self.options['Engine'] == 'rsync') else self.options['Engine']
            tools = diagnostics.tool_versions(engine, self.environment, remote=remote)
            if tools:
                self.logger.logmsg('INFO', tools)
        except Exception as error:
            self.logger.logmsg('DEBUG', _('Could not collect environment diagnostics: %s') % error)
        try:
            summary = ['%s=%s' % (option, self.options[option]) for option in
                       ['Engine', 'DestinationType', 'Incremental', 'Recursive', 'BackupHidden',
                        'FollowLinks', 'Sparse', 'SingleFilesystem', 'PkgListsToFile',
                        'DiskInfoToFile', 'Nice', 'OldToKeep'] if option in self.options]
            summary.append('Paths=%i' % len(self.config.getPaths()))
            summary.append('Excludes=%i' % len(parseExcludes(self.options.get('Excludes'))))
            summary.append('CommandBefore=%s' % bool(self.options.get('CommandBefore')))
            summary.append('CommandAfter=%s' % bool(self.options.get('CommandAfter')))
            self.logger.logmsg('DEBUG', _('Set options: %s') % ', '.join(summary))
        except Exception as error:
            self.logger.logmsg('DEBUG', _('Could not summarize the set options: %s') % error)

    def usesStagingFolder(self):
        """Returns True if the backup is first written to a local temporary
        folder and then uploaded (archives sent to a remote host)"""
        return self.options['DestinationType'] == 'remote (ssh)' and self.options['Engine'].startswith('tar')

    def getStagingFolder(self):
        """Returns the local temporary folder where archives are built before
        they are uploaded to a remote host. They are in OWN_TEMP_NAME in there."""
        prefs = config.PrefsConf(create=True)
        folder = prefs.get('Preferences', 'TempDir')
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
            for path in self.config.getPaths():
                realPath = os.path.realpath(path)
                if os.path.commonpath([realPath, realFolder]) == realPath:
                    folders.add(os.path.normpath(os.path.join(path, os.path.relpath(realFolder, realPath))))
        # For rsync, a backslash only escapes if there is a wildcard in the pattern
        return [re.sub(r'[\\*?\[]', r'\\\g<0>', folder)
                if self.options['Engine'] != 'rsync' or re.search(r'[*?\[]', folder) else folder
                for folder in sorted(folders)]

    def logDestinationDiagnostics(self):
        """Logs the filesystem type and free space of where the backup will be
        written to. Never fails the backup."""
        try:
            if self.options['DestinationType'] != 'remote (ssh)':
                self.logger.logmsg('INFO', _('Destination: local folder on %s') % diagnostics.describe_filesystem(self.options['Destination'], self.environment))
                return
            if self.usesStagingFolder():
                # The whole archive is written here first, so it needs the room
                self.logger.logmsg('INFO', _('Staging folder: local folder on %s') % diagnostics.describe_filesystem(self.getStagingFolder(), self.environment))
            client, sftpClient = sftp.connect(self.options['RemoteHost'], self.options['RemoteUsername'], self.options['RemotePassword'], self.options['RemotePort'], timeout=30)
            try:
                session = diagnostics.describe_ssh_session(client)
                if session:
                    self.logger.logmsg('DEBUG', session)
                description = diagnostics.describe_remote_filesystem(client, self.options['RemoteFolder'])
                if description:
                    self.logger.logmsg('INFO', _('Destination: remote folder (SSH) on %s') % description)
                else:
                    self.logger.logmsg('INFO', _('Destination: remote folder (SSH); the server did not report its filesystem or free space'))
            finally:
                sftpClient.close()
                client.close()
        except Exception as error:
            self.logger.logmsg('DEBUG', _('Could not collect destination diagnostics: %s') % error)

    def logSummary(self, startTime):
        """Logs how long the backup took and, where it is cheap to tell, how
        large it is and how much space is left. Never fails the backup."""
        try:
            parts = [_('Backup took %s') % diagnostics.format_duration(time.time() - startTime)]
            if self.options['DestinationType'] != 'remote (ssh)':
                # Only archives: sizing a folder means walking all of it
                if self.options['Engine'].startswith('tar') and os.path.isfile(self.dest):
                    parts.append(_('archive size %s') % diagnostics.format_size(os.path.getsize(self.dest)))
                free = diagnostics.free_space(self.options['Destination'], self.environment)
                if free:
                    parts.append(_('%s free at the destination') % free)
            self.logger.logmsg('INFO', '; '.join(parts))
        except Exception as error:
            self.logger.logmsg('DEBUG', _('Could not summarize the backup: %s') % error)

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
        looksInside = not self.options['Recursive'] if self.options['Engine'] != 'rsync' else self.options['DestinationType'] == 'remote (ssh)'
        allReadable = True
        for path, isReadable in zip(paths, readable):
            if not isReadable:
                allReadable = False
                self.logger.logmsg('ERROR', _("Path `%s' is missing or cannot be read. The backup will be incomplete.") % path)
            elif looksInside and self.hostFiles.find(path) is None:
                allReadable = False
                self.logger.logmsg('ERROR', _("The Flatpak has no access to path `%s' of your computer. The backup will be incomplete.") % path)
        return allReadable

    def checkUpload(self, path):
        """Raises an error if the Flatpak can't access path, which is in a folder
        that is uploaded. Returns False if it can be left out without an error."""
        try:
            self.hostFiles.checkRead(path, self.options['FollowLinks'])
        except hostfiles.HidingError:
            if not self.hostFiles.isInstalledApps(path):
                raise
            self.logger.logmsg('INFO', _("Left out `%s', because it only has installed Flatpak apps and the Flatpak has no access to it.") % path)
            return False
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
            os.mkdir(path, 0o700)
            self.listsPath = path
        return self.listsPath

    def createPkgLists(self):
        """Create the pkg lists in tempdir. A list that could not be made has the
        reason in it. Returns their paths."""
        pkgListFiles = []
        try:
            self.writePkgLists(pkgListFiles)
        except OSError as error:  # such as a full disk: the backup can do without
            self.logger.logmsg('WARNING', _('Could not save the package list, so the backup may not have all of it: %s') % error)
        return pkgListFiles

    def writePkgLists(self, pkgListFiles):
        """Writes at least one file, and adds the paths to pkgListFiles"""
        tools = [('rpm', 'rpm', 'rpm -qa'),
                 ('pacman', 'Pacman', 'pacman -Qq'),
                 ('dpkg', 'dpkg', 'dpkg -l')]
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
        for tool, name, command in tools:
            # Not shutil.which(): inside Flatpak, the package manager is on the host
            status, errors = self.runListCommand('command -v %s' % tool, subprocess.DEVNULL)
            if status != 0:
                notFound = errors or notFound  # such as why the host can't be reached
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
            self.logger.logmsg('INFO' if listed else 'WARNING', _('Could not get the package list. The file in the backup has the reason: %s') % problem)

    def createDiskInfo(self):
        """Save the disk layout to files in a folder in tempdir. Returns their paths."""
        try:
            paths, problems, saved = diskinfo.save(self.createListsFolder(), self.environment)
        except OSError as error:  # such as a full disk: the backup can do without
            paths, problems, saved = [], [str(error)], False
        if not saved:
            self.logger.logmsg('WARNING', _('Could not get the disk information, so the backup does not have it: %s') % '; '.join(problems))
        elif problems:
            self.logger.logmsg('INFO', _('The backup does not have all disk information: %s') % '; '.join(problems))
        return paths

    def parseCommand(self):
        """Parse options to retrieve the correct command"""
        self.options = self.getOptions(self.config)
        if self.options['DestinationType'] == 'remote (ssh)':
            self.workDest = os.path.join(self.getStagingFolder(), OWN_TEMP_NAME, os.path.basename(self.incompletePath(self.dest)))
        if self.options['Engine'] == 'rsync':
            # Always with -r: without it, rsync skips folders altogether. If
            # subfolders are not wanted, backupPaths() excludes them.
            command = 'rsync -r -g -o -p -t -R'
            if self.options['Incremental']:
                command += ' -u --del'
            if not self.options['BackupHidden']:
                command += ' --exclude=.*'
            if self.options['SingleFilesystem']:
                command += ' --one-file-system'
            if self.options['Sparse']:
                command += ' -S'
            if self.options['FollowLinks']:
                command += ' -L'
            else:
                command += ' -l'
            for pattern in self.ownTempPatterns():
                # Unlike --exclude, this lets --del remove what an earlier version copied
                command += ' ' + shlex.quote('--filter=hide ' + pattern)
        elif self.options['Engine'] == 'tar':
            command = "tar rf '%s'" % fwbackups.escapeQuotes(self.workDest, 1)
        elif self.options['Engine'] == 'tar.gz':
            # DON'T rfz - Can't use r (append) and z (gzip) together
            command = "tar cfz '%s'" % fwbackups.escapeQuotes(self.workDest, 1)
        elif self.options['Engine'] == 'tar.bz2':
            # DON'T rfz - Can't use r (append) and j (bzip2) together
            command = "tar cfj '%s'" % fwbackups.escapeQuotes(self.workDest, 1)
        # --
        if self.options['Engine'] in ['tar', 'tar.gz', 'tar.bz2']:  # they share command options
            if not self.options['Recursive']:
                command += ' --no-recursion'
            if not self.options['BackupHidden']:
                command += ' --exclude=.*'
            if self.options['Sparse']:
                command += ' -S'
            if self.options['FollowLinks']:
                command += ' -h'
            if self.options['SingleFilesystem']:
                if constants.DARWIN:
                    self.logger.logmsg('ERROR', _('Do not cross filesystem boundaries was enabled, but MacOS tar does not support this. Disable this option in your backup configuration and try again.'))
                    raise ValueError
                command += ' --one-file-system'
            for pattern in self.ownTempPatterns():
                command += ' ' + shlex.quote('--exclude=' + pattern)
        # The command runs in a shell, but only tar or rsync may interpret the patterns
        for pattern in parseExcludes(self.options['Excludes']):
            command += ' ' + shlex.quote('--exclude=' + pattern)
        # Finally...
        return command

    def addListFilesToBackup(self, pkgListfiles, command, engine, paths):
        """Adds the pkglist and diskinfo to the backup"""
        self.ifCancel()
        if pkgListfiles:
            paths.append(self.listsPath)

    def deleteListFiles(self, pkgListfiles):
        """Delete the list files in the tempdir"""
        self.ifCancel()
        for file in pkgListfiles:
            try:
                os.remove(file)
            except OSError as error:  # no reason to give up a finished backup
                self.logger.logmsg('WARNING', _('Could not remove temporary file `%(a)s\': %(b)s') % {'a': file, 'b': error})
        if self.listsPath:
            shutil.rmtree(self.listsPath.split('/./')[0], ignore_errors=True)

    def checkRemoteServer(self):
        """Checks if a connection to the remote server can be established"""
        if self.options['DestinationType'] != 'remote (ssh)':
            # back-compat, but this should be refactored
            return True

        self.logger.logmsg('DEBUG', _('Attempting to connect to SFTP server %s...') % self.options['RemoteHost'])
        thread = fwbackups.runFuncAsThread(sftp.testConnection,
                                           self.options['RemoteHost'], self.options['RemoteUsername'],
                                           self.options['RemotePassword'], self.options['RemotePort'],
                                           self.options['RemoteFolder'])
        while thread.retval is None:
            time.sleep(0.1)

        # check for errors, if any
        import socket

        import paramiko
        if thread.retval is True:
            self.logger.logmsg('DEBUG', _('Connecting to SFTP host {RemoteHost} succeeded.').format(RemoteHost=self.options['RemoteHost']))
            return True
        else:
            if thread.exception is None:
                self.logger.logmsg('ERROR', _('Connecting succeeded, but the SFTP destination path "%s" is not a folder.') % self.options['RemoteFolder'])
            if isinstance(thread.exception, paramiko.AuthenticationException):
                self.logger.logmsg('ERROR', _('A connection was established, but authentication ' +
                                            'failed. Please verify the username and password ' +
                                            'and try again.'))
            elif isinstance(thread.exception, socket.timeout):
                self.logger.logmsg('ERROR', _('A connection to the server has timed out. ' +
                                            'Please verify your settings and try again.'))
            elif isinstance(thread.exception, (socket.gaierror, socket.error)):
                self.logger.logmsg('ERROR', _('A connection to the server could not be established.\n' +
                                            'Error %(a)s: %(b)s' +
                                            '\nPlease verify your settings and try again.') % {'a': type(thread.exception), 'b': str(thread.exception)})
            elif isinstance(thread.exception, paramiko.SSHException):
                self.logger.logmsg('ERROR', _('A connection to the server could not be established ' +
                                            'because an error occurred: %s' +
                                            '\nPlease verify your settings and try again.') % str(thread.exception))
            elif isinstance(thread.exception, IOError):
                self.logger.logmsg('ERROR', _('The backup destination was either not ' +
                                            'found or it cannot be written to due to insufficient permissions.'))
            # push actual error to logs
            import traceback
            tracebackText = ''.join(traceback.format_exception(thread.exception))
            self.logger.logmsg('DEBUG', _('Connecting to SFTP server {RemoteHost} failed:').format(RemoteHost=self.options['RemoteHost']) + "\n" + tracebackText)

            return False

    def pathsToArchive(self, paths):
        """Returns the paths to archive and whether all folders could be read. If subfolders are not
        included, tar doesn't look inside folders at all. So each folder is
        followed by what is directly in it, other than its subfolders."""
        if self.options['Recursive']:
            return paths, True
        readable = True
        followLinks = bool(self.options['FollowLinks'])
        result = []
        for path in paths:
            result.append(path)
            place = self.hostFiles.find(path)
            if place is None:
                readable = False
                self.logger.logmsg('ERROR', _("Path `%s' is missing or cannot be read. The backup will be incomplete.") % path)
            elif os.path.isdir(place) and (followLinks or not os.path.islink(place)):
                try:
                    with os.scandir(place) as entries:
                        result += sorted(os.path.join(path, entry.name) for entry in entries if not entry.is_dir(follow_symlinks=followLinks))
                except OSError as error:
                    readable = False
                    self.logger.logmsg('ERROR', _("Could not list `%(path)s': %(error)s") % {'path': path, 'error': error})
        return result, readable

    def tarArguments(self, paths):
        """Returns what to put after the tar command to add the paths, and the
        text to send to its stdin (or None), and whether all folders could be read"""
        def quote(paths):
            # This is a fancy way for getting "'one' 'two' 'three'"
            return "'%s'" % "' '".join(fwbackups.escapeQuotes(path, 1) for path in paths)

        lists = ''
        if self.listsPath in paths:
            paths = [path for path in paths if path != self.listsPath]
            # At the top of the archive, not under the path of the temporary folder.
            # -C has no effect on the other paths, because they are absolute.
            lists = "-C %s %s" % (quote([self.listsPath.split('/./')[0]]),
                                  quote(os.path.join(LISTS_FOLDER, name) for name in sorted(os.listdir(self.listsPath))))
            if not paths:
                return lists, None, True
        if self.options['Recursive']:
            return (quote(paths) + ' ' + lists).strip(), None, True
        files, readable = self.pathsToArchive(paths)
        # The files in a folder may not all fit on a command line
        return ('--null -T - ' + lists).strip(), '\0'.join(files), readable

    def runBackupCommand(self, command, path, stdin=None):
        """Runs a backup command in a shell and waits for it to finish, while
        letting it be cancelled. Logs its exit status and anything it printed
        to stderr. Returns True if it exited successfully. The text in stdin,
        if any, is sent to the command."""
        # The command shares the lock of the set: if fwbackups is killed, it keeps
        # writing, and no other backup of the set may start until it has ended.
        locks = (self.lockFile.fileno(),) if self.lockFile else ()
        if not constants.IS_FLATPAK:
            # Replace the shell, or cancelling only kills that and not the command
            command = 'exec ' + command
        with tempfile.TemporaryFile() as stdinFile:
            # Not a pipe: writing to one waits until the command reads it
            stdinFile.write(os.fsencode(stdin or ''))
            stdinFile.seek(0)
            sub = fwbackups.executeSub(command, env=self.environment, shell=True, pass_fds=locks, stdinfd=stdinFile)
        self.pids.append(sub.pid)
        self.logger.logmsg('DEBUG', _('Starting subprocess with PID %s') % sub.pid)
        # track stderr, using nonblocking I/O
        errors = []
        os.set_blocking(sub.stderr.fileno(), False)
        while sub.poll() in ["", None]:
            time.sleep(0.01)
            data = sub.stderr.readline()
            if data:
                errors.append(data)
        errors += sub.stderr.readlines()
        self.pids.remove(sub.pid)
        retval = sub.poll()
        self.commandStatuses.append(retval)
        # Backup paths are absolute, so tar says "Removing leading `/' from member
        # names" for every archive. It tells us nothing, so leave it out.
        output = ''.join(line for line in ''.join(errors).splitlines(True) if 'Removing leading' not in line).strip()
        self.logger.logmsg('DEBUG', _('Subprocess with PID %(a)s exited with status %(b)s') % {'a': sub.pid, 'b': retval})
        if retval != constants.EXIT_STATUS_OK:
            self.checkInterrupted(retval)
            self.logger.logmsg('ERROR', 'An error occurred while backing up path \'%s\'.\nPlease check the error output below to determine if any files are incomplete or missing.' % str(path))
            self.logger.logmsg('ERROR', _('Process exited with status %(a)s. Errors: %(b)s') % {'a': str(retval), 'b': output})
            return False
        if output:
            # e.g. tar: "file changed as we read it", "socket ignored"
            self.logger.logmsg('INFO', _('The backup command succeeded, but printed these messages:\n%s') % output)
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
        tool = 'rsync' if self.options['Engine'] == 'rsync' else 'tar'
        self.logger.logmsg('INFO', _('Exit status of %(tool)s: %(statuses)s') % {'tool': tool, 'statuses': summary})

    def backupPaths(self, paths, command):
        """Does the actual copying dirty work"""
        # this is in common
        self._current = 0
        if len(paths) == 0:
            return True
        self._total = len(paths)
        self._status = BackupStatus.BACKING_UP
        self.incompleteExists = self.workDest != self.dest
        wasAnError = False
        self.commandStatuses = []
        if self.usesStagingFolder():
            try:
                createOwnTempFolder(self.getStagingFolder())
            except OSError as error:
                self.logger.logmsg('ERROR', _("The temporary folder `%(folder)s' can't be used: %(error)s") % {'folder': self.getStagingFolder(), 'error': error})
                return False
        # An rsync backup to a server doesn't write anything on this computer
        created = (self.options['Engine'] != 'rsync' or self.options['DestinationType'] != 'remote (ssh)') and \
            self.createPrivateLocal()
        if not self.hostFindsBackup():
            if created:
                self.removeIfEmpty()
            return False
        if self.options['Engine'] == 'tar':
            for path in paths:
                self.ifCancel()
                self._current += 1
                arguments, stdin, readable = self.tarArguments([path])
                if not readable:
                    wasAnError = True
                self.logger.logmsg('DEBUG', _('Backing up path %(a)i/%(b)i: %(c)s') % {'a': self._current, 'b': self._total, 'c': path})
                self.logger.logmsg('DEBUG', _("Running command: nice -n %(a)i %(b)s %(c)s") % {'a': self.options['Nice'], 'b': command, 'c': arguments})
                if not self.runBackupCommand("nice -n %i %s %s" % (self.options['Nice'], command, arguments), path, stdin):
                    wasAnError = True

        elif self.options['Engine'] in ('tar.gz', 'tar.bz2'):
            self._total = 1
            self._current = 1
            path = ' '.join(paths)
            arguments, stdin, readable = self.tarArguments(paths)
            if not readable:
                wasAnError = True
            self.logger.logmsg('INFO', _('Using %s: Must backup all paths at once - Progress notification will be disabled.') % self.options['Engine'])
            self.logger.logmsg('DEBUG', _('Backing up path %(a)i/%(b)i: %(c)s') % {'a': self._current, 'b': self._total, 'c': path})
            self.logger.logmsg('DEBUG', _("Running command: nice -n %(a)i %(b)s %(c)s") % {'a': self.options['Nice'], 'b': command, 'c': arguments})
            if not self.runBackupCommand("nice -n %i %s %s" % (self.options['Nice'], command, arguments), path, stdin):
                wasAnError = True

        elif self.options['Engine'] == 'rsync':
            # in this case, self.{folderdest,dest} both need to be created
            if self.options['DestinationType'] == 'remote (ssh)':
                client, sftpClient = sftp.connect(self.options['RemoteHost'], self.options['RemoteUsername'], self.options['RemotePassword'], self.options['RemotePort'])
                self.logger.logmsg('DEBUG', _('Connected to SFTP server {RemoteHost}; backing up paths directly to remote host.').format(RemoteHost=self.options['RemoteHost']))
                uploaded = {}
                remoteDest = os.path.join(self.options['RemoteFolder'], os.path.basename(self.workDest))
                excludes = self.ownTempPatterns() + parseExcludes(self.options['Excludes'])
                attributes = sftp.AttributeCopier(sftpClient)
                self.createPrivateRemote(sftp.createPrivateFolder, sftpClient, remoteDest)
                if not wasAnError:
                    for path in paths:
                        if self.toCancel:
                            # Check if we need to cancel in between paths
                            # If so, break and close the SFTP session
                            # Immediately after, self.ifCancel() is run.
                            break
                        self._current += 1
                        self.logger.logmsg('DEBUG', _('Backing up path %(a)i/%(b)i: %(c)s') % {'a': self._current, 'b': self._total, 'c': path})
                        if path == self.listsPath:
                            try:
                                sftp.put(sftpClient, os.path.normpath(path), remoteDest, excludes=excludes, stats=uploaded,
                                         attributes=attributes, localRoot=os.path.normpath(path.split('/./')[0]))
                            except OSError as error:
                                wasAnError = True
                                self.logger.logmsg('ERROR', _("Could not upload all of path `%(a)s' to the server:\n%(b)s") % {'a': path, 'b': error})
                            continue
                        place = self.hostFiles.find(path)
                        if place is None:
                            if not self.hostFiles.hasSharedFolders(path):
                                wasAnError = True
                                self.logger.logmsg('ERROR', _("Path `%s' is missing or cannot be read. The backup will be incomplete.") % path)
                                continue
                            place = path  # such as /, where some folders can be accessed
                        localRoot = '' if place == path else hostfiles.HOST_FOLDER
                        try:
                            if os.path.islink(place):
                                self.hostFiles.checkRead(place, self.options['FollowLinks'])
                            sent = sftp.put(sftpClient, place, os.path.normpath(remoteDest + os.sep + os.path.dirname(path)),
                                            symlinks=not self.options['FollowLinks'], excludes=excludes, stats=uploaded,
                                            hidden=self.options['BackupHidden'], recursive=self.options['Recursive'], attributes=attributes,
                                            singleFilesystem=self.options['SingleFilesystem'],
                                            localRoot=localRoot, checkPath=self.checkUpload)
                            if not sent:
                                raise OSError(_('It is not a file or folder, or the folder for it could not be created on the server.'))
                        except OSError as error:
                            # Carry on with the other paths, but the backup is incomplete
                            wasAnError = True
                            self.logger.logmsg('ERROR', _("Could not upload all of path `%(a)s' to the server:\n%(b)s") % {'a': path, 'b': error})
                        if os.path.exists(place):
                            attributes.addParents(path, remoteDest, localRoot)
                if not self.toCancel:
                    attributes.finish(remoteDest)
                    # Raises an error if files are missing because the connection
                    # was lost: then the backup was cut off, not finished with errors
                    sftpClient.stat(self.options['RemoteFolder'])
                if attributes.errors:
                    # Not an error: some servers don't support it, and no data is missing
                    self.logger.logmsg('WARNING', _('Could not keep the permissions or date of %(count)i files or folders on the server. The first one: %(error)s') % {
                        'count': len(attributes.errors), 'error': attributes.errors[0]})
                self.logger.logmsg('INFO', _('Uploaded %(files)i files to the server: %(local)s sent, %(remote)s received') % {
                    'files': uploaded.get('files', 0),
                    'local': diagnostics.format_size(uploaded.get('localBytes', 0)),
                    'remote': diagnostics.format_size(uploaded.get('remoteBytes', 0))})
                sftpClient.close()
                client.close()
            else:  # destination is local
                for path in paths:
                    self.ifCancel()
                    self._current += 1
                    pathCommand = command
                    if not self.options['Recursive']:
                        # With -R, rsync leaves out what is before a `/./' in the path
                        folder = os.path.normpath('/' + path.split('/./', 1)[-1].lstrip('/')).rstrip('/')
                        # Escape wildcards in the path; only the last * is one
                        folder = re.sub(r'[\\*?\[]', r'\\\g<0>', folder)
                        pathCommand += ' ' + shlex.quote('--exclude=%s/*/' % folder)
                    path = fwbackups.escapeQuotes(path, 1)
                    self.logger.logmsg('DEBUG', _("Running command: nice -n %(a)i %(b)s %(c)s '%(d)s'") % {'a': self.options['Nice'], 'b': pathCommand, 'c': path, 'd': fwbackups.escapeQuotes(self.workDest, 1)})
                    if not self.runBackupCommand("nice -n %i %s '%s' '%s'" % (self.options['Nice'], pathCommand, path, fwbackups.escapeQuotes(self.workDest, 1)), path):
                        wasAnError = True

        self.logCommandStatuses()
        self.ifCancel()
        if created and wasAnError:
            # If tar or rsync failed before writing anything, what was created
            # for it is still empty, and must not pass for a backup
            self.removeIfEmpty()
        # A test is included to ensure sure the archive actually exists, as if
        # wasAnError = True the archive might not even exist.
        if self.options['Engine'].startswith('tar') and self.options['DestinationType'] == 'remote (ssh)':
            if not os.path.exists(self.workDest):
                self.logger.logmsg('WARNING' if wasAnError else 'ERROR', _("Could not sent backup archive to remote server because temporary destination '{dest}' was not found").format(dest=self.workDest))
                wasAnError = True
            else:
                self.logger.logmsg('DEBUG', _('Sending files to server via SFTP'))
                self._status = BackupStatus.SENDING_TO_REMOTE
                client, sftpClient = sftp.connect(self.options['RemoteHost'], self.options['RemoteUsername'], self.options['RemotePassword'], self.options['RemotePort'])
                try:
                    uploaded = {}
                    self.createPrivateRemote(sftp.createPrivateFile, sftpClient,
                                             os.path.join(self.options['RemoteFolder'], os.path.basename(self.workDest)))
                    if not sftp.put(sftpClient, self.workDest, self.options['RemoteFolder'], stats=uploaded):
                        raise OSError(_('The destination folder on the server could not be used.'))
                    self.logger.logmsg('INFO', _('Uploaded the archive to the server: %(local)s sent, %(remote)s received') % {
                        'local': diagnostics.format_size(uploaded.get('localBytes', 0)),
                        'remote': diagnostics.format_size(uploaded.get('remoteBytes', 0))})
                    os.remove(self.workDest)
                except BaseException as error:
                    import sys
                    import traceback
                    wasAnError = True
                    self.interrupted = True  # the uploaded file is cut off
                    self.logger.logmsg('ERROR', _('Could not upload the archive to the server: %s') % error)
                    (etype, value, tb) = sys.exc_info()
                    self.logger.logmsg('DEBUG', ''.join(traceback.format_exception(etype, value, tb)))
                sftpClient.close()
                client.close()

        # finally, we do this
        self._current = self._total
        self.ifCancel()
        return (not wasAnError)

    def start(self):
        """This must be subclassed"""
        raise NotImplementedError(_('This function is designed to be subclassed'))

######################
######################


class OneTimeBackupOperation(BackupOperation):
    def __init__(self, onetPath, logger=None):
        """Initializes a one-time backup operation. If no logger is specified, a new one
        will be created. logger will be created if needed."""
        BackupOperation.__init__(self, logger)
        self.logger.logmsg('INFO', _('Starting one-time backup operation'))
        self.config = config.OneTimeConf(onetPath)
        self.options = self.getOptions(self.config)
        # Parse backup folder format
        date = time.strftime('%Y-%m-%d_%H-%M')
        self.dest = os.path.join(self.options['Destination'], "%s-%s-%s" % (BACKUP_NAME, ONETIME_NAME, date))
        # IF tar || tar.gz, add .tar || tar.gz respectively to the dest since
        # the dest is to be a file, not a folder...
        if self.options['Engine'] == 'tar':
            self.dest += '.tar'
        elif self.options['Engine'] == 'tar.gz':
            self.dest += '.tar.gz'
        elif self.options['Engine'] == 'tar.bz2':
            self.dest += '.tar.bz2'
        self.workDest = self.incompletePath(self.dest)

    def incompleteInUse(self):
        """Returns True if the name to write to is already taken. It has the
        time in it, so most likely by a backup that is still running."""
        if os.path.exists(self.workDest):
            return True
        if self.options['DestinationType'] != 'remote (ssh)':
            return False
        client, sftpClient = self.connectRemote()
        try:
            return sftp.exists(sftpClient, os.path.join(self.options['RemoteFolder'], os.path.basename(self.workDest)))
        finally:
            sftpClient.close()
            client.close()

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

    def start(self):
        """Start the one-time backup"""
        self.acquireLock()
        try:
            return self.makeBackup()
        finally:
            self.releaseLock()

    def makeBackup(self):
        """One-time backup"""
        startTime = time.time()
        self.logDiagnostics('one-time')
        paths = self.parsePaths(self.config)
        if not paths:
            self.logger.logmsg('WARNING', _('There are no paths to backup!'))
            return False
        pathsReadable = self.checkPaths(paths)

        # check if server settings are OK
        if self.options['DestinationType'] == 'remote (ssh)' and not self.checkRemoteServer():
            return False

        if self.options['PkgListsToFile']:
            pkgListfiles = self.createPkgLists()
        else:
            pkgListfiles = []
        if self.options['DiskInfoToFile']:
            pkgListfiles += self.createDiskInfo()

        if not (self.options['Engine'] == 'rsync' and self.options['Incremental']) and \
                self.options['DestinationType'] != 'remote (ssh)' and \
                not self.prepareDestinationFolder(self.options['Destination']):
            return False
        self.ifCancel()
        self.logDestinationDiagnostics()
        self.ifCancel()

        command = self.parseCommand()
        if self.incompleteInUse():
            self.logger.logmsg('ERROR', _('Another one-time backup to this destination was started in the same minute. Please try again in a minute.'))
            return False
        self.addListFilesToBackup(pkgListfiles, command, self.options['Engine'], paths)

        # Now that the paths & commands are set up...
        try:
            retval = self.backupPaths(paths, command) and pathsReadable

            self.deleteListFiles(pkgListfiles)
            self.ifCancel()
        except BaseException:  # including SystemExit, when cancelled
            self.discardIncomplete()
            raise
        retval = self.finishBackup(retval)

        if self.options['DestinationType'] == 'local':
            try:
                octal_permissions = 0o700 if os.path.isdir(self.dest) else 0o600
                os.chmod(self.dest, octal_permissions)
            except BaseException:
                pass  # might be ntfs

        # All done!
        self.logSummary(startTime)
        self.logger.logmsg('INFO', _('Finished one-time backup'))
        return retval

######################
######################


class SetBackupOperation(BackupOperation):
    """Automated set backup operation"""
    BOOLEAN_OPTIONS = BackupOperation.BOOLEAN_OPTIONS + ('Enabled',)
    INTEGER_OPTIONS = BackupOperation.INTEGER_OPTIONS + ('OldToKeep',)

    def __init__(self, setPath, logger=None, forceRun=False, trigger='scheduled'):
        """Initializes the automatic backup operation of set defined at setPath.
        If no logger is supplied, a new one will be created. trigger says how
        the backup was started, for the log: 'scheduled', 'command-line' or
        'manual'."""
        BackupOperation.__init__(self, logger)
        self.trigger = trigger
        self.config = config.BackupSetConf(setPath)
        self.options = self.getOptions(self.config, forceEnabled=forceRun)
        # Parse backup folder format
        # date stored as class variable due to re-use in user commands later
        self.date = time.strftime('%Y-%m-%d_%H-%M')
        self.dest = os.path.join(self.options['Destination'], "%s-%s-%s" % (BACKUP_NAME, self.config.getSetName(), self.date))
        # set-specific options
        # IF tar || tar.gz, add .tar || tar.gz respectively to the dest since
        # the dest is to be a file, not a folder...
        if self.options['Engine'] == 'tar':
            self.dest += '.tar'
        elif self.options['Engine'] == 'tar.gz':
            self.dest += '.tar.gz'
        elif self.options['Engine'] == 'tar.bz2':
            self.dest += '.tar.bz2'
        self.workDest = self.incompletePath(self.dest)

    def getOptions(self, conf, forceEnabled=False):
        """Subclass getOptions to run a set even if it is disabled"""
        options = BackupOperation.getOptions(self, conf)
        options['Enabled'] = forceEnabled or options['Enabled']
        return options

    def tokens_replace(self, text, date, successful=None):
        """Replace tokens in the supplied text"""
        tokens = {'backup': os.path.basename(self.dest),
                  'set': self.config.getSetName(),
                  'date': date,
                  'remote_host': self.options['RemoteHost'],
                  'remote_username': self.options['RemoteUsername'],
                  'remote_password': self.options['RemotePassword'],
                  'remote_port': str(self.options['RemotePort']),
                  }
        # Only create the success token if we explicitly set to True/False
        if successful is not None:
            if successful:
                tokens['successful'] = 1
            else:
                tokens['successful'] = 0
        # Adjust destination folder for remote backups
        if self.options['DestinationType'] == 'remote (ssh)':
            tokens['destination'] = self.options['RemoteFolder']
            # What is empty comes from the SSH configuration
            host = self.options['RemoteHost']
            tokens['remote_username'] = self.options['RemoteUsername'] or sshconfig.configuredUsername(host)
            tokens['remote_port'] = str(self.options['RemotePort'] or sshconfig.configuredPort(host, self.options['RemoteUsername']))
        else:
            tokens['destination'] = self.options['Destination']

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

    def execute_user_command(self, cmd_type, command):
        """Run the after user command"""
        # Before or after command?
        if cmd_type == 1:
            cmd_type_str = 'Before'
        elif cmd_type == 2:
            cmd_type_str = 'After'
        else:
            raise ValueError('Unknown command type value "%s"' % cmd_type)
        # Execute the command
        self.logger.logmsg('INFO', _("Executing '%s' command") % cmd_type_str)
        sub = fwbackups.executeSub(command, env=self.environment, shell=True)
        self.pids.append(sub.pid)
        self.logger.logmsg('DEBUG', _('Starting subprocess with PID %s') % sub.pid)
        # track stdout
        errors = []
        # use nonblocking I/O
        os.set_blocking(sub.stderr.fileno(), False)
        while sub.poll() in ["", None]:
            time.sleep(0.01)
            data = sub.stderr.readline()
            if data:
                errors += data
        errors += sub.stderr.readlines()
        self.pids.remove(sub.pid)
        retval = sub.poll()
        # Something wrong?
        if retval != constants.EXIT_STATUS_OK:
            self.logger.logmsg('ERROR', _('Command returned with a non-zero exit status!'))
            self.logger.logmsg('ERROR', _('Process exited with status %(a)s. Errors: %(b)s') % {'a': str(retval), 'b': ''.join(errors)})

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
            self.logger.logmsg('WARNING', _('Could not check if another backup of this set is running, so incomplete backups will not be cleaned up: %s') % error)
        return True

    def updatesInPlace(self):
        """Returns True if each backup updates the previous one"""
        return self.options['Engine'] == 'rsync' and self.options['Incremental'] and \
            self.options['DestinationType'] != 'remote (ssh)'

    def listDestination(self):
        """Returns the names of all files and folders at the destination"""
        if self.options['DestinationType'] != 'remote (ssh)':
            return os.listdir(self.options['Destination'])
        client, sftpClient = self.connectRemote()
        try:
            return sftpClient.listdir(self.options['RemoteFolder'])
        finally:
            sftpClient.close()
            client.close()

    def removeLocal(self, names, folder):
        """Removes the named backups from a local folder"""
        for name in names:
            path = os.path.join(folder, name)
            self.logger.logmsg('DEBUG', _('Removing old backup `%s\'') % path)
            self.removePath(path)

    def removeBackups(self, names):
        """Removes the named backups from the destination"""
        if self.options['DestinationType'] != 'remote (ssh)':
            self.removeLocal(names, self.options['Destination'])
        elif names:
            client, sftpClient = self.connectRemote()
            try:
                for name in names:
                    remoteBackup = os.path.join(self.options['RemoteFolder'], name)
                    self.logger.logmsg('DEBUG', _('Removing old backup `%(a)s\' on %(b)s') % {'a': remoteBackup, 'b': self.options['RemoteHost']})
                    sftp.remove(sftpClient, remoteBackup)
            finally:
                sftpClient.close()
                client.close()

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
        self.removeOld(names[:max(len(self.oldBackups) - self.options['OldToKeep'], 0)])

    def removeOld(self, names):
        """Removes the named backups and forgets about them"""
        self.removeBackups(names)
        self.oldBackups = [backup for backup in self.oldBackups if backup[0] not in names]
        self.removedCount += len(names)

    def prepareDestination(self):
        """Makes room for the new backup. Partial backups that have to go in any
        case are removed now; full ones have to wait, see finishBackup()"""
        if self.options['DestinationType'] == 'remote (ssh)':
            staging = os.path.join(self.getStagingFolder(), OWN_TEMP_NAME)
            if os.path.exists(staging) and isOwnFolder(staging):
                self.removeLocal(self.findLeftovers(os.listdir(staging)), staging)
        listing = self.listDestination()
        self.removeBackups(self.findLeftovers(listing))
        # A backup from this same minute isn't an old one: it gets replaced
        self.oldBackups = [backup for backup in listBackups(listing, self.config.getSetName())
                           if backup[0] != os.path.basename(self.dest)]
        self.removeSurplus(includingFull=False)
        if self.options['DestinationType'] != 'remote (ssh)' and os.path.exists(self.workDest):
            # From another run in this same minute; tar would append to it
            self.removePath(self.workDest)

    def prepareInPlace(self):
        """Finds the folder that an incremental backup has to update"""
        folder = self.options['Destination']
        listing = self.listDestination()
        self.oldBackups = listBackups(listing, self.config.getSetName())
        # May also be a partial backup: this run completes it
        previous = [backup for backup in self.oldBackups
                    if backup[2] == 'rsync' and os.path.isdir(os.path.join(folder, backup[0]))]
        leftovers = [name for name in self.findLeftovers(listing) if os.path.isdir(os.path.join(folder, name))]
        if previous:
            # Keeps its name until the update is finished. If that is cut off,
            # it is still there to restore from and for the next run to update.
            self.oldBackups.remove(previous[0])
            self.workDest = os.path.join(folder, previous[0][0])
            self.logger.logmsg('DEBUG', _('Updating the previous backup `%s\'') % self.workDest)
        elif leftovers:
            # The first backup was cut off: continue instead of starting over
            leftover = os.path.join(folder, leftovers[0])
            self.logger.logmsg('DEBUG', _('Continuing the incomplete backup `%s\'') % leftover)
            os.rename(leftover, self.workDest)

    def finishBackup(self, retval):
        """Gives the backup its final name, then removes the old backups that
        had to be kept until now"""
        retval = BackupOperation.finishBackup(self, retval)
        if retval:
            try:
                if not self.updatesInPlace():
                    self.removeSurplus(includingFull=True)
                else:  # the updated folder replaces them all
                    self.removeOld([backup[0] for backup in self.oldBackups])
                    self.removeBackups(self.findLeftovers(self.listDestination()))
            except Exception as error:  # the backup itself is fine
                self.logger.logmsg('WARNING', _('Could not remove old backups: %s') % error)
        if not self.interrupted:
            self.logger.logmsg('INFO', _('Old backups: %(removed)i removed, %(kept)i kept') % {'removed': self.removedCount, 'kept': len(self.oldBackups)})
        return retval

    def discardIncomplete(self):
        """Deletes an incomplete backup, unless the next run can continue it"""
        if not self.updatesInPlace():
            BackupOperation.discardIncomplete(self)

    def start(self):
        """Start the backup process. Should be called after executing user command."""
        if not self.options['Enabled']:  # set is disabled
            return True
        if not self.acquireLock():
            self.logger.logmsg('WARNING', _('Another backup of set `%s\' is still running, so this one was skipped.') % self.config.getSetName())
            return False
        try:
            return self.runBackup()
        finally:
            self.releaseLock()

    def makeBackup(self):
        """Makes the backup, without the user commands. Returns True if it was
        successful. Raises SystemExit if it was cancelled."""
        # Get the list of paths...
        paths = self.parsePaths(self.config)
        if not paths:
            self.logger.logmsg('WARNING', _('There are no paths to backup!'))
            return False
        pathsReadable = self.checkPaths(paths)

        self.ifCancel()

        # check if server settings are OK
        if self.options['DestinationType'] == 'remote (ssh)' and not self.checkRemoteServer():
            return False

        self._status = BackupStatus.CLEANING_OLD
        if not (self.options['Engine'] == 'rsync' and self.options['Incremental']) and \
                self.options['DestinationType'] != 'remote (ssh)' and \
                not self.prepareDestinationFolder(self.options['Destination']):
            return False
        self.ifCancel()

        # Remove old stuff
        self.oldBackups = []
        self.removedCount = 0
        if self.updatesInPlace():
            self.prepareInPlace()
        else:
            self.prepareDestination()
        self.ifCancel()
        # After the cleanup, so the free space is what the backup gets
        self.logDestinationDiagnostics()
        self.ifCancel()

        self._status = BackupStatus.INITIALIZING
        if self.options['PkgListsToFile']:
            pkgListfiles = self.createPkgLists()
        else:
            pkgListfiles = []
        if self.options['DiskInfoToFile']:
            pkgListfiles += self.createDiskInfo()
        self.ifCancel()
        command = self.parseCommand()
        self.addListFilesToBackup(pkgListfiles, command, self.options['Engine'], paths)
        # Now that the paths & commands are set up...
        retval = self.backupPaths(paths, command) and pathsReadable
        self.deleteListFiles(pkgListfiles)
        retval = self.finishBackup(retval)

        if self.options['DestinationType'] == 'local':
            try:
                octal_permissions = 0o700 if os.path.isdir(self.dest) else 0o600
                os.chmod(self.dest, octal_permissions)
            except BaseException:
                pass  # might be ntfs
        return retval

    def runBackup(self):
        """Back up the set, between its user commands"""
        self.logger.logmsg('INFO', _('Starting automatic backup operation of set `%s\'') % self.config.getSetName())
        startTime = time.time()
        self.logDiagnostics(self.trigger)

        if self.options["CommandBefore"]:
            self._status = BackupStatus.EXECING_USER_COMMAND
            # Find tokens and substitute them
            tokenized_command = self.tokens_replace(self.options["CommandBefore"], self.date)
            self.execute_user_command(1, tokenized_command)

        try:
            retval = self.makeBackup()

        # Exception handlers in FuncAsThread() must return retval same values
        except SystemExit:
            # cancelled; the only time we skip the after command
            self.discardIncomplete()
            return -2
        except BaseException:
            retval = False
            import traceback
            (etype, value, tb) = sys.exc_info()
            self.traceback = ''.join(traceback.format_exception(etype, value, tb))
            self.logger.logmsg('WARNING', _('There was an error while performing the backup!'))
            self.logger.logmsg('ERROR', self.traceback)
            # just incase we have leftover stuff running
            self.cancelOperation()
            self.discardIncomplete()

        if self.options["CommandAfter"]:
            self._status = BackupStatus.EXECING_USER_COMMAND
            # Find tokens and substitute them
            tokenized_command = self.tokens_replace(self.options["CommandAfter"], self.date, retval)
            self.execute_user_command(2, tokenized_command)

        # All done!
        self.logSummary(startTime)
        self.logger.logmsg('INFO', _("Finished automatic backup operation of set '%s'") % self.config.getSetName())
        return retval
