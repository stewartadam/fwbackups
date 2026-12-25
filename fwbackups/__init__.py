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
fwbackups package initialization.
"""
import os
import shutil
import subprocess
import sys
import tempfile
from importlib import resources
from threading import Thread

from . import const as constants

__author__ = "Stewart Adam <s.adam@diffingo.com>"
# meson.build and pyproject.toml read the version from the same file
__version__ = resources.files(__name__).joinpath('VERSION').read_text(encoding='utf-8').strip()
__license__ = "GPL-2.0-or-later"


class fwbackupsError(Exception):
    """A generic Exception for the program."""

    def __init__(self, value):
        self.value = value

    def __str__(self):
        return repr(self.value)


def escapeQuotes(string, noQuotes):
    """Escapes quotes in string. noQuotes (1 or 2) defines which type of quote to
    escape. If 3 is passed, then both double and single quotes will be escaped
    (use with caution)."""
    if noQuotes not in [1, 2, 3]:
        raise ValueError('noQuotes must be and integer of 1 or 2')
    if noQuotes in [1, 3]:
        string = string.replace("'", "'\\''")
    if noQuotes == [2, 3]:
        string = string.replace('"', '\\"')
    return string


def execute(*args, **kwargs):
    """Execute a command, wait for it to finish"""
    sub = executeSub(*args, **kwargs)
    return sub.wait(), sub.stdout, sub.stderr


def executeSub(command, env=None, shell=False, stdoutfd=None, text=True, pass_fds=(), stdinfd=subprocess.PIPE):
    """Execute a command in the background. pass_fds is a sequence of file
    descriptors to share with it (not on Windows)."""
    if env is None:
        # default behavior of subprocess is to copy, but we preempt it here so
        # as to remove environment variables harmful to flatpak operation below
        env = dict(os.environ)

    if constants.IS_FLATPAK:
        # flatpak requires some variables to run flatpak-spawn correctly
        flatpak_env = {}
        for i in ['DBUS_SESSION_BUS_ADDRESS', 'DISPLAY', 'WAYLAND_DISPLAY']:
            flatpak_env[i] = os.environ.get(i, '')
        env = {**flatpak_env, **env}

        # https://github.com/flatpak/flatpak/issues/3207#issuecomment-1968552804
        env.pop('G_MESSAGES_DEBUG', None)
        env.pop('G_DEBUG', None)

        # Without the "or", a missing flatpak-spawn would be a TypeError for a list
        # instead of the OSError that callers expect for a missing program
        flatpak_spawn = shutil.which("flatpak-spawn") or "flatpak-spawn"
        # With --watch-bus, a command on the host ends when flatpak-spawn is killed.
        # Otherwise it would keep running after the operation was cancelled.
        if shell:
            # All of it has to run on the host. A shell in here would start only the
            # first part of a command such as "mount /backup; date" there.
            command = ['sh', '-c', command]
            shell = False
        command = [flatpak_spawn, '--watch-bus', '--host'] + command

    sub = subprocess.Popen(command, stdin=stdinfd, stdout=stdoutfd, stderr=subprocess.PIPE, shell=shell, env=env, text=text, pass_fds=pass_fds)
    return sub


def useSharedTempFolder():
    """Inside Flatpak, puts temporary files where tar and rsync find them under the
    same path, because those run on the host. /tmp is private to the sandbox."""
    if not constants.IS_FLATPAK or 'XDG_RUNTIME_DIR' not in os.environ or 'FLATPAK_ID' not in os.environ:
        return
    folder = os.path.join(os.environ['XDG_RUNTIME_DIR'], 'app', os.environ['FLATPAK_ID'])
    # Without XDG_RUNTIME_DIR on the host, such as from cron, Flatpak keeps this folder
    # elsewhere there. The host can still have one with this name, so look for a file.
    try:
        with tempfile.NamedTemporaryFile(dir=folder) as probe:
            shared = execute(['test', '-e', probe.name])[0] == constants.EXIT_STATUS_OK
    except OSError:
        shared = False
    if not shared and 'XDG_CACHE_HOME' in os.environ:
        folder = os.path.join(os.environ['XDG_CACHE_HOME'], 'tmp')  # in ~/.var/app
        os.makedirs(folder, exist_ok=True)
    os.environ['TMPDIR'] = folder


def kill(PID, signal):
    """Effectively kill a process (win32 too!)"""
    # Thank you cookbook...
    # http://aspn.activestate.com/ASPN/Cookbook/Python/Recipe/347462

    # IF we run Windows...
    if sys.platform == "win32":
        # ... Then use ctypes to kill it
        import ctypes
        PROCESS_TERMINATE = 1
        handle = ctypes.windll.kernel32.OpenProcess(PROCESS_TERMINATE, False, PID)
        ctypes.windll.kernel32.TerminateProcess(handle, -1)
        return ctypes.windll.kernel32.CloseHandle(handle)
    # IF not...
    else:
        # ... Then do things the normal way! :D
        return os.kill(PID, int(signal))


def CheckPerms(path, mustExist=False):
    """Checks for read and write permissions."""
    read = CheckPermsRead(path, mustExist)
    write = CheckPermsWrite(path, mustExist)
    return read and write


def CheckPermsRead(path, mustExist=False):
    """Checks for read permissions."""
    if not os.path.exists(path) and not mustExist:
        path = os.path.dirname(path)
    return os.access(path, os.R_OK)


def CheckPermsWrite(path, mustExist=False):
    """Checks for write permissions."""
    if not os.path.exists(path) and not mustExist:
        path = os.path.dirname(path)
    return os.access(path, os.W_OK)


class FuncAsThread(Thread):
    """Run a function as a new thread."""

    def __init__(self, functorun, args):
        Thread.__init__(self)
        self.__args = args
        self.__functorun = functorun
        self.retval = None
        self.traceback = None
        self.exception = None

    def run(self):
        try:
            retval = self.__functorun(*self.__args)
            self.retval = retval
        except SystemExit:
            # cancelled
            self.retval = -2
        except BaseException:  # catch all other (non-request-for-cancel) exceptions
            # NOTE: Thread dies as soon as it gets the exception, so retval will be
            # None. Solution is to use "while thread.retval == None" rather than
            # "isAlive()" while checking for a return value.
            import traceback
            (etype, value, tb) = sys.exc_info()
            self.traceback = ''.join(traceback.format_exception(etype, value, tb))
            self.exception = value
            self.retval = -1
        return self.retval


def runFuncAsThread(functorun, *kargs):
    """Runs a function as a new thread"""
    thread = FuncAsThread(functorun, kargs)
    thread.start()
    return thread
