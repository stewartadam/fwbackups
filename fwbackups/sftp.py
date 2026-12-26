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

import paramiko

from fwbackups import filecopy, sshconfig
from fwbackups.i18n import _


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


def _upload(sftp, src, dst, stats=None):
    """Uploads the local file src to the remote path dst. paramiko compares the
    size of the remote file to the local one afterwards and raises an IOError
    if they differ. If stats is a dictionary, the file is counted in its
    'files', 'localBytes' and 'remoteBytes' entries."""
    attributes = sftp.put(src, dst)
    if stats is not None:
        stats['files'] = stats.get('files', 0) + 1
        stats['localBytes'] = stats.get('localBytes', 0) + os.path.getsize(src)
        stats['remoteBytes'] = stats.get('remoteBytes', 0) + (attributes.st_size or 0)
    return attributes


def connect(host, username, password, port=None, timeout=120):
    """Opens a SSH connection and returns the SFTP client object. The user's
    ~/.ssh/config applies, see sshconfig.resolve()."""
    host, username, port, keys = sshconfig.resolve(host, username, password, port)
    client = paramiko.SSHClient()
    client.load_system_host_keys()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(host, port, username, password, key_filename=keys, timeout=timeout)
    try:
        transport = client.get_transport()
        transport.use_compression(True)
    except BaseException:  # < v1.7.2 - no compression support
        pass
    sftp = client.open_sftp()
    return client, sftp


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


def createPrivateFile(sftp, path):
    """Creates an empty file on the server that only its owner can access.
    Uploading to it afterwards doesn't change its permissions."""
    with sftp.open(path, 'w'):
        pass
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
    mode = sftp.lstat(folder).st_mode
    if mode & stat.S_IRWXU != stat.S_IRWXU:
        # A backup of a read-only folder is read-only too: make it removable
        sftp.chmod(folder, stat.S_IMODE(mode) | stat.S_IRWXU)
    for name in sftp.listdir(folder):
        fullpath = os.path.join(folder, name)
        if isFolder(sftp, fullpath):
            rmtree(sftp, fullpath)
        else:
            sftp.remove(fullpath)
    sftp.rmdir(folder)


def receive(sftp, src, dst, attributeErrors=None, checkCancel=None, checkPath=None):
    """Calls recieveFile or recieveFolder depending on 'src' (remote).

    A single file is an archive with a whole backup, so only the user can access
    it. Files and folders in a folder get the permissions and modification dates
    that they have on the server. If some can't be set, the data is still there,
    so that isn't an error: a message for each file or folder is added to the
    list attributeErrors, if there is one.

    checkCancel, if any, is called again and again. It can raise SystemExit to
    stop, and then the file that was being downloaded is removed. checkPath, if
    any, is called with the local path of everything in a folder. It can raise an
    OSError to leave that out, or return False if that is not an error."""
    if not exists(sftp, src):
        return False
    if isFolder(sftp, src):
        return receiveFolder(sftp, src, dst, attributeErrors, checkCancel, checkPath)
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
        sftp.get(src, dst, callback=None if checkCancel is None else lambda received, total: checkCancel())
    except SystemExit:
        os.remove(dst)  # it is cut off
        raise
    if mode is not None:
        _receiveAttributes(sftp, src, dst, attributeErrors)
    return True


def receiveFolder(sftp, src, dst, attributeErrors=None, checkCancel=None, checkPath=None):
    """Gets the contents of src (remote) to dst (local). Symbolic links stay
       links. Everything is attempted; if anything failed, a DownloadError
       listing it is raised at the end. dst keeps its own permissions, because
       it can be any folder that the user chose. See receive() for
       attributeErrors, checkCancel and checkPath."""
    errors = []
    if not os.path.exists(dst):
        os.mkdir(dst)
    for name in sftp.listdir(src):
        if checkCancel is not None:
            checkCancel()
        if name in ('', os.curdir, os.pardir) or '/' in name or os.sep in name:
            # Not a name that a folder can contain. A malicious server could use
            # one like `../name' to write outside of the folder to restore to.
            errors.append(_("The server sent the unsafe file name `%(name)s' for folder `%(folder)s'. It was not restored.") % {
                'name': name, 'folder': src})
            continue
        src_abs = os.path.join(src, name)
        dst_abs = os.path.join(dst, name)
        try:
            if checkPath is not None and checkPath(dst_abs) is False:
                continue
            mode = sftp.lstat(src_abs).st_mode
            if stat.S_ISLNK(mode):
                filecopy.symlink(os.fsdecode(sftp.readlink(src_abs)), dst_abs)
                continue
            if os.path.islink(dst_abs):
                # Such as from restoring an older backup. Replace the link: what
                # it points to can be outside of the folder to restore to.
                os.remove(dst_abs)
            if stat.S_ISDIR(mode):
                if os.path.exists(dst_abs):
                    filecopy.makePrivate(dst_abs, mode)
                else:
                    os.mkdir(dst_abs, 0o700)
                try:
                    receiveFolder(sftp, src_abs, dst_abs, attributeErrors, checkCancel, checkPath)
                except DownloadError as error:
                    errors += error.errors
                # Only now: adding files changes the date, and isn't possible if
                # the folder is read-only
                _receiveAttributes(sftp, src_abs, dst_abs, attributeErrors)
            else:
                receiveFile(sftp, src_abs, dst_abs, attributeErrors, mode, checkCancel)
        except (OSError, paramiko.SFTPError) as reason:
            # carry on with the rest
            errors.append('%s --> %s: %s' % (src_abs, dst_abs, reason))
    if errors:
        raise DownloadError(errors)
    return True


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

    def copy(self, src, dst):
        """Copies the attributes of src (local) to dst (remote) right away. If
        the server refuses one of them, the other one is still set."""
        reasons = []
        try:
            info = os.stat(src)
            try:
                self.sftp.chmod(dst, stat.S_IMODE(info.st_mode))
            except OSError as reason:
                reasons.append(str(reason))
            # The protocol has whole seconds, as unsigned 32-bit numbers
            self.sftp.utime(dst, tuple(min(max(int(seconds), 0), 0xffffffff)
                                       for seconds in (info.st_atime, info.st_mtime)))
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


