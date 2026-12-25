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
Copies files and folders like Python's shutil, which is used here where it does
the same. What it doesn't do is why this module exists:

- Copies are private until they get the permissions of the original.
- Links in the destination are replaced, never written through.
- Read-only files and folders in the destination are written to as well.
- Permissions or dates of a folder that can't be set are reported separately,
  because no data is missing.
- Sockets, pipes and devices are skipped instead of being an error.
- Extended attributes are not copied.
"""
import os
import shutil
import stat
from shutil import copyfileobj, copymode

from fwbackups.i18n import _


class CopyTreeError(shutil.Error):
    """Raised once copytree() has copied all that it could. The errors
    attribute has a message for each file or folder that it could not copy."""

    def __init__(self, errors):
        shutil.Error.__init__(self, errors)
        self.errors = errors

    def __str__(self):
        return '\n'.join(self.errors)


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
    with open(src, 'rb') as fsrc:
        if os.path.exists(dst):
            if os.path.samefile(src, dst):
                raise shutil.SameFileError("`%s` and `%s` are the same file" % (src, dst))
            makePrivate(dst, stat.S_IMODE(os.fstat(fsrc.fileno()).st_mode))
        with open(dst, 'wb', opener=lambda path, flags: os.open(path, flags, 0o600)) as fdst:
            copyfileobj(fsrc, fdst)


def copystat(src, dst):
    """Copy all stat info (mode bits, atime and mtime) from src to dst. The mode
    bits are copied even if the times can't be."""
    st = os.stat(src)
    try:
        os.utime(dst, (st.st_atime, st.st_mtime))
    finally:
        os.chmod(dst, stat.S_IMODE(st.st_mode))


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
    folder = os.path.dirname(dst)
    # Linking is not possible over an existing file, so rename the link into place
    temporary = os.path.join(folder, '.fwbackups-%s-link' % os.getpid())
    os.symlink(target, temporary)
    try:
        os.replace(temporary, dst)
    except OSError:
        os.remove(temporary)
        raise


def _copysubtree(src, dst, symlinks, attributeErrors, checkCancel, checkPath):
    """Copies the folder src to dst with copytree(), including its permissions
    and dates. Nobody gets more access to dst than to src in the meantime."""
    if os.path.exists(dst):
        makePrivate(dst, stat.S_IMODE(os.stat(src).st_mode))
    else:
        os.mkdir(dst, 0o700)
    try:
        copytree(src, dst, symlinks, attributeErrors, checkCancel, checkPath)
    finally:
        # Only now: adding files changes the date, and isn't possible if the
        # folder is read-only
        try:
            copystat(src, dst)
        except OSError as why:
            if attributeErrors is not None:
                attributeErrors.append('%s --> %s: %s' % (src, dst, why))


def copytree(src, dst, symlinks=False, attributeErrors=None, checkCancel=None, checkPath=None):
    """Recursively copy a directory tree using copy2().

    If the destination directory exists, files in it are overwritten. Links
    in it are replaced, not followed; dst itself may be a link.
    If anything can't be copied, the rest is still copied and then a
    CopyTreeError is raised with a list of reasons.

    Permissions and dates are copied too, but not those of src itself. If that
    fails for a folder, a message is added to the list attributeErrors, if there
    is one, because the data is still there.

    checkCancel, if any, is called before each file or folder. It can raise
    SystemExit to stop there. checkPath, if any, is called with the path that
    each of them is copied to. It can raise an OSError to leave it out.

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
        if checkCancel is not None:
            checkCancel()
        srcname = os.path.join(src, name)
        # dstname = os.path.join(dst, name)
        dstname = os.path.join(dst, os.path.split(name)[1])
        try:
            if checkPath is not None:
                checkPath(dstname)
            if symlinks and os.path.islink(srcname):
                symlink(os.readlink(srcname), dstname)
            elif not os.path.isdir(srcname) and not os.path.isfile(srcname):
                print(_('`%s\' isn\'t a file, folder or link! Skipping.') % srcname)
            else:
                if os.path.islink(dstname):
                    # Replace the link: what it points to can be outside of dst
                    os.remove(dstname)
                if os.path.isdir(srcname):
                    _copysubtree(srcname, dstname, symlinks, attributeErrors, checkCancel, checkPath)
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
    srcPath = os.path.splitdrive(src)[1]
    if os.path.isfile(src):
        srcPath = os.path.dirname(srcPath)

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
