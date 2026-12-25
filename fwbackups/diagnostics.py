# Copyright (C) 2026 Stewart Adam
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
Describes the environment a backup runs in, for the log.

The log is what users paste into bug reports, so the functions here return
ready-to-log, translated lines. Two rules hold for all of them:

* They never raise and never block for long. A probe that fails yields
  "unknown" (or None where the whole line is optional) so that diagnostics can
  never fail or stall a backup.
* They never include paths, device names, mount points, host names or user
  names. Only filesystem types, sizes and version strings are reported, so the
  lines can be posted publicly as they are.
"""
import configparser
import os
import platform
import shlex
import shutil
import subprocess
import sys

import fwbackups

from . import const as constants
from .i18n import _

# How long a version or disk space command may take before we give up on it
COMMAND_TIMEOUT = 5

FLATPAK_INFO = '/.flatpak-info'
OS_RELEASE_FILES = ['/etc/os-release', '/usr/lib/os-release']
# Inside Flatpak, /etc/os-release describes the runtime and not the host
FLATPAK_HOST_OS_RELEASE_FILES = ['/run/host/os-release']
MOUNTINFO = '/proc/self/mountinfo'

# Which external tools each engine runs, and how to ask each for its version.
# bzip2 has no clean --version: it prints its banner and then starts compressing
# stdin, so --help is used instead.
ENGINE_TOOLS = {
    'tar': ['tar'],
    'tar.gz': ['tar', 'gzip'],
    'tar.bz2': ['tar', 'bzip2'],
    'rsync': ['rsync'],
}
VERSION_ARGUMENTS = {'bzip2': '--help'}


def _unknown():
    return _('unknown')


def format_size(size):
    """Formats a size in bytes for people, e.g. 1.6 GB"""
    size = float(size)
    for unit in ['bytes', 'KB', 'MB', 'GB', 'TB', 'PB']:
        if abs(size) < 1024 or unit == 'PB':
            if unit == 'bytes':
                return '%i %s' % (size, unit)
            return '%.1f %s' % (size, unit)
        size /= 1024


def format_duration(seconds):
    """Formats a duration in seconds for people, e.g. 3m 41s"""
    seconds = round(seconds)
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    if hours:
        return '%ih %im %is' % (hours, minutes, seconds)
    if minutes:
        return '%im %is' % (minutes, seconds)
    return '%is' % seconds


def _read_first(paths):
    """Returns the contents of the first file in paths that can be read"""
    for path in paths:
        try:
            with open(path, encoding='utf-8', errors='replace') as fh:
                return fh.read()
        except OSError:
            continue
    return None


# Operating system ############################################################

def parse_os_release(text):
    """Returns the OS name and version from the contents of an os-release file,
    or None if it has neither."""
    values = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        key, value = line.split('=', 1)
        try:
            parts = shlex.split(value)
        except ValueError:
            parts = [value]
        values[key.strip()] = parts[0] if parts else ''
    if values.get('PRETTY_NAME'):
        return values['PRETTY_NAME']
    name = ' '.join(v for v in [values.get('NAME'), values.get('VERSION')] if v)
    return name or None


def parse_flatpak_info(text):
    """Returns the runtime's name and version from the contents of
    /.flatpak-info, e.g. 'org.gnome.Platform 49', or None."""
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        parser.read_string(text)
        # e.g. runtime/org.gnome.Platform/x86_64/49
        parts = parser.get('Application', 'runtime').split('/')
    except (configparser.Error, ValueError):
        return None
    if len(parts) == 4:
        return '%s %s' % (parts[1], parts[3])
    return None


def os_description():
    """Returns the name and version of the host operating system"""
    try:
        if constants.DARWIN:
            return 'macOS %s' % platform.mac_ver()[0]
        if constants.MSWINDOWS:
            return '%s %s' % (platform.system(), platform.version())
        files = OS_RELEASE_FILES
        if constants.IS_FLATPAK:
            files = FLATPAK_HOST_OS_RELEASE_FILES
        text = _read_first(files)
        if text:
            description = parse_os_release(text)
            if description:
                return description
        return platform.system() or _unknown()
    except Exception:
        return _unknown()


def packaging_description():
    """Returns whether fwbackups runs natively or inside Flatpak (and if so,
    on which runtime)"""
    if not constants.IS_FLATPAK:
        return _('native')
    runtime = None
    try:
        text = _read_first([FLATPAK_INFO])
        if text:
            runtime = parse_flatpak_info(text)
    except Exception:
        pass
    if runtime:
        return _('Flatpak, runtime %s') % runtime
    return _('Flatpak')


def runtime_summary():
    """Returns one line describing the environment fwbackups is running in"""
    try:
        kernel = '%s %s' % (platform.system(), platform.release())
    except Exception:
        kernel = _unknown()
    return _('Environment: fwbackups %(version)s (%(packaging)s), Python %(python)s, %(os)s, kernel %(kernel)s, locale %(locale)s, filename encoding %(encoding)s') % {
        'version': fwbackups.__version__,
        'packaging': packaging_description(),
        'python': platform.python_version(),
        'os': os_description(),
        'kernel': kernel.strip(),
        # LANG is typically not set when started from cron
        'locale': os.environ.get('LC_ALL') or os.environ.get('LANG') or _('not set'),
        'encoding': sys.getfilesystemencoding() or _unknown(),
    }


def run_context(trigger):
    """Returns one line saying how the operation was started and whether it
    runs as root. trigger is one of 'scheduled', 'command-line', 'manual' or
    'one-time'."""
    triggers = {
        'scheduled': _('scheduled or other non-interactive run'),
        'command-line': _('started from a terminal'),
        'manual': _('started manually from the fwbackups window'),
        'one-time': _('one-time backup'),
    }
    try:
        is_root = (not constants.MSWINDOWS) and os.geteuid() == 0
    except Exception:
        is_root = False
    return _('Run type: %(trigger)s; running as root: %(root)s') % {
        'trigger': triggers.get(trigger, _unknown()),
        'root': _('yes') if is_root else _('no'),
    }


# External tools ##############################################################

def _run(command, environment=None):
    """Runs command (a list) with a timeout and returns its (stdout, stderr), or
    None if it could not be run. Inside Flatpak the command runs on the host,
    like the backup commands themselves."""
    sub = None
    try:
        sub = fwbackups.executeSub(command, env=environment, stdoutfd=subprocess.PIPE)
        return sub.communicate(timeout=COMMAND_TIMEOUT)
    except Exception:
        if sub is not None:
            try:
                sub.kill()
                sub.communicate(timeout=COMMAND_TIMEOUT)
            except Exception:
                pass
        return None


def parse_version_output(stdout, stderr=''):
    """Returns the first non-empty line a tool printed when asked for its
    version, with whitespace collapsed, or None."""
    for output in [stdout, stderr]:
        for line in (output or '').splitlines():
            line = ' '.join(line.split())
            if line:
                return line
    return None


def tool_version(tool, environment=None):
    """Returns the version line of an external tool"""
    result = _run([tool, VERSION_ARGUMENTS.get(tool, '--version')], environment)
    if result is None:
        return _('%s: not found') % tool
    version = parse_version_output(*result)
    if version is None:
        return _('%s: unknown version') % tool
    return version


def tool_versions(engine, environment=None, remote=False):
    """Returns one line with the versions of the external tools that a backup
    with this engine uses, or None if it uses none."""
    versions = []
    if not constants.MSWINDOWS:  # Windows uses Python's own tar and copy code
        for tool in ENGINE_TOOLS.get(engine, []):
            versions.append(tool_version(tool, environment))
    if remote:
        try:
            import paramiko
            versions.append('paramiko %s' % paramiko.__version__)
        except Exception:
            pass
    if not versions:
        return None
    return _('Tools: %s') % ', '.join(versions)


# Filesystems #################################################################

def _unescape_mount_field(field):
    """Undoes the octal escaping of spaces etc. in /proc/self/mountinfo"""
    for escaped, char in [('\\040', ' '), ('\\011', '\t'), ('\\012', '\n'), ('\\134', '\\')]:
        field = field.replace(escaped, char)
    return field


def mount_points(text):
    """Returns all mount points in the contents of /proc/self/mountinfo"""
    return [_unescape_mount_field(line.split()[4]) for line in text.splitlines() if len(line.split()) > 4]


def parse_mountinfo(text, path):
    """Returns the filesystem type of the mount that holds path, given the
    contents of /proc/self/mountinfo, or None."""
    best_mount, best_type = None, None
    for line in text.splitlines():
        # 36 35 98:0 /mnt1 /mnt2 rw,noatime master:1 - ext3 /dev/root rw,errors=continue
        fields = line.split()
        if '-' not in fields:
            continue
        separator = fields.index('-')
        if len(fields) < 5 or len(fields) <= separator + 1:
            continue
        mount = _unescape_mount_field(fields[4])
        prefix = mount if mount.endswith('/') else mount + '/'
        # the longest mount point wins; of equal ones, the last mounted
        if (path == mount or path.startswith(prefix)) and (best_mount is None or len(mount) >= len(best_mount)):
            best_mount, best_type = mount, fields[separator + 1]
    return best_type


def parse_df(text):
    """Parses the output of `df -PT <path>` and returns (type, free bytes,
    total bytes), or None."""
    lines = [line for line in text.splitlines() if line.strip()]
    if len(lines) < 2:
        return None
    # Filesystem Type 1024-blocks Used Available Capacity Mounted on
    # The device name may contain spaces, so count from the type backwards:
    # the mount point may too, so find the "NN%" capacity column first.
    fields = lines[-1].split()
    for index in range(len(fields) - 1, 4, -1):
        if fields[index].endswith('%') or fields[index] == '-':
            try:
                total = int(fields[index - 3]) * 1024
                free = int(fields[index - 1]) * 1024
            except ValueError:
                continue
            return fields[index - 4], free, total
    return None


def _existing_parent(path):
    """Returns path, or its closest parent that exists"""
    path = os.path.abspath(path)
    while not os.path.exists(path):
        parent = os.path.dirname(path)
        if parent == path:
            break
        path = parent
    return path


def filesystem_info(path, environment=None):
    """Returns (type, free bytes, total bytes) for the filesystem holding the
    local path. Any of the three is None if it could not be determined. If path
    does not exist yet, its closest existing parent is examined."""
    fstype, free, total = None, None, None
    try:
        path = os.path.realpath(_existing_parent(path))
    except Exception:
        return fstype, free, total

    if constants.IS_FLATPAK:
        # The backup tools run on the host, whose view can differ from the
        # sandbox's (e.g. /tmp), so ask the host.
        result = _run(['df', '-PT', '--', path], environment)
        if result is not None:
            parsed = parse_df(result[0] or '')
            if parsed is not None:
                return parsed

    # GIO works the same way on Linux, macOS and Windows
    try:
        from gi.repository import Gio
        info = Gio.File.new_for_path(path).query_filesystem_info('filesystem::type,filesystem::free,filesystem::size', None)
        fstype = info.get_attribute_string('filesystem::type') or None
        if info.has_attribute('filesystem::free'):
            free = info.get_attribute_uint64('filesystem::free')
        if info.has_attribute('filesystem::size'):
            total = info.get_attribute_uint64('filesystem::size')
    except Exception:
        pass

    if free is None or total is None:
        try:
            usage = shutil.disk_usage(path)
            free, total = usage.free, usage.total
        except Exception:
            pass

    if constants.LINUX:
        # GIO only knows broad families ("ext3/ext4", "fuse"); the kernel's
        # mount table has the exact name (ext4, fuse.sshfs, ...)
        try:
            text = _read_first([MOUNTINFO])
            if text:
                fstype = parse_mountinfo(text, path) or fstype
        except Exception:
            pass

    return fstype, free, total


def _format_filesystem(fstype, free, total):
    if free is None or total is None:
        return _('%(type)s filesystem, free space unknown') % {'type': fstype or _unknown()}
    return _('%(type)s filesystem, %(free)s free of %(total)s') % {
        'type': fstype or _unknown(),
        'free': format_size(free),
        'total': format_size(total),
    }


def describe_filesystem(path, environment=None):
    """Returns a description of the filesystem holding the local path: its type
    and its free and total space."""
    return _format_filesystem(*filesystem_info(path, environment))


def free_space(path, environment=None):
    """Returns the free space of the filesystem holding path, formatted for
    people, or None"""
    free = filesystem_info(path, environment)[1]
    if free is None:
        return None
    return format_size(free)


# SSH #########################################################################

def describe_remote_filesystem(client, folder):
    """Returns a description of the filesystem holding folder on the server that
    the paramiko SSHClient client is connected to, or None if the server would
    not say (it may not allow commands, or may not have df)."""
    try:
        stdin, stdout, _stderr = client.exec_command('df -PT -- %s' % shlex.quote(folder), timeout=COMMAND_TIMEOUT)
        stdin.close()
        parsed = parse_df(stdout.read().decode('utf-8', 'replace'))
    except Exception:
        return None
    if parsed is None:
        return None
    return _format_filesystem(*parsed)


def describe_ssh_session(client):
    """Returns a line with the SSH server's software version and how we
    authenticated (never the secret itself), or None."""
    try:
        transport = client.get_transport()
        banner = getattr(transport, 'remote_version', None) or _unknown()
        method = getattr(getattr(transport, 'auth_handler', None), 'auth_method', None) or _unknown()
    except Exception:
        return None
    return _('SSH server version: %(banner)s; authenticated with: %(method)s') % {'banner': banner, 'method': method}
