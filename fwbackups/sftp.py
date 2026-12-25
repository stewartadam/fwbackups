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
import glob
import os
import paramiko
import stat

from fwbackups import shutil_modded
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


def connect(host, username, password, port=22, timeout=120):
    """Opens a SSH connection and returns the SFTP client object"""
    port = int(port)
    client = paramiko.SSHClient()
    client.load_system_host_keys()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(host, port, username, password, timeout=timeout)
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
    except IOError:
        return False


def isFolder(sftp, path):
    """Determines if path on remote host is a folder"""
    if not exists(sftp, path):
        return False
    try:
        mode = sftp.lstat(path).st_mode
    except os.error:
        mode = 0  # so below returns False
    return stat.S_ISDIR(mode)


def mkdir_p(sftp, folder):
    """Creates a folder, and all its parents, on the remote server"""
    path, name = os.path.split(folder)
    if not exists(sftp, path):
        mkdir_p(sftp, path)
    if not exists(sftp, folder):
        sftp.mkdir(folder)
    return True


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
    for name in sftp.listdir(folder):
        fullpath = os.path.join(folder, name)
        if isFolder(sftp, fullpath):
            rmtree(sftp, fullpath)
        else:
            sftp.remove(fullpath)
    sftp.rmdir(folder)


def receive(sftp, src, dst, attributeErrors=None):
    """Calls recieveFile or recieveFolder depending on 'src' (remote).

    A single file is an archive with a whole backup, so only the user can access
    it. Files and folders in a folder get the permissions and modification dates
    that they have on the server. If some can't be set, the data is still there,
    so that isn't an error: a message for each file or folder is added to the
    list attributeErrors, if there is one."""
    if not exists(sftp, src):
        return False
    if isFolder(sftp, src):
        return receiveFolder(sftp, src, dst, attributeErrors)
    else:
        return receiveFile(sftp, src, dst, attributeErrors)


def _makePrivate(path, mode):
    """Prepares the existing local file or folder path for new contents, which
    get the permissions mode afterwards. Until then, others only keep the access
    that they have in both cases: taking away more could disturb the system when
    restoring over one of its folders. We always need access, but an earlier
    restore may have made path read-only."""
    try:
        old = stat.S_IMODE(os.stat(path).st_mode)
        new = old & mode | (stat.S_IRWXU if os.path.isdir(path) else stat.S_IRUSR | stat.S_IWUSR)
        if new != old:
            os.chmod(path, new)
    except OSError:
        # Someone else's. That only matters if something in it has to be
        # written, and then that fails with an error of its own.
        pass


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


