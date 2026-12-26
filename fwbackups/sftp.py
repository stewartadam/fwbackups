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
Functions for operations on remote computers
"""
import os
import re
import stat
import threading
import traceback

from fwbackups import OperationCancelled, filecopy, sshclient
from fwbackups.i18n import _

# For the callers of the functions here
from fwbackups.sshclient import AuthenticationError, SSHError


class UploadError(IOError):
    """Raised when one or more files could not be uploaded. `errors` is a list
    with one message per file."""
    def __init__(self, errors):
        IOError.__init__(self, '\n'.join(errors))
        self.errors = errors


class DownloadError(IOError):
    """Raised when one or more files could not be downloaded. `errors` is a list
    with one message per file."""
    def __init__(self, errors):
        IOError.__init__(self, '\n'.join(errors))
        self.errors = errors


# How many files to transfer at once. Each small file takes several requests to
# the server, one after the other, so most of the time is spent on waiting.
PARALLEL_TRANSFERS = 32


class _Step:
    """Something to do once all its parts are done, such as removing a folder
    after what is in it. It is a part of its parent, which can be None."""

    def __init__(self, parent, function, args):
        self.parent = parent
        self.function = function
        self.args = args
        self.parts = 0


class _Tasks:
    """Runs functions in several threads. They can add more, and those run
    first: then a folder is finished before the next one is listed, instead of
    keeping the whole tree in memory."""

    def __init__(self):
        self._changed = threading.Condition()
        self._waiting = []
        self._running = 0
        self._threads = 0
        self._error = None

    def step(self, parent, function, *args):
        """Returns a step that runs function(*args) after its parts. Add at
        least one with add()."""
        if parent:
            with self._changed:
                parent.parts += 1
        return _Step(parent, function, args)

    def add(self, step, function, *args):
        """Runs function(*args) as soon as possible, as a part of step unless
        that is None"""
        with self._changed:
            if self._error:
                return
            if step:
                step.parts += 1
            self._waiting.append((step, function, args))
            if self._threads < min(PARALLEL_TRANSFERS, self._running + len(self._waiting)):
                self._threads += 1
                threading.Thread(target=self._work, daemon=True).start()
            self._changed.notify()

    def finish(self):
        """Waits until everything has run. If a function raises an error, what
        didn't start yet is left out, and the error is raised here."""
        with self._changed:
            while self._threads:
                self._changed.wait()
            if self._error:
                raise self._error

    def _work(self):
        while True:
            with self._changed:
                while not self._waiting:
                    if not self._running:  # nobody is left to add something
                        self._threads -= 1
                        self._changed.notify_all()
                        return
                    self._changed.wait()
                step, function, args = self._waiting.pop()
                self._running += 1
            try:
                function(*args)
                while step and self._isDone(step):
                    step.function(*step.args)
                    step = step.parent
            except BaseException as error:  # noqa: BLE001 - raised in finish(), also when cancelled
                with self._changed:
                    self._error = self._error or error
                    self._waiting.clear()
            with self._changed:
                self._running -= 1
                if not self._running:
                    self._changed.notify_all()

    def _isDone(self, step):
        """Takes note that a part of step is done. Returns True if it was the
        last one."""
        with self._changed:
            step.parts -= 1
            return not step.parts


def _raiseOnce(function):
    """Returns a function that calls the given one until that raises an error,
    and from then on only raises the same error. So when a transfer is cancelled,
    that is logged once and not by each thread."""
    lock = threading.Lock()
    raised = []

    def call():
        with lock:
            if not raised:
                try:
                    function()
                except BaseException as error:  # noqa: BLE001 - raised below, also when cancelled
                    raised.append(error)
            if raised:
                raise raised[0]

    return call


_statsLock = threading.Lock()


