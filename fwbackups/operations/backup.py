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
import base64
import os
import re
import sys
import tempfile
import time

from enum import Enum

import fwbackups
from .. import const as constants
from fwbackups.i18n import _
from fwbackups import config
from fwbackups import diagnostics
from fwbackups import operations
from fwbackups import shutil_modded
from fwbackups import sftp


class BackupStatus(Enum):
    INITIALIZING = 0
    CLEANING_OLD = 1
    BACKING_UP = 2
    SENDING_TO_REMOTE = 3
    EXECING_USER_COMMAND = 4


class BackupOperation(operations.Common):
    """A parent class for all backups operations."""

    def __init__(self, logger=None):
        """Initalizes the class. If no logger is specified, a new one will be
        created."""
        operations.Common.__init__(self, logger)

    def getOptions(self, conf):
        """Loads all the configuration options from a restore configuration file and
        returns them in a dictionary"""
        def _bool(value):
            return value in [1, '1', True, 'True']
        options = conf.getOptions()
        if not options['RemotePort']:
            options['RemotePort'] = 22
        else:
            options['RemotePort'] = int(options['RemotePort'])
        options['Nice'] = int(options['Nice'])
        options['RemotePassword'] = base64.b64decode(options['RemotePassword']).decode('ascii')
        for option in ['Recursive', 'PkgListsToFile', 'DiskInfoToFile',
                       'BackupHidden', 'FollowLinks', 'Sparse', 'SingleFilesystem']:
            options[option] = _bool(options[option])
        return options

    def parsePaths(self, config):
        """Get the list of paths in the configuration file. Returns a list of paths to backup"""
        paths = []
        for path in config.getPaths():
            paths.append(path)
        return paths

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
            summary.append('Excludes=%i' % len([i for i in (self.options.get('Excludes') or '').split('\n') if i]))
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
        they are uploaded to a remote host."""
        prefs = config.PrefsConf(create=True)
        return prefs.get('Preferences', 'TempDir') or tempfile.gettempdir()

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
        allReadable = True
        for path in paths:
            if not os.path.exists(path) or not os.access(path, os.R_OK):
                allReadable = False
                self.logger.logmsg('ERROR', _("Path `%s' is missing or cannot be read. The backup will be incomplete.") % path)
        return allReadable

    def createPkgLists(self):
        """Create the pkg lists in tempdir"""
        # Start as a dictionary so we can keep track of which items we have already
        # processed. See comment at retur for more info.
        pkgListFiles = {}
        for path in os.environ['PATH'].split(':'):
            if os.path.exists(os.path.join(path, 'rpm')) and 'rpm' not in pkgListFiles:
                fd, path = tempfile.mkstemp(suffix='.txt', prefix="%s - tmp" % _('rpm - Package list'))
                fh = os.fdopen(fd, "w")
                # try with rpm-python, but if not just execute it like the rest
                try:
                    import rpm
                    pyrpm = True
                except ImportError:
                    pyrpm = False
                if pyrpm:
                    ts = rpm.ts()
                    # Equivalent to rpm -qa
                    mi = ts.dbMatch()
                    for hdr in mi:
                        fh.write("%s-%s-%s.%s\n" % (hdr['name'], hdr['version'], hdr['release'], hdr['arch']))
                else:
                    retval, stdout, stderr = fwbackups.execute('rpm -qa', env=self.environment, shell=True, stdoutfd=fh)
                pkgListFiles['rpm'] = path
                fh.close()
            if os.path.exists(os.path.join(path, 'pacman')) and 'pacman' not in pkgListFiles:
                fd, path = tempfile.mkstemp(suffix='.txt', prefix="%s - tmp" % _('Pacman - Package list'))
                fh = os.fdopen(fd, 'w')
                retval, stdout, stderr = fwbackups.execute('pacman -Qq', env=self.environment, shell=True, stdoutfd=fh)
                pkgListFiles['pacman'] = path
                fh.close()
            if os.path.exists(os.path.join(path, 'dpkg')) and 'dpkg' not in pkgListFiles:
                fd, path = tempfile.mkstemp(suffix='.txt', prefix="%s - tmp" % _('dpkg - Package list'))
                fh = os.fdopen(fd, 'w')
                retval, stdout, stderr = fwbackups.execute('dpkg -l', env=self.environment, shell=True, stdoutfd=fh)
                pkgListFiles['dpkg'] = path
                fh.close()
        # We want to return a list of only the filenames
        return list(pkgListFiles.values())

    def createDiskInfo(self):
        """Print disk info to a file in tempdir"""
        fd, path = tempfile.mkstemp(suffix='.txt', prefix="%s - tmp" % _('Disk Information'))
        fh = os.fdopen(fd, 'w')
        retval, stdout, stderr = fwbackups.execute('fdisk -l', env=self.environment, shell=True, stdoutfd=fh)
        fh.close()
        return path

    def parseCommand(self):
        """Parse options to retrieve the correct command"""
        self.options = self.getOptions(self.config)
        if self.options['DestinationType'] == 'remote (ssh)':
            self.dest = os.path.join(self.getStagingFolder(), os.path.split(fwbackups.escapeQuotes(self.dest, 1))[1])
        if self.options['Engine'] == 'rsync':
            command = 'rsync -g -o -p -t -R'
            if self.options['Incremental']:
                command += ' -u --del'
            if self.options['Recursive']:
                command += ' -r'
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
            if self.options['Excludes'] is not None and self.options['Excludes'] != "":
                for i in self.options['Excludes'].split('\n'):
                    command += ' --exclude="%s"' % i
        elif self.options['Engine'] == 'tar':
            command = "tar rf '%s'" % fwbackups.escapeQuotes(self.dest, 1)
        elif self.options['Engine'] == 'tar.gz':
            # DON'T rfz - Can't use r (append) and z (gzip) together
            command = "tar cfz '%s'" % fwbackups.escapeQuotes(self.dest, 1)
        elif self.options['Engine'] == 'tar.bz2':
            # DON'T rfz - Can't use r (append) and j (bzip2) together
            command = "tar cfj '%s'" % fwbackups.escapeQuotes(self.dest, 1)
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
        if self.options['Excludes']:
            for i in self.options['Excludes'].split('\n'):
                command += ' --exclude="%s"' % i
        # Finally...
        return command

    def addListFilesToBackup(self, pkgListfiles, command, engine, paths):
        """Adds the pkglist and diskinfo to the backup"""
        self.ifCancel()
        for file in pkgListfiles:
            paths.append(file)

    def deleteListFiles(self, pkgListfiles):
        """Delete the list files in the tempdir"""
        self.ifCancel()
        for file in pkgListfiles:
            os.remove(file)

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
        import paramiko
        import socket
        if thread.retval is True:
            self.logger.logmsg('DEBUG', _('Connecting to SFTP host {RemoteHost} succeeded.').format(RemoteHost=self.options['RemoteHost']))
            return True
        else:
            if thread.exception is None:
                self.logger.logmsg('ERROR', _('Connecting succeeded, but the SFTP destination path "%s" is not a folder.' % self.options['RemoteFolder']))
            if isinstance(thread.exception, paramiko.AuthenticationException):
                self.logger.logmsg('ERROR', _('A connection was established, but authentication ' +
                                            'failed. Please verify the username and password ' +
                                            'and try again.'))
            elif isinstance(thread.exception, socket.timeout):
                self.logger.logmsg('ERROR', _('A connection to the server has timed out. ' +
                                            'Please verify your settings and try again.'))
            elif isinstance(thread.exception, socket.gaierror) or isinstance(thread.exception, socket.error):
                self.logger.logmsg('ERROR', _('A connection to the server could not be established.\n' +
                                            'Error %(a)s: %(b)s' % {'a': type(thread.exception), 'b': str(thread.exception)} +
                                            '\nPlease verify your settings and try again.'))
            elif isinstance(thread.exception, paramiko.SSHException):
                self.logger.logmsg('ERROR', _('A connection to the server could not be established ' +
                                            'because an error occurred: %s' % str(thread.exception) +
                                            '\nPlease verify your settings and try again.'))
            elif isinstance(thread.exception, IOError):
                self.logger.logmsg('ERROR', _('The backup destination was either not ' +
                                            'found or it cannot be written to due to insufficient permissions.'))
            # push actual error to logs
            import traceback
            tracebackText = ''.join(traceback.format_exception(thread.exception))
            self.logger.logmsg('DEBUG', _('Connecting to SFTP server {RemoteHost} failed:').format(RemoteHost=self.options['RemoteHost']) + "\n" + tracebackText)

            return False

    def backupPaths(self, paths, command):
        """Does the actual copying dirty work"""
        # this is in common
        self._current = 0
        if len(paths) == 0:
            return True
        self._total = len(paths)
        self._status = BackupStatus.BACKING_UP
        wasAnError = False
        if self.options['Engine'] == 'tar':
            if constants.MSWINDOWS:
                self.logger.logmsg('INFO', _('Using %s on Windows: Cancel function will only take effect after a path has been completed.' % self.options['Engine']))
                import tarfile
                fh = tarfile.open(self.dest, 'w')
                for path in paths:
                    self.ifCancel()
                    self._current += 1
                    self.logger.logmsg('DEBUG', _('Backing up path %(a)i/%(b)i: %(c)s' % {'a': self._current, 'b': self._total, 'c': path}))
                    fh.add(path, recursive=self.options['Recursive'])
                fh.close()
            else:  # not constants.MSWINDOWS
                for path in paths:
                    path = fwbackups.escapeQuotes(path, 1)
                    self.ifCancel()
                    self._current += 1
                    self.logger.logmsg('DEBUG', _("Running command: nice -n %(a)i %(b)s '%(c)s'" % {'a': self.options['Nice'], 'b': command, 'c': path}))
                    sub = fwbackups.executeSub("nice -n %i %s '%s'" % (self.options['Nice'], command, path), env=self.environment, shell=True)
                    self.pids.append(sub.pid)
                    self.logger.logmsg('DEBUG', _('Starting subprocess with PID %s') % sub.pid)
                    # track stdout
                    errors = []
                    os.set_blocking(sub.stderr.fileno(), False)
                    while sub.poll() in ["", None]:
                        time.sleep(0.01)
                        data = sub.stderr.readline()
                        if data:
                            errors += data
                    errors += sub.stderr.readlines()
                    self.pids.remove(sub.pid)
                    retval = sub.poll()
                    self.logger.logmsg('DEBUG', _('Subprocess with PID %(a)s exited with status %(b)s' % {'a': sub.pid, 'b': retval}))
                    # Something wrong?
                    if retval != constants.EXIT_STATUS_OK:
                        wasAnError = True
                        self.logger.logmsg('ERROR', 'An error occurred while backing up path \'%s\'.\nPlease check the error output below to determine if any files are incomplete or missing.' % str(path))
                        self.logger.logmsg('ERROR', _('Process exited with status %(a)s. Errors: %(b)s' % {'a': str(retval), 'b': ''.join(errors)}))

        elif self.options['Engine'] == 'tar.gz':
            self._total = 1
            if constants.MSWINDOWS:
                self.logger.logmsg('INFO', _('Using %s on Windows: Cancel function will only take effect after a path has been completed.' % self.options['Engine']))
                import tarfile
                fh = tarfile.open(self.dest, 'w:gz')
                for path in paths:
                    self._current += 1
                    self.ifCancel()
                    self.logger.logmsg('DEBUG', _('Backing up path %(a)i/%(b)i: %(c)s' % {'a': self._current, 'b': self._total, 'c': path}))
                    fh.add(path, recursive=self.options['Recursive'])
                    self.logger.logmsg('DEBUG', _('Adding path `%s\' to the archive' % path))
                fh.close()
            else:  # not constants.MSWINDOWS
                self._current = 1
                escapedPaths = [fwbackups.escapeQuotes(i, 1) for i in paths]
                # This is a fancy way for getting i = "'one' 'two' 'three'"
                path = "'%s'" % "' '".join(escapedPaths)
                self.logger.logmsg('INFO', _('Using %s: Must backup all paths at once - Progress notification will be disabled.' % self.options['Engine']))
                self.logger.logmsg('DEBUG', _('Backing up path %(a)i/%(b)i: %(c)s') % {'a': self._current, 'b': self._total, 'c': path.replace("'", '')})
                self.logger.logmsg('DEBUG', _("Running command: nice -n %(a)i %(b)s %(c)s" % {'a': self.options['Nice'], 'b': command, 'c': path}))
                # Don't wrap i in quotes; we did this above already when mering the paths
                sub = fwbackups.executeSub("nice -n %i %s %s" % (self.options['Nice'], command, path), env=self.environment, shell=True)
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
                self.logger.logmsg('DEBUG', _('Subprocess with PID %(a)s exited with status %(b)s' % {'a': sub.pid, 'b': retval}))
                # Something wrong?
                if retval != constants.EXIT_STATUS_OK:
                    wasAnError = True
                    self.logger.logmsg('ERROR', 'An error occurred while backing up path \'%s\'.\nPlease check the error output below to determine if any files are incomplete or missing.' % str(path))
                    self.logger.logmsg('ERROR', _('Process exited with status %(a)s. Errors: %(b)s' % {'a': str(retval), 'b': ''.join(errors)}))

        elif self.options['Engine'] == 'tar.bz2':
            self._total = 1
            if constants.MSWINDOWS:
                self.logger.logmsg('INFO', _('Using %s on Windows: Cancel function will only take effect after a path has been completed.' % self.options['Engine']))
                import tarfile
                fh = tarfile.open(self.dest, 'w:bz2')
                for path in paths:
                    self._current += 1
                    self.ifCancel()
                    self.logger.logmsg('DEBUG', _('Backing up path %(a)i/%(b)i: %(c)s' % {'a': self._current, 'b': self._total, 'c': path}))
                    fh.add(path, recursive=self.options['Recursive'])
                    self.logger.logmsg('DEBUG', _('Adding path `%s\' to the archive' % path))
                fh.close()
            else:  # not constants.MSWINDOWS
                self._current = 1
                escapedPaths = [fwbackups.escapeQuotes(i, 1) for i in paths]
                # This is a fancy way for getting i = "'one' 'two' 'three'"
                path = "'%s'" % "' '".join(escapedPaths)
                self.logger.logmsg('INFO', _('Using %s: Must backup all paths at once - Progress notification will be disabled.' % self.options['Engine']))
                self.logger.logmsg('DEBUG', _('Backing up path %(a)i/%(b)i: %(c)s') % {'a': self._current, 'b': self._total, 'c': path})
                self.logger.logmsg('DEBUG', _("Running command: nice -n %(a)i %(b)s %(c)s" % {'a': self.options['Nice'], 'b': command, 'c': path}))
                # Don't wrap i in quotes; we did this above already when mering the paths
                sub = fwbackups.executeSub("nice -n %i %s %s" % (self.options['Nice'], command, path), env=self.environment, shell=True)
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
                self.logger.logmsg('DEBUG', _('Subprocess with PID %(a)s exited with status %(b)s' % {'a': sub.pid, 'b': retval}))
                # Something wrong?
                if retval != constants.EXIT_STATUS_OK:
                    wasAnError = True
                    self.logger.logmsg('ERROR', 'An error occurred while backing up path \'%s\'.\nPlease check the error output below to determine if any files are incomplete or missing.' % str(path))
                    self.logger.logmsg('ERROR', _('Process exited with status %(a)s. Errors: %(b)s' % {'a': str(retval), 'b': ''.join(errors)}))

        elif self.options['Engine'] == 'rsync':
            # in this case, self.{folderdest,dest} both need to be created
            if self.options['DestinationType'] == 'remote (ssh)':
                client, sftpClient = sftp.connect(self.options['RemoteHost'], self.options['RemoteUsername'], self.options['RemotePassword'], self.options['RemotePort'])
                self.logger.logmsg('DEBUG', _('Connected to SFTP server {RemoteHost}; backing up paths directly to remote host.').format(RemoteHost=self.options['RemoteHost']))
                uploaded = {}
                if not wasAnError:
                    for path in paths:
                        if self.toCancel:
                            # Check if we need to cancel in between paths
                            # If so, break and close the SFTP session
                            # Immediately after, self.ifCancel() is run.
                            break
                        self._current += 1
                        self.logger.logmsg('DEBUG', _('Backing up path %(a)i/%(b)i: %(c)s') % {'a': self._current, 'b': self._total, 'c': path})
                        # a missing path was already reported by checkPaths(); put() skips it
                        try:
                            sent = sftp.put(sftpClient, path, os.path.normpath(self.options['RemoteFolder'] + os.sep + os.path.basename(self.dest) + os.sep + os.path.dirname(path)), symlinks=not self.options['FollowLinks'], excludes=self.options['Excludes'].split('\n'), stats=uploaded)
                            if not sent and os.path.exists(path):
                                raise IOError(_('It is not a file or folder, or the folder for it could not be created on the server.'))
                        except (IOError, os.error) as error:
                            # Carry on with the other paths, but the backup is incomplete
                            wasAnError = True
                            self.logger.logmsg('ERROR', _("Could not upload all of path `%(a)s' to the server:\n%(b)s") % {'a': path, 'b': error})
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
                    if constants.MSWINDOWS:
                        # let's deal with real paths
                        self.logger.logmsg('DEBUG', _('Backing up path %(a)i/%(b)i: %(c)s' % {'a': self._current, 'b': self._total, 'c': path}))
                        shutil_modded.copytree_fullpaths(path, self.dest)
                    else:  # not constants.MSWINDOWS; UNIX/OS X can call rsync binary
                        path = fwbackups.escapeQuotes(path, 1)
                        self.logger.logmsg('DEBUG', _("Running command: nice -n %(a)i %(b)s %(c)s '%(d)s'" % {'a': self.options['Nice'], 'b': command, 'c': path, 'd': fwbackups.escapeQuotes(self.dest, 1)}))
                        sub = fwbackups.executeSub("nice -n %i %s '%s' '%s'" % (self.options['Nice'], command, path, fwbackups.escapeQuotes(self.dest, 1)), env=self.environment, shell=True)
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
                        self.logger.logmsg('DEBUG', _('Subprocess with PID %(a)s exited with status %(b)s' % {'a': sub.pid, 'b': retval}))
                        # Something wrong?
                        if retval != constants.EXIT_STATUS_OK:
                            wasAnError = True
                            self.logger.logmsg('ERROR', 'An error occurred while backing up path \'%s\'.\nPlease check the error output below to determine if any files are incomplete or missing.' % str(path))
                            self.logger.logmsg('ERROR', _('Process exited with status %(a)s. Errors: %(b)s' % {'a': str(retval), 'b': ''.join(errors)}))

        self.ifCancel()
        # A test is included to ensure sure the archive actually exists, as if
        # wasAnError = True the archive might not even exist.
        if self.options['Engine'].startswith('tar') and self.options['DestinationType'] == 'remote (ssh)':
            if not os.path.exists(self.dest):
                self.logger.logmsg('WARNING' if wasAnError else 'ERROR', _("Could not sent backup archive to remote server because temporary destination '{dest}' was not found").format(dest=self.dest))
                wasAnError = True
            else:
                self.logger.logmsg('DEBUG', _('Sending files to server via SFTP'))
                self._status = BackupStatus.SENDING_TO_REMOTE
                client, sftpClient = sftp.connect(self.options['RemoteHost'], self.options['RemoteUsername'], self.options['RemotePassword'], self.options['RemotePort'])
                try:
                    uploaded = {}
                    if not sftp.put(sftpClient, self.dest, self.options['RemoteFolder'], stats=uploaded):
                        raise IOError(_('The destination folder on the server could not be used.'))
                    self.logger.logmsg('INFO', _('Uploaded the archive to the server: %(local)s sent, %(remote)s received') % {
                        'local': diagnostics.format_size(uploaded.get('localBytes', 0)),
                        'remote': diagnostics.format_size(uploaded.get('remoteBytes', 0))})
                    os.remove(self.dest)
                except BaseException as error:
                    import sys
                    import traceback
                    wasAnError = True
                    self.logger.logmsg('ERROR', _('Could not upload the archive to the server: %s') % error)
                    (etype, value, tb) = sys.exc_info()
                    self.logger.logmsg('DEBUG', ''.join(traceback.format_exception(etype, value, tb)))
                sftpClient.close()
                client.close()

        # finally, we do this
        self._current = self._total
        time.sleep(1)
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
        self.dest = os.path.join(self.options['Destination'], "%s-%s-%s" % (_('Backup'), _('OneTime'), date))
        # IF tar || tar.gz, add .tar || tar.gz respectively to the dest since
        # the dest is to be a file, not a folder...
        if self.options['Engine'] == 'tar':
            self.dest += '.tar'
        elif self.options['Engine'] == 'tar.gz':
            self.dest += '.tar.gz'
        elif self.options['Engine'] == 'tar.bz2':
            self.dest += '.tar.bz2'

    def start(self):
        """One-time backup"""
        startTime = time.time()
        self.logDiagnostics('one-time')
        paths = self.parsePaths(self.config)
        if not paths:
            self.logger.logmsg('WARNING', _('There are no paths to backup!'))
            return False
        pathsReadable = self.checkPaths(paths)

        if self.options['DestinationType'] == 'remote (ssh)':  # check if server settings are OK
            if not self.checkRemoteServer():
                return False

        if self.options['PkgListsToFile']:
            pkgListfiles = self.createPkgLists()
        else:
            pkgListfiles = []
        if self.options['DiskInfoToFile']:
            pkgListfiles.append(self.createDiskInfo())

        if not (self.options['Engine'] == 'rsync' and self.options['Incremental']) and \
                not self.options['DestinationType'] == 'remote (ssh)':
            if not self.prepareDestinationFolder(self.options['Destination']):
                return False
            if os.path.exists(self.dest):
                self.logger.logmsg('WARNING', _('`%s\' exists and will be overwritten.') % self.dest)
                shutil_modded.rmtree(self.dest, onerror=self.onError)
        self.ifCancel()
        self.logDestinationDiagnostics()
        self.ifCancel()

        command = self.parseCommand()
        self.addListFilesToBackup(pkgListfiles, command, self.options['Engine'], paths)

        # Now that the paths & commands are set up...
        retval = self.backupPaths(paths, command) and pathsReadable

        self.deleteListFiles(pkgListfiles)
        self.ifCancel()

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
        self.dest = os.path.join(self.options['Destination'], "%s-%s-%s" % (_('Backup'), self.config.getSetName(), self.date))
        # set-specific options
        # IF tar || tar.gz, add .tar || tar.gz respectively to the dest since
        # the dest is to be a file, not a folder...
        if self.options['Engine'] == 'tar':
            self.dest += '.tar'
        elif self.options['Engine'] == 'tar.gz':
            self.dest += '.tar.gz'
        elif self.options['Engine'] == 'tar.bz2':
            self.dest += '.tar.bz2'

    def getOptions(self, config, forceEnabled=False):
        """Subclass getOptions to handle options only in Set configs"""
        def _bool(value):
            return value in [1, '1', True, 'True']
        options = BackupOperation.getOptions(self, config)
        options['Enabled'] = forceEnabled or _bool(options['Enabled'])
        options['Incremental'] = _bool(options['Incremental'])
        options['OldToKeep'] = int(float(options['OldToKeep']))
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
            self.logger.logmsg('ERROR', _('Process exited with status %(a)s. Errors: %(b)s' % {'a': str(retval), 'b': ''.join(errors)}))

    def removeOldBackups(self):
        """Get list of old backups and remove them"""
        # get listing, local or remote
        if self.options['DestinationType'] == 'remote (ssh)':
            client, sftpClient = sftp.connect(self.options['RemoteHost'], self.options['RemoteUsername'], self.options['RemotePassword'], self.options['RemotePort'])
            listing = sftpClient.listdir(self.options['RemoteFolder'])
        else:
            listing = os.listdir(self.options['Destination'])
        oldbackups = []
        for path in sorted(listing):
            backupPrefix = '%s-%s-' % (_('Backup'), self.config.getSetName())
            if path.startswith(backupPrefix):
                oldbackups.append(path)
        # ...And remove them.
        oldbackups.reverse()
        removed = 0
        if self.options['DestinationType'] == 'remote (ssh)':
            for path in oldbackups[self.options['OldToKeep']:]:
                removed += 1
                remoteBackup = os.path.join(self.options['RemoteFolder'], path)
                self.logger.logmsg('DEBUG', _('Removing old backup `%(a)s\' on %(b)s') % {'a': remoteBackup, 'b': self.options['RemoteHost']})
                sftp.remove(sftpClient, remoteBackup)
            sftpClient.close()
            client.close()
        else:
            if self.options['Engine'] == 'rsync' and self.options['Incremental'] and oldbackups:
                for path in oldbackups[:-1]:
                    removed += 1
                    self.logger.logmsg('DEBUG', _('Removing old backup `%s\'') % path)
                    path = os.path.join(self.options['Destination'], path)
                    shutil_modded.rmtree(path, onerror=self.onError)
                oldIncrementalBackup = os.path.join(self.options['Destination'], oldbackups[-1])
                if not oldIncrementalBackup.endswith('.tar') and not oldIncrementalBackup.endswith('.tar.gz') and \
                        not oldIncrementalBackup.endswith('.tar.bz2'):  # oldIncrementalBackup = rsync
                    self.logger.logmsg('DEBUG', _('Moving  `%s\' to `%s\'') % (oldIncrementalBackup, self.dest))
                    shutil_modded.move(oldIncrementalBackup, self.dest)
                else:  # source = is not a rsync backup - remove it and start fresh
                    self.logger.logmsg('DEBUG', _('`%s\' is not an rsync backup - removing.') % oldIncrementalBackup)
                    shutil_modded.rmtree(oldIncrementalBackup, onerror=self.onError)
                    removed += 1
            else:
                for path in oldbackups[self.options['OldToKeep']:]:
                    removed += 1
                    self.logger.logmsg('DEBUG', _('Removing old backup `%s\'') % path)
                    path = os.path.join(self.options['Destination'], path)
                    shutil_modded.rmtree(path, onerror=self.onError)
        self.logger.logmsg('INFO', _('Old backups: %(removed)i removed, %(kept)i kept') % {'removed': removed, 'kept': len(oldbackups) - removed})

    def start(self):
        """Start the backup process. Should be called after executing user command."""
        if not self.options['Enabled']:  # set is disabled
            return True

        self.logger.logmsg('INFO', _('Starting automatic backup operation of set `%s\'') % self.config.getSetName())
        startTime = time.time()
        self.logDiagnostics(self.trigger)

        if self.options["CommandBefore"]:
            self._status = BackupStatus.EXECING_USER_COMMAND
            # Find tokens and substitute them
            tokenized_command = self.tokens_replace(self.options["CommandBefore"], self.date)
            self.execute_user_command(1, tokenized_command)

        try:
            # Get the list of paths...
            paths = self.parsePaths(self.config)
            if not paths:
                self.logger.logmsg('WARNING', _('There are no paths to backup!'))
                return False
            pathsReadable = self.checkPaths(paths)

            self.ifCancel()

            if self.options['DestinationType'] == 'remote (ssh)':  # check if server settings are OK
                if not self.checkRemoteServer():
                    return False

            self._status = BackupStatus.CLEANING_OLD
            if not (self.options['Engine'] == 'rsync' and self.options['Incremental']) and \
                    not self.options['DestinationType'] == 'remote (ssh)':
                if not self.prepareDestinationFolder(self.options['Destination']):
                    return False
                if not (self.options['Engine'] == 'rsync' and self.options['Incremental']) \
                        and os.path.exists(self.dest):
                    self.logger.logmsg('WARNING', _('`%s\' exists and will be overwritten.') % self.dest)
                    shutil_modded.rmtree(self.dest, onerror=self.onError)
            self.ifCancel()

            # Remove old stuff
            self.removeOldBackups()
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
                pkgListfiles.append(self.createDiskInfo())
            self.ifCancel()
            command = self.parseCommand()
            self.addListFilesToBackup(pkgListfiles, command, self.options['Engine'], paths)
            # Now that the paths & commands are set up...
            retval = self.backupPaths(paths, command) and pathsReadable
            self.deleteListFiles(pkgListfiles)

            if self.options['DestinationType'] == 'local':
                try:
                    octal_permissions = 0o700 if os.path.isdir(self.dest) else 0o600
                    os.chmod(self.dest, octal_permissions)
                except BaseException:
                    pass  # might be ntfs

        # Exception handlers in FuncAsThread() must return retval same values
        except SystemExit:
            # cancelled; the only time we skip the after command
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

        if self.options["CommandAfter"]:
            self._status = BackupStatus.EXECING_USER_COMMAND
            # Find tokens and substitute them
            tokenized_command = self.tokens_replace(self.options["CommandAfter"], self.date, retval)
            self.execute_user_command(2, tokenized_command)

        # All done!
        self.logSummary(startTime)
        self.logger.logmsg('INFO', _("Finished automatic backup operation of set '%s'") % self.config.getSetName())
        return retval
