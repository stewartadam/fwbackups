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
import tarfile
import tempfile
import threading
import time
import unittest
from unittest import mock

from fwbackups import capabilities, config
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
        options = config.SetOptions(
            commandBefore=before, destination=self.destination, engine=engine, excludes=['$HOME'], oldToKeep=0,
            pkgListsToFile=False, singleFilesystem=False)
        path = os.path.join(constants.SETLOC, 'docs.conf')
        config.BackupSetConf(path, create=True).save([SOURCE], options, config.SetTimes(entry='0 0 * 1 0'))
        return backup.SetBackupOperation(path)

    def test_flatpak(self):
        """In a Flatpak, the host gets the same arguments"""
        # Stands in for flatpak-spawn, and runs the command right here
        tools = tempfile.mkdtemp(dir=SCRATCH)
        log = os.path.join(tools, 'log')
        with open(os.path.join(tools, 'flatpak-spawn'), 'w') as fh:
            fh.write('#!/bin/sh\nhost=\nwhile case "$1" in --*) true;; *) false;; esac; do\n[ "$1" = --host ] && host=1\nshift\ndone\n[ "$host" ] || exit 1\necho "$1" >> "%s"\nexec "$@"\n' % log)
        os.chmod(fh.name, 0o755)
        for engine in ['rsync', 'tar', 'tar.gz', 'tar.bz2', 'tar.zst']:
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

    def backUpWithPigz(self, script, cores=4):
        """Makes a .tar.gz backup with a stand-in for pigz. Returns the arguments of
        each time that it ran, and checks that the backup can be read."""
        tools = tempfile.mkdtemp(dir=SCRATCH)
        log = os.path.join(tools, 'log')
        with open(os.path.join(tools, 'pigz'), 'w') as fh:
            fh.write('#!/bin/sh\necho "$*" >> "%s"\n%s\n' % (log, script))
        os.chmod(fh.name, 0o755)
        with mock.patch.dict(os.environ, {'PATH': tools + os.pathsep + os.environ['PATH']}), \
                mock.patch.object(os, 'process_cpu_count', return_value=cores):
            self.assertTrue(self.operation('tar.gz').start())
        [name] = os.listdir(self.destination)
        with tarfile.open(os.path.join(self.destination, name), 'r:gz') as archive:
            self.assertEqual(archive.extractfile(os.path.join(SOURCE, 'file').lstrip('/')).read(), b'data')
        if not os.path.exists(log):
            return []
        with open(log) as fh:
            return fh.read().splitlines()

    def test_pigz(self):
        """It compresses .tar.gz backups, and leaves a CPU core free"""
        self.assertEqual(self.backUpWithPigz('exec gzip'), ['-p3'])

    def test_pigz_with_few_cores(self):
        self.assertEqual(self.backUpWithPigz('exit 1', cores=2), [])

    def test_without_pigz(self):
        for found in [mock.Mock(return_value=set()), mock.Mock(side_effect=capabilities.DetectionError('no access'))]:
            with self.subTest(found), mock.patch.object(capabilities, 'detect', found):
                self.assertEqual(self.backUpWithPigz('exit 1'), [])
                found.assert_called()
                shutil.rmtree(self.destination)
                os.mkdir(self.destination)

    @unittest.skipUnless(shutil.which('pigz'), 'needs pigz')
    def test_real_pigz(self):
        self.assertEqual(self.backUpWithPigz('PATH=${PATH#*:} exec pigz "$@"'), ['-p3'])

    def test_pigz_fails(self):
        """An archive that was not compressed completely is not a good backup"""
        with self.assertRaises(AssertionError):
            self.backUpWithPigz('head -c 100 | gzip; exit 1')
        self.assertFalse([name for name in os.listdir(self.destination) if name.startswith('Backup-')])

    def test_zstd(self):
        """Unlike pigz, it is needed, however many cores there are"""
        operation = self.operation('tar.zst')
        with mock.patch.object(os, 'process_cpu_count', return_value=1):
            self.assertIn('--use-compress-program=zstd -T1', operation.parseCommand())
        for found, reason in [(mock.Mock(return_value=set()), 'zstd is not installed'),
                              (mock.Mock(side_effect=capabilities.DetectionError('no access')), 'no access')]:
            with self.subTest(reason), mock.patch.object(capabilities, 'detect', found), self.assertLogs(level='ERROR') as logs:
                self.assertIs(self.operation('tar.zst').start(), Result.FAILED)
                self.assertIn(reason, ''.join(logs.output))
                self.assertEqual(os.listdir(self.destination), [])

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