def put(sftp, src, dst, symlinks=False, excludes=(), stats=None, hidden=True, recursive=True, attributes=None, singleFilesystem=False, localRoot='', checkPath=None):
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
    out, which counts as an error, or return False if that is not an error."""
    mkdir_p(sftp, dst)
    if not isFolder(sftp, dst):
        return False
    excludes = [Exclude(pattern, localRoot) for pattern in excludes]
    if os.path.isdir(src):
        putFolder(sftp, src, dst, symlinks, excludes, stats, hidden, recursive, attributes, singleFilesystem, checkPath)
    elif os.path.isfile(src):
        putFile(sftp, src, dst, symlinks, excludes, stats, attributes)
    else:
        return False
    return True


def _uploadWithAttributes(sftp, src, dst, stats, attributes):
    """Uploads the file src to the remote path dst, like _upload(), and copies
    its attributes unless attributes is None"""
    try:
        _upload(sftp, src, dst, stats)
    except PermissionError:
        # Paths of a set can overlap, so a read-only file may already be there
        if attributes is None or not exists(sftp, dst):
            raise
        sftp.remove(dst)
        _upload(sftp, src, dst, stats)
    if attributes is not None:
        attributes.copy(src, dst)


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


def putFolder(sftp, src, dst, symlinks=False, excludes=(), stats=None, hidden=True, recursive=True, attributes=None, singleFilesystem=False, checkPath=None):
    """Copies src (local) to dst/[src] (remote). Folder dst must exist. Every
    file is attempted; if any failed, an UploadError listing them is raised at
    the end. See put(), but excludes are Exclude objects."""
    if _isExcluded(src, symlinks, excludes):
        return
    device = os.stat(src).st_dev if singleFilesystem else None
    errors = _putFolder(sftp, src, dst, symlinks, excludes, stats, hidden, recursive, attributes, device, checkPath)
    if errors:
        raise UploadError(errors)


def _putFolder(sftp, src, dst, symlinks, excludes, stats, hidden, recursive, attributes, device, checkPath):
    """Does the work of putFolder(). Returns a list of error messages, one for
    each file or folder that could not be uploaded. Unless device is None, a
    folder on another device is created, but its contents are left out."""
    errors = []
    dst = os.path.join(dst, os.path.basename(src))
    try:
        if not exists(sftp, dst):
            sftp.mkdir(dst)
        if attributes is not None:
            attributes.addFolder(src, dst)
        if device is not None and os.stat(src).st_dev != device:
            return []
        items = os.listdir(src)
    except OSError as reason:
        return ['%s --> %s: %s' % (src, dst, reason)]
    for item in items:
        # make absolute paths
        src_abs = os.path.join(src, item)
        dst_abs = os.path.join(dst, item)
        if (not hidden and item.startswith('.')) or _isExcluded(src_abs, symlinks, excludes):
            continue
        try:
            if checkPath is not None and (recursive or not os.path.isdir(src_abs)) and checkPath(src_abs) is False:
                continue
            # at this point, excludes have been handled and we're ready to copy.
            if symlinks and os.path.islink(src_abs):
                linkto = os.readlink(src_abs)
                sftp.symlink(linkto, dst_abs)
            elif os.path.isdir(src_abs):
                if recursive:
                    # run this again in the subfolder, uploading to the parent folder
                    errors += _putFolder(sftp, src_abs, os.path.dirname(dst_abs), symlinks, excludes, stats, hidden, recursive, attributes, device, checkPath)
            elif os.path.isfile(src_abs):
                _uploadWithAttributes(sftp, src_abs, dst_abs, stats, attributes)
            else:
                print(_('`%s\' is not a file, folder or link! Skipping.') % src_abs)
        except OSError as reason:
            # don't halt the entire copy, just print the errors at the end
            errors.append('%s --> %s: %s' % (src_abs, dst_abs, reason))
    return errors


def testConnection(host, username, password, port, path):
    """Tests connecting to a SSH/SFTP connection with the supplied arguments.
    Returns True if connection was successful."""
    client, sftp = connect(host, username, password, port, timeout=10)
    try:
        return isFolder(sftp, path)
    finally:
        sftp.close()
        client.close()