def _upload(sftp, src, dst, stats=None):
    """Uploads the local file src to the remote path dst. Raises an IOError if the
    remote file is smaller than the local one afterwards. If stats is a
    dictionary, the file is counted in its 'files', 'localBytes' and
    'remoteBytes' entries."""
    attributes = sftp.put(src, dst)
    if stats is not None:
        size = os.path.getsize(src)
        with _statsLock:
            stats['files'] = stats.get('files', 0) + 1
            stats['localBytes'] = stats.get('localBytes', 0) + size
            stats['remoteBytes'] = stats.get('remoteBytes', 0) + (attributes.st_size or 0)
    return attributes


def connect(host, username, password, port=None, timeout=120):
    """Opens a SSH connection and returns the client and the SFTP client. The
    user's ~/.ssh/config applies. Raises an AuthenticationError if the server
    doesn't let us in, an OSError if it can't be reached, or a SSHError."""
    return sshclient.connect(host, username, password, port, timeout)


def exists(sftp, path):
    """Determines if path on remote host exists"""
    try:
        sftp.stat(path)
        return True
    except OSError:
        return False


def isFolder(sftp, path):
    """Determines if path on remote host is a folder"""
    if not exists(sftp, path):
        return False
    try:
        mode = sftp.lstat(path).st_mode
    except OSError:
        mode = 0  # so below returns False
    return stat.S_ISDIR(mode)


def mkdir_p(sftp, folder):
    """Creates a folder, and all its parents, on the remote server"""
    path = os.path.dirname(folder)
    if not exists(sftp, path):
        mkdir_p(sftp, path)
    if not exists(sftp, folder):
        sftp.mkdir(folder)
    return True


def _lstat(sftp, path):
    """Returns the attributes of what is at path on the server, or None"""
    try:
        return sftp.lstat(path)
    except FileNotFoundError:
        return None


def _makeWritable(sftp, folder, mode):
    """Gives us full access to a folder on the server that has the given mode. A
    backup of a read-only folder is read-only too."""
    if mode & stat.S_IRWXU != stat.S_IRWXU:
        sftp.chmod(folder, stat.S_IMODE(mode) | stat.S_IRWXU)


def createPrivateFile(sftp, path):
    """Creates an empty file on the server that only its owner can access.
    Uploading to it afterwards doesn't change its permissions."""
    sftp.create(path)
    sftp.chmod(path, stat.S_IRUSR | stat.S_IWUSR)


def createPrivateFolder(sftp, path):
    """Creates a folder on the server that only its owner can access. If it
    exists, only its permissions are changed."""
    if not exists(sftp, path):
        sftp.mkdir(path, stat.S_IRWXU)
    sftp.chmod(path, stat.S_IRWXU)


def remove(sftp, path):
    """Removes file or folder path from the server"""
    if not exists(sftp, path):
        return False
    if isFolder(sftp, path):
        return rmtree(sftp, path)
    else:
        return sftp.remove(path)


def rmtree(sftp, folder):
    """Remove folder on remote host recursively"""
    tasks = _Tasks()

    def removeFolder(folder, step):
        _makeWritable(sftp, folder, sftp.lstat(folder).st_mode)
        for name in sftp.listdir(folder):
            tasks.add(step, removeItem, os.path.join(folder, name), step)

    def removeItem(path, parent):
        if isFolder(sftp, path):
            step = tasks.step(parent, sftp.rmdir, path)
            tasks.add(step, removeFolder, path, step)
        else:
            sftp.remove(path)

    step = tasks.step(None, sftp.rmdir, folder)
    tasks.add(step, removeFolder, folder, step)
    tasks.finish()


def receive(sftp, src, dst, attributeErrors=None, checkCancel=None, checkPath=None, skipped=None):
    """Calls recieveFile or recieveFolder depending on 'src' (remote).

    A single file is an archive with a whole backup, so only the user can access
    it. Files and folders in a folder get the permissions and modification dates
    that they have on the server. If some can't be set, the data is still there,
    so that isn't an error: a message for each file or folder is added to the
    list attributeErrors, if there is one.

    checkCancel, if any, is called again and again. It can raise
    OperationCancelled to stop, and then the file that was being downloaded is
    removed. checkPath, if any, is called with the local path of everything in a
    folder. It can raise an OSError to leave that out, or return False if that is
    not an error. Sockets, pipes and devices in a folder are left out, and their
    paths are added to the list skipped, if there is one."""
    if not exists(sftp, src):
        return False
    if isFolder(sftp, src):
        return receiveFolder(sftp, src, dst, attributeErrors, checkCancel, checkPath, skipped)
    else:
        return receiveFile(sftp, src, dst, attributeErrors, checkCancel=checkCancel)


