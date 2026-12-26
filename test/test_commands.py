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
Tests how tar, rsync and the user's commands are run, and the result of a backup.

Needs tar and rsync, but no network and no SSH server.
"""
import os
import shutil
import tempfile
import threading
import time
import unittest
from unittest import mock

from fwbackups import config
from fwbackups import const as constants
from fwbackups.operations import OperationCancelled, Result, backup

SCRATCH = tempfile.mkdtemp(prefix='fwbackups-test-')
SOURCE = os.path.join(SCRATCH, 'source', "it's $HOME `x`")


def setUpModule():
    os.makedirs(SOURCE)
    with open(os.path.join(SOURCE, 'file'), 'w') as fh:
        fh.write('data')


def tearDownModule():
    shutil.rmtree(SCRATCH)


class RunCommandTests(unittest.TestCase):
    def setUp(self):
        self.operation = backup.BackupOperation(mock.Mock())

    def test_status_and_errors(self):
        self.assertEqual(self.operation.runCommand(['sh', '-c', 'echo one >&2; echo two >&2; exit 3']), (3, 'one\ntwo\n'))
        self.assertEqual(self.operation.pids, [])

    def test_no_shell(self):
        """The arguments in a list reach the command as they are"""
        text = '$HOME `x` "quoted" it\'s * \\ \n caf\u00e9'
        self.assertEqual(self.operation.runCommand(['sh', '-c', 'printf %s "$1" >&2', 'sh', text]), (0, text))

    def test_shell(self):
        """The user's commands are for the shell"""
        self.assertEqual(self.operation.runCommand('word="two words"; echo "$word" >&2 && exit 4', shell=True), (4, 'two words\n'))

    def test_not_valid_text(self):
        self.assertEqual(self.operation.runCommand("printf 'a\\377b' >&2", shell=True), (0, 'a\ufffdb'))

    def test_many_messages(self):
        """Reading what a command prints doesn't slow it down"""
        start = time.monotonic()
        status, errors = self.operation.runCommand(['sh', '-c', 'seq 20000 >&2'])
        self.assertEqual((status, len(errors.splitlines())), (0, 20000))
        self.assertLess(time.monotonic() - start, 20)  # it took minutes with one line at a time

    def test_background_process(self):
        """Something left running in the background isn't waited for"""
        start = time.monotonic()
        self.assertEqual(self.operation.runCommand('sleep 30 & echo $! >&2', shell=True)[0], 0)
        self.assertLess(time.monotonic() - start, 15)

    def test_cancel(self):
        """Cancelling stops the command itself"""
        def cancel():
            while not self.operation.pids:
                time.sleep(0.01)
            self.operation.cancelOperation()
        thread = threading.Thread(target=cancel)
        thread.start()
        self.assertEqual(self.operation.runCommand(['sleep', '30']), (-9, ''))
        thread.join()
        self.assertRaises(OperationCancelled, self.operation.ifCancel)


class BackupTests(unittest.TestCase):
    def setUp(self):
        self.destination = tempfile.mkdtemp(prefix="it's $HOME ", dir=SCRATCH)

    def operation(self, engine, before=''):
        options = {'BackupHidden': 1, 'CommandAfter': '', 'CommandBefore': before,
                   'Destination': self.destination, 'DestinationType': 'local', 'DiskInfoToFile': 0,
                   'Enabled': 1, 'Engine': engine, 'Excludes': '$HOME', 'FollowLinks': 0,
                   'Incremental': 0, 'Nice': 0, 'OldToKeep': 0, 'PkgListsToFile': 0,
                   'Recursive': 1, 'RemoteFolder': '', 'RemoteHost': '', 'RemotePassword': '',
                   'RemotePort': 22, 'RemoteUsername': '', 'Sparse': 0, 'SingleFilesystem': 0}
        path = os.path.join(constants.SETLOC, 'docs.conf')
        config.BackupSetConf(path, create=True).save([SOURCE], options, {'Custom': 'False', 'Entry': '0 0 * 1 0'})
        return backup.SetBackupOperation(path)

    def test_flatpak(self):
        """In a Flatpak, the host gets the same arguments"""
        # Stands in for flatpak-spawn, and runs the command right here
        tools = tempfile.mkdtemp(dir=SCRATCH)
        log = os.path.join(tools, 'log')
        with open(os.path.join(tools, 'flatpak-spawn'), 'w') as fh:
            fh.write('#!/bin/sh\nhost=\nwhile case "$1" in --*) true;; *) false;; esac; do\n[ "$1" = --host ] && host=1\nshift\ndone\n[ "$host" ] || exit 1\necho "$1" >> "%s"\nexec "$@"\n' % log)
        os.chmod(fh.name, 0o755)
        for engine in ['rsync', 'tar', 'tar.gz', 'tar.bz2']:
            with self.subTest(engine=engine), mock.patch.object(constants, 'IS_FLATPAK', True), \
                    mock.patch.dict(os.environ, {'PATH': tools + os.pathsep + os.environ['PATH']}):
                shutil.rmtree(self.destination)
                os.mkdir(self.destination)
                self.assertTrue(self.operation(engine).start())
                [name] = os.listdir(self.destination)
                self.assertTrue(name.startswith('Backup-docs-'), name)
                with open(log) as fh:
                    self.assertIn('nice', fh.read().split())
                os.remove(log)

    def test_user_command_prints_invalid_text(self):
        """That doesn't cost the backup"""
        self.assertTrue(self.operation('tar', before="printf 'a\\377b\\n' >&2").start())
        self.assertEqual(len(os.listdir(self.destination)), 1)

    def test_partial(self):
        operation = self.operation('tar')
        operation.checkPaths = lambda paths: False
        self.assertIs(operation.start(), Result.PARTIAL)

    def test_cancelled(self):
        """However far the backup is, cancelling isn't an error"""
        for step in ['checkPaths', 'prepareDestination', 'parseCommand', 'backupPaths', 'deleteListFiles']:
            with self.subTest(step=step):
                operation = self.operation('tar', before='true')
                original = getattr(operation, step)

                def cancelDuring(*args, operation=operation, original=original):
                    operation.cancelOperation()
                    return original(*args)
                with mock.patch.object(operation, step, cancelDuring):
                    self.assertIs(operation.start(), Result.CANCELLED)
                self.assertEqual(os.listdir(self.destination), [])

    def test_only_success_is_true(self):
        self.assertEqual([result for result in Result if result], [Result.SUCCESS])
