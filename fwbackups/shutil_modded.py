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
Based on Python's original shutil.py file, modded to continue on errors such
as sockets. Original file Copyright (c) 2001 - 2006 Python Software Foundation

Utility functions for copying files and directory trees.
*** The functions here don't copy the resource fork or other metadata on Mac.
"""
import os
import stat
from os.path import abspath
import sys
from fwbackups.i18n import _

__all__ = ["copyfileobj", "copyfile", "copymode", "copystat", "copy", "copy2",
           "copytree", "move", "rmtree", "Error", "CopyTreeError"]


class Error(EnvironmentError):
    pass


class CopyTreeError(Error):
    """Raised once copytree() has copied all that it could. The errors
    attribute has a message for each file or folder that it could not copy."""

    def __init__(self, errors):
        Error.__init__(self, errors)
        self.errors = errors

    def __str__(self):
        return '\n'.join(self.errors)


def copyfileobj(fsrc, fdst, length=16 * 1024):
    """Copy data from file-like object fsrc to file-like object fdst"""
    while True:
        buf = fsrc.read(length)
        if not buf:
            break
        fdst.write(buf)


def _samefile(src, dst):
    # Macintosh, Unix.
    if hasattr(os.path, 'samefile'):
        try:
            return os.path.samefile(src, dst)
        except OSError:
            return False

    # All other platforms: check for same pathname.
    return (os.path.normcase(os.path.abspath(src)) ==
            os.path.normcase(os.path.abspath(dst)))


def makePrivate(path, mode):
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


def copyfile(src, dst):
    """Copy data from src to dst. Nobody gets more access to dst than to src: a
    new file stays private until copymode() or copystat() is called."""
    if _samefile(src, dst):
        raise Error("`%s` and `%s` are the same file" % (src, dst))
    with open(src, 'rb') as fsrc:
        if os.path.exists(dst):
            makePrivate(dst, stat.S_IMODE(os.fstat(fsrc.fileno()).st_mode))
        with open(dst, 'wb', opener=lambda path, flags: os.open(path, flags, 0o600)) as fdst:
            copyfileobj(fsrc, fdst)


def copymode(src, dst):
    """Copy mode bits from src to dst"""
    if hasattr(os, 'chmod'):
        st = os.stat(src)
        mode = stat.S_IMODE(st.st_mode)
        os.chmod(dst, mode)


def copystat(src, dst):
    """Copy all stat info (mode bits, atime and mtime) from src to dst. The mode
    bits are copied even if the times can't be."""
    st = os.stat(src)
    mode = stat.S_IMODE(st.st_mode)
    try:
        if hasattr(os, 'utime'):
            os.utime(dst, (st.st_atime, st.st_mtime))
    finally:
        if hasattr(os, 'chmod'):
            os.chmod(dst, mode)


def copy(src, dst):
    """Copy data and mode bits ("cp src dst")."""
    if os.path.isdir(dst):
        dst = os.path.join(dst, os.path.basename(src))
    copyfile(src, dst)
    copymode(src, dst)


def copy2(src, dst):
    """Copy data and all stat info ("cp -p src dst")."""
    if os.path.isdir(dst):
        dst = os.path.join(dst, os.path.basename(src))
    copyfile(src, dst)
    copystat(src, dst)


def symlink(target, dst):
    """Creates the symbolic link dst to target, replacing dst if it is a file or
    a link. dst is left alone if that fails."""
    folder, name = os.path.split(dst)
    # Linking is not possible over an existing file, so rename the link into place
    temporary = os.path.join(folder, '.fwbackups-%s-link' % os.getpid())
    os.symlink(target, temporary)
    try:
        os.replace(temporary, dst)
    except OSError:
        os.remove(temporary)
        raise


def copysymlink(src, dst):
    """Creates the symbolic link dst with the same target as src. See symlink()"""
    symlink(os.readlink(src), dst)


def _copysubtree(src, dst, symlinks, attributeErrors):
    """Copies the folder src to dst with copytree(), including its permissions
    and dates. Nobody gets more access to dst than to src in the meantime."""
    if os.path.exists(dst):
        makePrivate(dst, stat.S_IMODE(os.stat(src).st_mode))
    else:
        os.mkdir(dst, 0o700)
    try:
        copytree(src, dst, symlinks, attributeErrors)
    finally:
        # Only now: adding files changes the date, and isn't possible if the
        # folder is read-only
        try:
            copystat(src, dst)
        except OSError as why:
            if attributeErrors is not None:
                attributeErrors.append('%s --> %s: %s' % (src, dst, why))