def receiveFile(sftp, src, dst, attributeErrors=None, mode=None):
    """Gets src (remote) to dst (local). dst may be a specific filename or a
       folder. mode has the permissions of src: nobody gets more access than
       that, also not during the download. Without it, dst stays private and
       doesn't get the attributes of src. See receive() for attributeErrors."""
    if os.path.isdir(dst):
        # Use same filename
        dst = os.path.join(dst, os.path.basename(src))
    if os.path.lexists(dst):
        _makePrivate(dst, mode or 0)
    else:
        os.close(os.open(dst, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    sftp.get(src, dst)
    if mode is not None:
        _receiveAttributes(sftp, src, dst, attributeErrors)
    return True


def receiveFolder(sftp, src, dst, attributeErrors=None):
    """Gets the contents of src (remote) to dst (local). Symbolic links stay
       links. Everything is attempted; if anything failed, a DownloadError
       listing it is raised at the end. dst keeps its own permissions, because
       it can be any folder that the user chose. See receive() for
       attributeErrors."""
    errors = []
    if not os.path.exists(dst):
        os.mkdir(dst)
    for name in sftp.listdir(src):
        if name in ('', os.curdir, os.pardir) or '/' in name or os.sep in name:
            # Not a name that a folder can contain. A malicious server could use
            # one like `../name' to write outside of the folder to restore to.
            errors.append(_("The server sent the unsafe file name `%(name)s' for folder `%(folder)s'. It was not restored.") % {
                'name': name, 'folder': src})
            continue
        src_abs = os.path.join(src, name)
        dst_abs = os.path.join(dst, name)
        try:
            mode = sftp.lstat(src_abs).st_mode
            if stat.S_ISLNK(mode):
                shutil_modded.symlink(os.fsdecode(sftp.readlink(src_abs)), dst_abs)
                continue
            if os.path.islink(dst_abs):
                # Such as from restoring an older backup. Replace the link: what
                # it points to can be outside of the folder to restore to.
                os.remove(dst_abs)
            if stat.S_ISDIR(mode):
                if os.path.exists(dst_abs):
                    _makePrivate(dst_abs, mode)
                else:
                    os.mkdir(dst_abs, 0o700)
                try:
                    receiveFolder(sftp, src_abs, dst_abs, attributeErrors)
                except DownloadError as error:
                    errors += error.errors
                # Only now: adding files changes the date, and isn't possible if
                # the folder is read-only
                _receiveAttributes(sftp, src_abs, dst_abs, attributeErrors)
            else:
                receiveFile(sftp, src_abs, dst_abs, attributeErrors, mode)
        except (OSError, paramiko.SFTPError) as reason:
            # carry on with the rest
            errors.append('%s --> %s: %s' % (src_abs, dst_abs, reason))
    if errors:
        raise DownloadError(errors)
    return True


def put(sftp, src, dst, symlinks=False, excludes=[], stats=None):
    """Transfers the local file or folder src to folder dst on the remote host.
    Returns False if src or dst cannot be used at all. Raises an UploadError
    (or the IOError from the transfer of a single file) if anything could not
    be uploaded; a folder is uploaded as far as possible first. See _upload()
    for stats."""
    mkdir_p(sftp, dst)
    if not isFolder(sftp, dst):
        return False
    if os.path.isdir(src):
        putFolder(sftp, src, dst, symlinks, excludes, stats)
    elif os.path.isfile(src):
        putFile(sftp, src, dst, symlinks, excludes, stats)
    else:
        return False
    return True

# The following glob-related functions are a slightly modified version of the
# Python module glob.py included in Python 2.5.2 to work with any directory.
# Original file is Copyright (c) 2001 - 2006 Python Software Foundation.


def iglob(pattern, folder):
    if not glob.has_magic(pattern):  # nothing to expand
        pattern2 = os.path.normpath(folder + os.sep + pattern)  # make relative to folder
        if os.path.lexists(pattern):
            yield pattern
        elif os.path.lexists(pattern2):
            yield pattern2
        return
    dirname, basename = os.path.split(pattern)
    if not dirname:
        for name in glob.glob1(folder, basename):
            yield os.path.normpath(folder + os.sep + name)
        return
    if glob.has_magic(dirname):
        dirs = iglob(dirname)
    else:
        dirs = [dirname]
    if glob.has_magic(basename):
        glob_in_dir = glob.glob1
    else:
        glob_in_dir = glob.glob0
    for dirname in dirs:
        for name in glob_in_dir(dirname, basename):
            yield os.path.join(dirname, name)


def myglob(pattern, folder):
    # generator --> list
    return list(iglob(pattern, folder))


def putFile(sftp, src, dst, symlinks=False, excludes=[], stats=None):
    """Moves src (local) to dst (remote). Assumes dst exists and is a folder"""
    for exclude in excludes:
        if src in myglob(exclude, os.path.dirname(src)):
            return True
    # open sftp, upload then close
    if symlinks and os.path.islink(src):
        linkto = os.readlink(src)
        return sftp.symlink(linkto, dst)
    else:
        return _upload(sftp, src, os.path.join(dst, os.path.basename(src)), stats)


def putFolder(sftp, src, dst, symlinks=False, excludes=[], stats=None):
    """Copies src (local) to dst/[src] (remote). Folder dst must exist. Every
    file is attempted; if any failed, an UploadError listing them is raised at
    the end."""
    errors = _putFolder(sftp, src, dst, symlinks, excludes, stats)
    if errors:
        raise UploadError(errors)


def _putFolder(sftp, src, dst, symlinks, excludes, stats):
    """Does the work of putFolder(). Returns a list of error messages, one for
    each file or folder that could not be uploaded."""
    # Check if the src itself is an exclude
    # FIXME: This means we check any subdirectory against excludes 2x
    SKIPME = 0
    for exclude in excludes:  # excludes pattern matching
        if src in myglob(exclude, os.path.dirname(src)):
            SKIPME = 1
            break  # it is pointless to process further excludes
    if SKIPME:
        return []
    errors = []
    dst = os.path.join(dst, os.path.basename(src))
    try:
        if not exists(sftp, dst):
            sftp.mkdir(dst)
        items = os.listdir(src)
    except (IOError, os.error) as reason:
        return ['%s --> %s: %s' % (src, dst, reason)]
    for item in items:
        # make absolute paths
        src_abs = os.path.join(src, item)
        dst_abs = os.path.join(dst, item)
        SKIPME = 0
        for exclude in excludes:  # excludes pattern matching
            if src_abs in myglob(exclude, os.path.dirname(src_abs)):
                SKIPME = 1
                break  # it is pointless to process further excludes
        if SKIPME:
            continue
        try:
            # at this point, excludes have been handled and we're ready to copy.
            if symlinks and os.path.islink(src_abs):
                linkto = os.readlink(src_abs)
                sftp.symlink(linkto, dst_abs)
            elif os.path.isdir(src_abs):
                # run this again in the subfolder, uploading to the parent folder
                errors += _putFolder(sftp, src_abs, os.path.dirname(dst_abs), symlinks, excludes, stats)
            elif os.path.isfile(src_abs):
                _upload(sftp, src_abs, dst_abs, stats)
            else:
                print(_('`%s\' is not a file, folder or link! Skipping.') % src_abs)
        except (IOError, os.error) as reason:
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