def _receiveAttributes(sftp, src, dst, attributeErrors):
    """Copies the permissions and dates of src (remote) to dst (local). If one
    of them can't be set, the other one still is."""
    reasons = []
    try:
        info = sftp.stat(src)
        # A server doesn't have to send these
        if info.st_mtime is not None:
            try:
                os.utime(dst, (info.st_atime, info.st_mtime))
            except OSError as reason:
                reasons.append(str(reason))
        if info.st_mode is not None:
            os.chmod(dst, stat.S_IMODE(info.st_mode))
    except OSError as reason:
        reasons.append(str(reason))
    if reasons and attributeErrors is not None:
        attributeErrors.append('%s --> %s: %s' % (src, dst, '; '.join(reasons)))


def receiveFile(sftp, src, dst, attributeErrors=None, mode=None, checkCancel=None):
    """Gets src (remote) to dst (local). dst may be a specific filename or a
       folder. mode has the permissions of src: nobody gets more access than
       that, also not during the download. Without it, dst stays private and
       doesn't get the attributes of src. See receive() for attributeErrors and
       checkCancel."""
    if os.path.isdir(dst):
        # Use same filename
        dst = os.path.join(dst, os.path.basename(src))
    if os.path.lexists(dst):
        filecopy.makePrivate(dst, mode or 0)
    else:
        os.close(os.open(dst, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    try:
        sftp.get(src, dst, checkCancel)
    except OperationCancelled:
        os.remove(dst)  # it is cut off
        raise
    if mode is not None:
        _receiveAttributes(sftp, src, dst, attributeErrors)
    return True


def receiveFolder(sftp, src, dst, attributeErrors=None, checkCancel=None, checkPath=None, skipped=None):
    """Gets the contents of src (remote) to dst (local). Symbolic links stay
       links. Everything is attempted; if anything failed, a DownloadError
       listing it is raised at the end. dst keeps its own permissions, because
       it can be any folder that the user chose. See receive() for
       attributeErrors, checkCancel, checkPath and skipped."""
    errors = []
    tasks = _Tasks()
    if checkCancel is not None:
        checkCancel = _raiseOnce(checkCancel)

    def attempt(src, dst, function, *args):
        try:
            function(src, dst, *args)
        except OSError as reason:
            # carry on with the rest
            errors.append('%s --> %s: %s' % (src, dst, reason))

    def receiveContents(src, dst, step):
        for name in sftp.listdir(src):
            if checkCancel is not None:
                checkCancel()
            if name in ('', os.curdir, os.pardir) or '/' in name or os.sep in name:
                # Not a name that a folder can contain. A malicious server could use
                # one like `../name' to write outside of the folder to restore to.
                errors.append(_("The server sent the unsafe file name `%(name)s' for folder `%(folder)s'. It was not restored.") % {
                    'name': name, 'folder': src})
                continue
            tasks.add(step, attempt, os.path.join(src, name), os.path.join(dst, name), receiveItem, step)

    def receiveItem(src, dst, parent):
        if checkCancel is not None:
            checkCancel()
        if checkPath is not None and checkPath(dst) is False:
            return
        mode = sftp.lstat(src).st_mode
        if stat.S_ISLNK(mode):
            filecopy.symlink(os.fsdecode(sftp.readlink(src)), dst)
            return
        if not stat.S_ISDIR(mode) and not stat.S_ISREG(mode):
            # Downloading a pipe would wait forever
            if skipped is not None:
                skipped.append(src)
            return
        if os.path.islink(dst):
            # Such as from restoring an older backup. Replace the link: what
            # it points to can be outside of the folder to restore to.
            os.remove(dst)
        if stat.S_ISDIR(mode):
            if os.path.exists(dst):
                filecopy.makePrivate(dst, mode)
            else:
                os.mkdir(dst, 0o700)
            # The attributes come last: adding files changes the date, and isn't
            # possible if the folder is read-only
            step = tasks.step(parent, _receiveAttributes, sftp, src, dst, attributeErrors)
            tasks.add(step, attempt, src, dst, receiveContents, step)
        else:
            receiveFile(sftp, src, dst, attributeErrors, mode, checkCancel)

    if not os.path.exists(dst):
        os.mkdir(dst)
    # Also as a task: if it is cancelled in there, finish() waits for the others
    tasks.add(None, receiveContents, src, dst, None)
    tasks.finish()
    if errors:
        raise DownloadError(sorted(errors))
    return True


def _remoteTime(seconds):
    """Returns a time as the server stores it: the protocol has whole seconds, as
    unsigned 32-bit numbers"""
    return min(max(int(seconds), 0), 0xffffffff)


class AttributeCopier:
    """Gives uploaded files and folders the permissions and modification dates
    of the local ones. What the server refuses to set is listed in `errors`,
    one message for each file or folder: the data itself was uploaded.

    A folder has to wait until everything is uploaded: adding a file changes
    its date, and isn't possible if the folder is read-only."""

    def __init__(self, sftp):
        self.sftp = sftp
        self.folders = {}
        self.errors = []

    def copy(self, src, dst, info=None):
        """Copies the attributes of src (local) to dst (remote) right away. If
        the server refuses one of them, the other one is still set. info is what
        os.stat(src) returned, if that was called before."""
        reasons = []
        try:
            info = info or os.stat(src)
            try:
                self.sftp.chmod(dst, stat.S_IMODE(info.st_mode))
            except OSError as reason:
                reasons.append(str(reason))
            self.sftp.utime(dst, (_remoteTime(info.st_atime), _remoteTime(info.st_mtime)))
        except OSError as reason:
            reasons.append(str(reason))
        if reasons:
            self.errors.append('%s --> %s: %s' % (src, dst, '; '.join(reasons)))

    def addFolder(self, src, dst):
        """Remembers to copy the attributes of the folder src to dst"""
        self.folders[dst] = src

    def addParents(self, path, root, localRoot=''):
        """Remembers to copy the attributes of all folders that path is in.
        They are in the remote folder root under their full local path. On this
        computer, they are in localRoot."""
        parent = os.path.dirname(os.path.normpath(path))
        while parent != os.path.dirname(parent):
            self.addFolder(localRoot + parent, os.path.normpath(root + os.sep + parent))
            parent = os.path.dirname(parent)

    def finish(self, root):
        """Copy folder attributes, subfolders first. The backup directory
        must stay private even when it represents the source folder /."""
        for dst in sorted(self.folders, reverse=True):
            if os.path.normpath(dst) != os.path.normpath(root):
                self.copy(self.folders[dst], dst)
        self.folders = {}


def _translateExclude(pattern):
    """Returns the regular expression for the rsync pattern, without the
    slashes at its start and end"""
    if not re.search(r'[*?\[]', pattern):
        return re.escape(pattern)
    result = ''
    position = 0
    while position < len(pattern):
        # an escaped character, a character class, a wildcard or anything else
        token = re.compile(r'\\.|\[[!^]?\]?[^\]]*\]|\*+|.', re.DOTALL).match(pattern, position).group()
        position += len(token)
        if token.startswith('**'):
            result += '.*'
        elif token == '*':
            result += '[^/]*'
        elif token == '?':
            result += '[^/]'
        elif token.startswith('[') and len(token) > 1:
            negate = token[1] in '!^'
            characters = re.sub(r'[\\\[\]^&~|]', r'\\\g<0>', token[2 if negate else 1:-1])
            result += '(?!/)[%s%s]' % ('^' if negate else '', characters)
        elif token.startswith('\\') and len(token) > 1:
            result += re.escape(token[1])
        else:
            result += re.escape(token)
    return result


class Exclude:
    """A pattern for files and folders to leave out. It means the same as for
    rsync, which makes local backups: a pattern without a slash is compared to
    the name, one that starts with a slash to the full local path, and any
    other one to the end of the path. `*' and `?' don't match slashes, `**'
    does. With a slash at the end, only folders match. localRoot is a folder that
    stands for / in the paths to compare."""

    def __init__(self, pattern, localRoot=''):
        self.localRoot = localRoot
        # `folder/***' is the folder and everything in it
        withContents = pattern.endswith('/***')
        if withContents:
            pattern = pattern[:-len('/***')]
        self.foldersOnly = pattern.endswith('/')
        pattern = pattern.removesuffix('/')
        anchored = pattern.startswith('/')
        try:
            self.regex = re.compile('%s%s%s' % (
                '/' if anchored else '(?:.*/)?',
                _translateExclude(pattern.removeprefix('/')),
                '(?:/.*)?' if withContents else ''), re.DOTALL)
        except re.error:  # such as [z-a]
            self.regex = re.compile('(?!)')  # matches nothing

    def matches(self, path, isFolder):
        """Returns True if the absolute local path is to be left out"""
        return (isFolder or not self.foldersOnly) and self.regex.fullmatch(path.removeprefix(self.localRoot)) is not None


def _isExcluded(path, symlinks, excludes):
    """Returns True if the local path matches one of the Exclude objects"""
    path = os.path.normpath(path)
    isFolder = os.path.isdir(path) and not (symlinks and os.path.islink(path))
    return any(exclude.matches(path, isFolder) for exclude in excludes)


def put(sftp, src, dst, symlinks=False, excludes=(), stats=None, hidden=True, recursive=True, attributes=None, singleFilesystem=False, localRoot='', checkPath=None, skipped=None, update=False):
    """Transfers the local file or folder src to folder dst on the remote host.
    Returns False if src or dst cannot be used at all. Raises an UploadError
    (or the IOError from the transfer of a single file) if anything could not
    be uploaded; a folder is uploaded as far as possible first.

    excludes is a list of patterns, see Exclude. If hidden is False, hidden
    files and folders inside src are left out; src itself was asked for by
    name. If recursive is False, only the files directly in src are uploaded.
    If singleFilesystem is True, folders inside src that are on another
    filesystem are left empty, like rsync does; src itself can be on any.
    See _upload() for stats. If attributes is an AttributeCopier, permissions
    and dates are kept; call its finish() after the last upload. localRoot is a
    folder that stands for / in the excludes, if src is in there. checkPath, if
    any, is called with each path inside src. It can raise an OSError to leave it
    out, which counts as an error, or return False if that is not an error.
    Sockets, pipes, devices and broken links to follow are left out, and their
    paths are added to the list skipped, if there is one.

    If update is True, dst has an earlier copy: files with the same size and date
    there are not uploaded again, but counted in the 'unchanged' entry of stats.
    What was deleted from a folder here is deleted there too, except for files and
    folders that would be left out now: they stay, and so do the folders that they are
    in. That is what rsync does with --del. This needs attributes."""
    if update:
        folder = dst
        while not exists(sftp, folder):
            folder = os.path.dirname(folder)
        _makeWritable(sftp, folder, sftp.stat(folder).st_mode)
    mkdir_p(sftp, dst)
    if not isFolder(sftp, dst):
        return False
    excludes = [Exclude(pattern, localRoot) for pattern in excludes]
    if os.path.isdir(src) or (update and os.path.isfile(src)):
        putFolder(sftp, src, dst, symlinks, excludes, stats, hidden, recursive, attributes, singleFilesystem, checkPath, skipped, update)
    elif os.path.isfile(src):
        putFile(sftp, src, dst, symlinks, excludes, stats, attributes)
    else:
        return False
    return True


def _uploadWithAttributes(sftp, src, dst, stats, attributes):
    """Uploads the file src to the remote path dst, like _upload(), and copies
    its attributes unless attributes is None"""
    # If the file changes during the upload, its old date makes the next update
    # upload it again
    info = os.stat(src)
    try:
        _upload(sftp, src, dst, stats)
    except PermissionError:
        # Paths of a set can overlap, so a read-only file may already be there
        if attributes is None or not exists(sftp, dst):
            raise
        sftp.remove(dst)
        _upload(sftp, src, dst, stats)
    if attributes is not None:
        attributes.copy(src, dst, info)


def _updateFile(sftp, src, dst, stats, attributes, old):
    """Uploads the file src to the remote path dst, unless it is there already.
    old are the attributes of what is there, or None. It can't be a folder."""
    if old is not None:
        info = os.stat(src)
        if not stat.S_ISREG(old.st_mode):
            sftp.remove(dst)
        elif (old.st_size, old.st_mtime) == (info.st_size, _remoteTime(info.st_mtime)):
            if stat.S_IMODE(old.st_mode) != stat.S_IMODE(info.st_mode):
                attributes.copy(src, dst, info)
            if stats is not None:
                with _statsLock:
                    stats['unchanged'] = stats.get('unchanged', 0) + 1
            return
    _uploadWithAttributes(sftp, src, dst, stats, attributes)


def putFile(sftp, src, dst, symlinks=False, excludes=(), stats=None, attributes=None):
    """Moves src (local) to dst (remote). Assumes dst exists and is a folder.
    See put(), but excludes are Exclude objects."""
    if _isExcluded(src, symlinks, excludes):
        return
    # open sftp, upload then close
    if symlinks and os.path.islink(src):
        linkto = os.readlink(src)
        sftp.symlink(linkto, dst)
    else:
        _uploadWithAttributes(sftp, src, os.path.join(dst, os.path.basename(src)), stats, attributes)


def putFolder(sftp, src, dst, symlinks=False, excludes=(), stats=None, hidden=True, recursive=True, attributes=None, singleFilesystem=False, checkPath=None, skipped=None, update=False):
    """Copies src (local) to dst/[src] (remote). Folder dst must exist. Every
    file is attempted; if any failed, an UploadError listing them is raised at
    the end. See put(), but excludes are Exclude objects. To update an earlier copy,
    src can also be a file."""
    if _isExcluded(src, symlinks, excludes):
        return
    # Unless device is None, a folder on another device is created, but its
    # contents are left out
    device = os.stat(src).st_dev if singleFilesystem else None
    errors = []
    tasks = _Tasks()
    # What stays on the server although it was deleted here, with the folder it is in
    kept = set()

    def keep(dst):
        kept.update((dst, os.path.dirname(dst)))

    # old are the attributes of what is at dst, or None. Without update, that isn't
    # looked up and always None.
    def putContents(src, dst, old):
        if old is not None and not stat.S_ISDIR(old.st_mode):
            sftp.remove(dst)
            old = None
        if old is not None:
            _makeWritable(sftp, dst, old.st_mode)
        elif not exists(sftp, dst):
            sftp.mkdir(dst)
        if attributes is not None:
            attributes.addFolder(src, dst)
        if device is not None and os.stat(src).st_dev != device:
            return
        items = os.listdir(src)
        oldItems = sftp.listAttributes(dst) if old is not None else {}
        for item in items:
            if hidden or not item.startswith('.'):
                tasks.add(None, attempt, os.path.join(src, item), os.path.join(dst, item), putItem, oldItems.get(item))
        for item in oldItems.keys() - set(items):
            tasks.add(None, attempt, os.path.join(src, item), os.path.join(dst, item), removeItem, oldItems[item], None)

    def wasExcluded(src, isFolder):
        return any(exclude.matches(os.path.normpath(src), isFolder) for exclude in excludes)

    def removeItem(src, dst, old, parent):
        # parent is the step that removes the folder it is in, or None
        isFolder = stat.S_ISDIR(old.st_mode)
        # Like rsync's /*/ filter, non-recursive mode protects direct subfolders.
        # Their children are visited only when a file replaces the folder.
        skipFolder = not recursive and isFolder and parent is None
        if (not hidden and os.path.basename(src).startswith('.')) or skipFolder or wasExcluded(src, isFolder):
            keep(dst)
        elif isFolder:
            step = tasks.step(parent, attempt, src, dst, removeEmptied, old)
            tasks.add(step, attempt, src, dst, removeContents, old, step)
        else:
            sftp.remove(dst)

    def removeContents(src, dst, old, step):
        _makeWritable(sftp, dst, old.st_mode)
        for item, oldItem in sftp.listAttributes(dst).items():
            tasks.add(step, attempt, os.path.join(src, item), os.path.join(dst, item), removeItem, oldItem, step)

    def removeEmptied(src, dst, old):
        if dst not in kept:
            sftp.rmdir(dst)
            return
        keep(dst)
        if old.st_mode & stat.S_IRWXU != stat.S_IRWXU:
            sftp.chmod(dst, stat.S_IMODE(old.st_mode))

    def replaceFolder(src, dst, old):
        # Now src is a file or a link
        if dst in kept:
            raise OSError(_('The backup has a folder there with files that are excluded now'))
        putItem(src, dst, None)

    def putItem(src, dst, old):
        if _isExcluded(src, symlinks, excludes):
            return
        if checkPath is not None and (recursive or not os.path.isdir(src)) and checkPath(src) is False:
            return
        # at this point, excludes have been handled and we're ready to copy.
        if old is not None and stat.S_ISDIR(old.st_mode) and ((symlinks and os.path.islink(src)) or os.path.isfile(src)):
            step = tasks.step(None, attempt, src, dst, replaceFolder, old)
            # A directory-only pattern doesn't exclude its replacement file.
            # removeContents still checks each descendant before deleting it.
            folder = tasks.step(step, attempt, src, dst, removeEmptied, old)
            tasks.add(folder, attempt, src, dst, removeContents, old, folder)
            return
        if symlinks and os.path.islink(src):
            target = os.readlink(src)
            if old is not None:
                if stat.S_ISLNK(old.st_mode) and sftp.readlink(dst) == target:
                    return
                sftp.remove(dst)
            sftp.symlink(target, dst)
        elif os.path.isdir(src):
            if recursive:
                putContents(src, dst, old)
        elif os.path.isfile(src):
            _updateFile(sftp, src, dst, stats, attributes, old)
        elif os.path.lexists(src) and skipped is not None:
            skipped.append(src)

    def attempt(src, dst, function, *args):
        try:
            function(src, dst, *args)
        except OSError as reason:
            keep(dst)
            # don't halt the entire copy, just print the errors at the end
            errors.append('%s --> %s: %s' % (src, dst, reason))

    dst = os.path.join(dst, os.path.basename(src))
    tasks.add(None, attempt, src, dst, putContents if os.path.isdir(src) else putItem, _lstat(sftp, dst) if update else None)
    tasks.finish()
    if errors:
        raise UploadError(sorted(errors))


def testConnection(host, username, password, port, path):
    """Tests connecting to a SSH/SFTP connection with the supplied arguments.
    Returns True if connection was successful."""
    client, sftp = connect(host, username, password, port, timeout=10)
    try:
        return isFolder(sftp, path)
    finally:
        sftp.close()
        client.close()


def describeError(error, host):
    """Returns what to tell the user about an exception from connecting to a server
    or from testConnection(), as a title and a message"""
    if isinstance(error, AuthenticationError):
        return (_("Authentication failed"),
                _("A connection to '%s' was established, but authentication failed. Please verify the username and password and try again.") % host)
    if isinstance(error, TimeoutError):  # also an OSError
        return _("The server '%s' is not responding") % host, _("Please verify your settings and try again.")
    if isinstance(error, (OSError, SSHError)):
        return (_("A connection to '%s' could not be established") % host,
                _("Error: %s. Please verify your settings and try again.") % (str(error).rstrip('.') or type(error).__name__))
    return _("Unexpected error"), ''.join(traceback.format_exception(error))