def copytree(src, dst, symlinks=False, attributeErrors=None):
    """Recursively copy a directory tree using copy2().

    If the destination directory exists, files in it are overwritten. Links
    in it are replaced, not followed; dst itself may be a link.
    If anything can't be copied, the rest is still copied and then a
    CopyTreeError is raised with a list of reasons.

    Permissions and dates are copied too, but not those of src itself. If that
    fails for a folder, a message is added to the list attributeErrors, if there
    is one, because the data is still there.

    If the optional symlinks flag is true, symbolic links in the
    source tree result in symbolic links in the destination tree; if
    it is false, the contents of the files pointed to by symbolic
    links are copied."""
    if os.path.isdir(src):
        names = os.listdir(src)
    else:
        names = [src]
    if not os.path.exists(dst):
        os.mkdir(dst, 0o755)
    errors = []
    for name in names:
        srcname = os.path.join(src, name)
        # dstname = os.path.join(dst, name)
        dstname = os.path.join(dst, os.path.split(name)[1])
        try:
            if symlinks and os.path.islink(srcname):
                copysymlink(srcname, dstname)
            elif not os.path.isdir(srcname) and not os.path.isfile(srcname):
                print(_('`%s\' isn\'t a file, folder or link! Skipping.') % srcname)
            else:
                if os.path.islink(dstname):
                    # Replace the link: what it points to can be outside of dst
                    os.remove(dstname)
                if os.path.isdir(srcname):
                    _copysubtree(srcname, dstname, symlinks, attributeErrors)
                else:
                    copy2(srcname, dstname)
            # XXX What about devices, sockets etc.? Done.
        # catch the error from the recursive copytree so that we can
        # continue with other files
        except CopyTreeError as error:
            errors.extend(error.errors)
        except OSError as why:
            errors.append('%s --> %s: %s' % (srcname, dstname, why))
    if errors:
        raise CopyTreeError(errors)


def copytree_fullpaths(src, dst, symlinks=False):
    """
    Recursively copy a directory tree using copytree().
    Use full paths - eg src of /home/admin/[files] to
    dst of /media results in /media/home/admin/[files]
    Files that can't be copied are printed, but don't raise an error."""
    src = os.path.abspath(src)
    dst = os.path.abspath(dst)
    srcDrive, srcPath = os.path.splitdrive(src)
    dstDrive, dstPath = os.path.splitdrive(dst)
    if os.path.isfile(src):
        srcPath, srcFile = os.path.split(srcPath)

    # we don't want the drive in there - tarfile doesn't do it so we won't
    # dst then append srcPath to it
    dstPath = dst + srcPath
    if not os.path.exists(dstPath):
        os.makedirs(dstPath, 0o755)
    try:
        copytree(src, dstPath, symlinks)
    except CopyTreeError as error:
        print(_('Couldn\'t copy some files due to errors:'))
        print(error)


def rmtree(path, ignore_errors=False, onerror=None):
    """Recursively delete a directory tree.

    If ignore_errors is set, errors are ignored; otherwise, if onerror
    is set, it is called to handle the error with arguments (func,
    path, exc_info) where func is os.listdir, os.remove, or os.rmdir;
    path is the argument to that function that caused it to fail; and
    exc_info is a tuple returned by sys.exc_info().  If ignore_errors
    is false and onerror is None, an exception is raised."""
    if ignore_errors:
        def onerror(*args):
            pass
    elif onerror is None:
        def onerror(*args):
            raise
    if not os.path.isdir(path):
        try:
            os.remove(path)
            return
        except os.error:
            onerror(os.listdir, path, sys.exc_info())
            return

    names = []
    try:
        names = os.listdir(path)
    except os.error:
        onerror(os.listdir, path, sys.exc_info())
    for name in names:
        fullname = os.path.join(path, name)
        try:
            mode = os.lstat(fullname).st_mode
        except os.error:
            mode = 0
        if stat.S_ISDIR(mode):
            rmtree(fullname, ignore_errors, onerror)
        else:
            try:
                os.remove(fullname)
            except os.error:
                onerror(os.remove, fullname, sys.exc_info())
    try:
        os.rmdir(path)
    except os.error:
        onerror(os.rmdir, path, sys.exc_info())


def move(src, dst):
    """Recursively move a file or directory to another location.

    If the destination is on our current filesystem, then simply use
    rename.  Otherwise, copy src to the dst and then remove src.
    A lot more could be done here...  A look at a mv.c shows a lot of
    the issues this implementation glosses over."""

    try:
        os.rename(src, dst)
    except OSError:
        if os.path.isdir(src):
            if destinsrc(src, dst):
                raise Error("Cannot move a directory '%s' into itself '%s'." % (src, dst))
            copytree(src, dst, symlinks=True)
            rmtree(src)
        else:
            copy2(src, dst)
            os.unlink(src)


def destinsrc(src, dst):
    return abspath(dst).startswith(abspath(src))
