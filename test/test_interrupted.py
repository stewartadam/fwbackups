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
Tests that a backup which is cut off, or which finishes with errors, never
replaces a full one.

Needs tar and rsync, but no network and no SSH server. Everything is written to
a temporary folder.
"""
import dataclasses
import errno
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from fwbackups import config
from fwbackups import const as constants
from fwbackups.operations import backup
from fwbackups.operations.restore import (
    tarfile,  # it can read zstd on all versions of Python
)

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir)
SCRATCH = tempfile.mkdtemp(prefix='fwbackups-test-')
SOURCE = os.path.join(SCRATCH, 'source')
SHIMS = os.path.join(SCRATCH, 'shims')
GOOD = 'Backup-docs-2026-01-02_10-00'
OLDER = 'Backup-docs-2026-01-01_10-00'
EXTENSIONS = {'rsync': '', 'tar': '.tar', 'tar.gz': '.tar.gz', 'tar.bz2': '.tar.bz2', 'tar.zst': '.tar.zst'}


def setUpModule():
    os.mkdir(SOURCE)
    with open(os.path.join(SOURCE, 'file'), 'w') as fh:
        fh.write('new')
    # Stand-ins that do the work, but then hang as if there was more to do,
    # until the file 'hanging' is removed
    os.mkdir(SHIMS)
    for tool in ['tar', 'rsync']:
        path = os.path.join(SHIMS, tool)
        with open(path, 'w') as fh:
            fh.write('#!/bin/sh\n%s "$@"\n' % shutil.which(tool))
            fh.write('[ "$1" = --version ] && exit\n')  # only asked for the log
            fh.write(f'touch "{SCRATCH}/hanging"\nwhile [ -e "{SCRATCH}/hanging" ]; do sleep 0.1; done\n')
        os.chmod(path, 0o755)


def tearDownModule():
    shutil.rmtree(SCRATCH)


class InterruptedBackupTests(unittest.TestCase):
    def setUp(self):
        self.destination = tempfile.mkdtemp(dir=SCRATCH)
        self.processes = []

    def tearDown(self):
        for process in self.processes:
            self.killGroup(process)
        self.stopHanging()

    def killGroup(self, process):
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait()

    def saveSet(self, engine, name='docs', keep=1, incremental=0, paths=(SOURCE,), after='', excludes=(), recursive=True):
        options = config.SetOptions(
            commandAfter=after, destination=self.destination, engine=engine, excludes=list(excludes),
            recursive=recursive, incremental=incremental, oldToKeep=keep, pkgListsToFile=False, singleFilesystem=False)
        setConf = config.BackupSetConf(os.path.join(constants.SETLOC, '%s.conf' % name), create=True)
        setConf.save(list(paths), options, config.SetTimes(entry='0 0 * 1 0'))

    def addBackup(self, name, engine='tar'):
        """Creates a stand-in for a backup that an earlier run made"""
        path = os.path.join(self.destination, name + EXTENSIONS[engine])
        if engine == 'rsync':
            os.mkdir(path)
            path = os.path.join(path, 'old')
        with open(path, 'w') as fh:
            fh.write('old')

    def start(self, *names, hang=False):
        env = dict(os.environ)
        if hang:
            env['PATH'] = SHIMS + os.pathsep + env['PATH']
        process = subprocess.Popen([sys.executable, os.path.join(ROOT, 'bin', 'fwbackups-run.py'), '-l', *names],
                                   env=env, stdout=subprocess.DEVNULL, start_new_session=True)
        self.processes.append(process)
        return process

    def startHanging(self, *names):
        """Starts a backup and returns once it is half way"""
        marker = os.path.join(SCRATCH, 'hanging')
        self.stopHanging()
        process = self.start(*names, hang=True)
        deadline = time.time() + 20
        while not os.path.exists(marker):
            self.assertLess(time.time(), deadline, 'The backup did not start')
            time.sleep(0.05)
        return process

    def stopHanging(self):
        marker = os.path.join(SCRATCH, 'hanging')
        if os.path.exists(marker):
            os.remove(marker)
            time.sleep(0.3)  # until the stand-in has noticed

    def operation(self):
        """Returns the operation of the set 'docs', to run in this process"""
        return backup.SetBackupOperation(os.path.join(constants.SETLOC, 'docs.conf'))

    def log(self):
        with open(constants.LOGLOC) as fh:
            return fh.read()

    def run_(self, *names, status=constants.EXIT_STATUS_OK):
        self.assertEqual(self.start(*names).wait(30), status)

    def listing(self, prefix=''):
        return sorted(name for name in os.listdir(self.destination) if name.startswith(prefix))

    def test_killed(self):
        """A killed backup isn't counted, and the next run cleans it up"""
        for engine, extension in EXTENSIONS.items():
            for keep in [0, 1]:
                with self.subTest(engine=engine, keep=keep):
                    self.destination = tempfile.mkdtemp(dir=SCRATCH)
                    self.saveSet(engine, keep=keep)
                    self.addBackup(GOOD, engine)
                    self.killGroup(self.startHanging('docs'))
                    self.assertEqual(self.listing('Backup-'), [GOOD + extension])
                    self.assertEqual(len(self.listing('Incomplete-Backup-docs-')), 1)
                    # A second one must not get to the good one either
                    self.killGroup(self.startHanging('docs'))
                    self.assertEqual(self.listing('Backup-'), [GOOD + extension])
                    self.assertEqual(len(self.listing('Incomplete-')), 1)
                    self.run_('docs')
                    self.assertEqual(self.listing('Incomplete-'), [])
                    backups = self.listing()
                    self.assertEqual(len(backups), keep + 1)
                    self.assertEqual(GOOD + extension in backups, keep == 1)

    def test_cancelled(self):
        """Cancelling, also by logging out, removes what was written so far"""
        for engine, extension in EXTENSIONS.items():
            for number in [signal.SIGINT, signal.SIGTERM]:
                with self.subTest(engine=engine, signal=number):
                    self.destination = tempfile.mkdtemp(dir=SCRATCH)
                    self.saveSet(engine)
                    self.addBackup(GOOD, engine)
                    process = self.startHanging('docs')
                    process.send_signal(number)
                    process.wait(20)
                    self.assertEqual(self.listing(), [GOOD + extension])
                    # tar or rsync must be gone too, not only its shell
                    self.assertNotEqual(subprocess.call(['pgrep', '-f', self.destination], stdout=subprocess.DEVNULL), 0)

    def test_tool_killed(self):
        """tar or rsync being killed is an interruption, not a finished backup"""
        for engine, extension in EXTENSIONS.items():
            with self.subTest(engine=engine):
                self.destination = tempfile.mkdtemp(dir=SCRATCH)
                self.saveSet(engine)
                self.addBackup(GOOD, engine)
                process = self.startHanging('docs')
                subprocess.check_call(['pkill', '-TERM', '-P', str(process.pid)])
                process.wait(20)
                self.assertEqual(self.listing(), [GOOD + extension])

    def test_terminate_skips_remaining_sets(self):
        self.saveSet('tar')
        self.saveSet('tar', name='other')
        process = self.startHanging('docs', 'other')
        process.terminate()
        process.wait(20)
        self.assertEqual(self.listing(), [])

    def addNumbered(self, *names):
        """Creates stand-ins: 'F1' for full backup 1, 'P2' for partial backup 2"""
        for name in names:
            self.addBackup('%sBackup-docs-2026-01-%02i_10-00' % ('Partial-' if name[0] == 'P' else '', int(name[1:])))

    def runNumbered(self, number, full):
        """Runs a full or a partial tar backup, as if on the given day"""
        paths = [SOURCE] if full else [SOURCE, os.path.join(SCRATCH, 'missing')]
        self.saveSet('tar', keep=self.keep, paths=paths)
        before = set(self.listing())
        self.run_('docs', status=constants.EXIT_STATUS_OK if full else constants.EXIT_STATUS_PARTIAL)
        new = [name for name in self.listing() if name not in before]
        self.assertEqual(len(new), 1)
        self.assertEqual(new[0].startswith('Backup-'), full)
        os.remove(os.path.join(self.destination, new[0]))
        self.addNumbered('%s%i' % ('F' if full else 'P', number))

    def numbered(self):
        """Returns the backups at the destination as in addNumbered()"""
        names = sorted(self.listing(), key=lambda name: name.split('docs-')[1])
        return ' '.join('%s%i' % ('P' if name.startswith('Partial-') else 'F', int(name.split('docs-')[1][8:10])) for name in names)

    def test_private_while_running(self):
        for engine in EXTENSIONS:
            with self.subTest(engine=engine):
                self.saveSet(engine)
                self.startHanging('docs')
                modes = [oct(os.stat(os.path.join(self.destination, name)).st_mode & 0o777)
                         for name in os.listdir(self.destination) if name.startswith('Incomplete-')]
                self.assertEqual(modes, ['0o700' if engine == 'rsync' else '0o600'])
                self.tearDown()

    def test_no_backup_if_the_tool_does_not_start(self):
        for engine in EXTENSIONS:
            with self.subTest(engine=engine):
                self.saveSet(engine)
                operation = self.operation()
                operation.parseCommand = lambda: ['missing-tool']
                self.assertFalse(operation.start())
                self.assertEqual(os.listdir(self.destination), [])

    def test_empty_backup_without_errors_is_kept(self):
        # Only / itself, so there is nothing in the backup folder
        self.saveSet('rsync', paths=['/'], excludes=['/?*'])
        operation = self.operation()
        self.assertTrue(operation.start())
        self.assertEqual(os.listdir(self.destination), [os.path.basename(operation.dest)])

    def test_errors_make_partial_backup(self):
        """A backup that ran to the end is kept, but marked if it had errors"""
        for engine, extension in EXTENSIONS.items():
            with self.subTest(engine=engine):
                self.destination = tempfile.mkdtemp(dir=SCRATCH)
                output = os.path.join(self.destination, 'after')
                self.saveSet(engine, keep=0, paths=[SOURCE, os.path.join(SCRATCH, 'missing')],
                             after='ls -d "[destination]/[backup]" > "%s"' % output)
                self.addBackup(GOOD, engine)
                self.run_('docs', status=constants.EXIT_STATUS_PARTIAL)
                self.assertEqual(self.listing('Backup-'), [GOOD + extension])
                self.assertEqual(len(self.listing('Partial-Backup-docs-')), 1)
                self.assertEqual(self.listing('Incomplete-'), [])
                with open(output) as fh:  # [backup] is the name that it really got
                    self.assertEqual(os.path.basename(fh.read().strip()), self.listing('Partial-')[0])

    def test_partial_backups_share_the_limit(self):
        """Partial backups go first, and never replace a full one"""
        self.keep = 2
        self.addNumbered('F1')
        for number, full, expected in [
                (2, False, 'F1 P2'),
                (3, False, 'F1 P2 P3'),
                (4, False, 'F1 P3 P4'),
                (5, False, 'F1 P4 P5'),
                (6, True, 'F1 P5 F6'),
                (7, True, 'F1 F6 F7'),
                (8, True, 'F6 F7 F8')]:
            self.runNumbered(number, full)
            self.assertEqual(self.numbered(), expected)

    def test_partial_backup_when_all_are_full(self):
        """One partial backup is kept on top of the full ones"""
        self.keep = 1
        self.addNumbered('F1', 'F2')
        for number, full, expected in [
                (3, False, 'F1 F2 P3'),
                (4, False, 'F1 F2 P4'),
                (5, True, 'F2 F5')]:
            self.runNumbered(number, full)
            self.assertEqual(self.numbered(), expected)

    def test_interruption_keeps_full_backups(self):
        """Full backups are only removed once there is a new full one"""
        self.saveSet('tar', keep=1)
        self.addNumbered('F1', 'F2')
        self.startHanging('docs').terminate()
        self.processes[-1].wait(20)
        self.assertEqual(self.numbered(), 'F1 F2')

    def test_partial_incremental(self):
        """The updated folder is marked, and completed by the next run"""
        self.saveSet('rsync', keep=0, incremental=1, paths=[SOURCE, os.path.join(SCRATCH, 'missing')])
        self.addBackup(OLDER, 'tar')
        self.addBackup(GOOD, 'rsync')
        self.run_('docs', status=constants.EXIT_STATUS_PARTIAL)
        self.assertEqual(self.listing('Backup-'), [OLDER + '.tar'])
        self.assertEqual(len(self.listing('Partial-Backup-docs-')), 1)
        self.saveSet('rsync', keep=0, incremental=1)
        self.run_('docs')
        self.assertEqual(len(self.listing()), 1)
        self.assertEqual(self.listing(), self.listing('Backup-docs-'))

    def test_retention(self):
        """The number of old backups to keep doesn't include the new one"""
        self.saveSet('tar', keep=1)
        self.addBackup(OLDER)
        self.addBackup(GOOD)
        self.run_('docs')
        self.assertEqual(len(self.listing()), 2)
        self.assertIn(GOOD + '.tar', self.listing())

    def test_old_backups_of_each_kind_are_removed(self):
        """Archives, folders and links; what a link points to is kept"""
        self.saveSet('tar')
        outside = tempfile.mkdtemp(dir=SCRATCH)
        with open(os.path.join(outside, 'file'), 'w') as fh:
            fh.write('old')
        self.addBackup(OLDER, 'tar')
        self.addBackup(GOOD, 'rsync')
        os.symlink(outside, os.path.join(self.destination, 'link'))
        operation = self.operation()
        with mock.patch.object(operation, 'onError') as onError:
            operation.removeBackups([OLDER + '.tar', GOOD, 'link'])
            onError.assert_not_called()
            self.assertEqual(self.listing(), [])
            self.assertEqual(os.listdir(outside), ['file'])
            operation.removeBackups(['missing'])
            onError.assert_called_once()

    def test_backup_that_cannot_be_removed_is_logged(self):
        self.saveSet('tar')
        self.addBackup(GOOD, 'rsync')
        operation = self.operation()
        with mock.patch('os.rmdir', side_effect=PermissionError(1, 'Operation not permitted')):
            operation.removeBackups([GOOD])
        self.assertIn('Error handling file `%s\'' % os.path.join(self.destination, GOOD), self.log())
        self.assertIn("PermissionError(1, 'Operation not permitted')", self.log())

    def test_archive_source_lost_after_check(self):
        other = tempfile.mkdtemp(dir=SCRATCH)
        self.addBackup(GOOD)
        scan = os.scandir

        def denied(path):
            if path == other:
                raise PermissionError(path)
            return scan(path)

        for engine in ['tar', 'tar.gz', 'tar.bz2', 'tar.zst']:
            for recursive, missing in [(True, True), (False, True), (False, False)]:
                with self.subTest(engine=engine, recursive=recursive, missing=missing):
                    os.makedirs(other, exist_ok=True)
                    self.saveSet(engine, keep=0, paths=[other, SOURCE], recursive=recursive)
                    operation = self.operation()
                    check = operation.checkPaths

                    def checked(paths, check=check, missing=missing):
                        self.assertTrue(check(paths))
                        if missing:
                            os.rmdir(other)
                        return True

                    with mock.patch.object(operation, 'checkPaths', checked), mock.patch('os.scandir', denied):
                        self.assertFalse(operation.start())
                    self.assertEqual(self.listing('Backup-'), [GOOD + '.tar'])
                    self.assertTrue(os.path.basename(operation.dest).startswith('Partial-Backup-'))
                    with tarfile.open(operation.dest) as archive:
                        self.assertIn(os.path.join(SOURCE.lstrip('/'), 'file'), archive.getnames())
                    os.remove(operation.dest)

    def test_sync_error_keeps_last_backup(self):
        self.saveSet('tar', keep=0)
        for code, sameMinute in [(errno.EIO, False), (errno.ENOSPC, True)]:
            with self.subTest(code=code):
                operation = self.operation()
                old = os.path.basename(operation.dest) if sameMinute else GOOD + '.tar'
                self.addBackup(old[:-4])
                with mock.patch.object(backup, 'os', wraps=os) as system:
                    system.fsync.side_effect = OSError(code, os.strerror(code))
                    self.assertEqual(operation.start(), backup.Result.FAILED)
                system.fsync.assert_called_once()
                self.assertEqual(self.listing('Backup-'), [old])
                with open(os.path.join(self.destination, old)) as fh:
                    self.assertEqual(fh.read(), 'old')
                os.remove(os.path.join(self.destination, old))

    def test_unsupported_sync(self):
        self.saveSet('tar')
        operation = self.operation()
        with mock.patch.object(backup, 'os', wraps=os) as system:
            system.fsync.side_effect = OSError(errno.ENOTSUP, 'unsupported')
            self.assertTrue(operation.start())
        system.fsync.assert_called_once()

    def test_same_minute(self):
        """A second run in the same minute replaces the first, and only that"""
        self.saveSet('tar')
        self.addBackup(GOOD)
        if time.localtime().tm_sec > 45:  # don't let the minute change in between
            time.sleep(61 - time.localtime().tm_sec)
        self.run_('docs')
        self.run_('docs')
        self.assertIn(GOOD + '.tar', self.listing())
        self.assertEqual(len(self.listing()), 2)

    def test_other_set(self):
        """Set `docs' leaves the backups of a set named `docs-old' alone"""
        others = ['Backup-docs-old-2026-01-0%i_10-00' % day for day in [1, 2, 3]]
        others.append('Incomplete-Backup-docs-old-2026-01-04_10-00')
        for name in others:
            self.addBackup(name)
        self.saveSet('tar', keep=0)
        self.run_('docs')
        for name in others:
            self.assertIn(name + '.tar', self.listing())

    def test_second_run_is_skipped(self):
        """A set isn't backed up twice at the same time"""
        for engine, incremental in [('tar', 0), ('rsync', 1)]:
            with self.subTest(engine=engine):
                self.destination = tempfile.mkdtemp(dir=SCRATCH)
                self.saveSet(engine, incremental=incremental, paths=[SOURCE, SHIMS])
                self.addBackup(GOOD, engine)
                first = self.startHanging('docs')
                before = self.listing()
                self.run_('docs', status=constants.EXIT_STATUS_FAILED)
                self.assertEqual(self.listing(), before)
                self.assertIn("Another backup of set `docs' is still running", self.log())
                while first.poll() is None:  # it hangs once for each path
                    self.stopHanging()
                self.assertEqual(self.listing('Incomplete-'), [])
                newest = os.path.join(self.destination, self.listing()[-1])
                self.assertNotIn(GOOD, newest)
                for path in [SOURCE, SHIMS]:
                    path = path.lstrip('/')
                    if engine == 'tar':
                        self.assertIn(path, subprocess.check_output(['tar', 'tf', newest], text=True))
                    else:
                        self.assertTrue(os.path.isdir(os.path.join(newest, path)))

    def test_orphaned_tool_holds_the_lock(self):
        """If only fwbackups is killed, its tar may still be writing"""
        self.saveSet('tar')
        self.addBackup(GOOD)
        process = self.startHanging('docs')
        process.kill()
        process.wait()
        before = self.listing()
        self.run_('docs', status=constants.EXIT_STATUS_FAILED)
        self.assertEqual(self.listing(), before)
        self.stopHanging()
        self.run_('docs')
        self.assertEqual(self.listing('Incomplete-'), [])
        self.assertEqual(len(self.listing('Backup-')), 2)

    def test_no_lock_support(self):
        """Without file locks, backups work but nothing incomplete is removed"""
        for engine, incremental in [('tar', 0), ('rsync', 1)]:
            with self.subTest(engine=engine):
                self.destination = tempfile.mkdtemp(dir=SCRATCH)
                self.saveSet(engine, keep=0, incremental=incremental)
                self.addBackup(GOOD, engine)
                self.addBackup('Incomplete-' + OLDER, engine)
                with mock.patch('fcntl.flock', side_effect=OSError(errno.ENOLCK, 'No locks available')):
                    self.assertTrue(self.operation().start())
                self.assertEqual(len(self.listing('Backup-')), 1)
                self.assertEqual(self.listing('Incomplete-'), ['Incomplete-' + OLDER + EXTENSIONS[engine]])

    def test_missing_list_file(self):
        """A temporary file that is gone doesn't cost a finished backup"""
        self.saveSet('tar')
        operation = self.operation()

        def createPkgLists():
            return [os.path.join(operation.createListsFolder(), 'gone')]
        with mock.patch.object(operation, 'createPkgLists', createPkgLists):
            operation.options = dataclasses.replace(operation.options, pkgListsToFile=True)
            self.assertTrue(operation.start())
        self.assertEqual(len(self.listing('Backup-')), 1)

    def test_no_temporary_files_are_left(self):
        """However the backup ends"""
        self.saveSet('tar')
        temp = tempfile.mkdtemp(dir=SCRATCH)

        def cancel(*args):
            operation.cancelOperation()
            operation.ifCancel()
        for backupPaths in [cancel, mock.Mock(side_effect=OSError('No space left on device')), mock.Mock(return_value=False)]:
            operation = self.operation()
            with self.subTest(backupPaths=backupPaths), mock.patch.object(tempfile, 'tempdir', temp), \
                    mock.patch.object(operation, 'backupPaths', side_effect=backupPaths) as run:
                operation.options = dataclasses.replace(operation.options, pkgListsToFile=True, diskInfoToFile=True)
                self.assertFalse(operation.start())
                self.assertIn(operation.listsPath, run.call_args.args[0])
                self.assertEqual(os.listdir(os.path.join(temp, backup.OWN_TEMP_NAME)), [])

    def oneTime(self, lists=False):
        options = config.BackupOptions(destination=self.destination, pkgListsToFile=lists, singleFilesystem=False)
        return backup.OneTimeBackupOperation(config.OneTimeSettings([SOURCE], options))

    def test_one_time_inventory_cleanup(self):
        operation = self.oneTime(lists=True)

        def fail():
            folder = operation.createListsFolder()
            open(os.path.join(folder, 'unfinished'), 'w').close()
            raise RuntimeError('inventory failed')

        with mock.patch.object(operation, 'createPkgLists', fail), self.assertRaisesRegex(RuntimeError, 'inventory failed'):
            operation.start()
        self.assertFalse(os.path.exists(operation.listsPath.split('/./')[0]))

    def test_one_time_cancel_during_inventory(self):
        operation = self.oneTime(lists=True)

        def cancel():
            operation.createListsFolder()
            operation.cancelOperation()
            operation.ifCancel()

        with mock.patch.object(operation, 'createPkgLists', cancel):
            self.assertEqual(operation.start(), backup.Result.CANCELLED)
        self.assertFalse(os.path.exists(operation.listsPath.split('/./')[0]))

    def test_one_time_same_minute(self):
        """A second one-time backup doesn't write to the first one's file"""
        operation = self.oneTime(lists=True)
        open(operation.workDest, 'w').close()
        with mock.patch.object(operation, 'createPkgLists') as create:
            self.assertFalse(operation.start())
        create.assert_not_called()
        self.assertEqual(self.listing(), [os.path.basename(operation.workDest)])
        os.remove(operation.workDest)
        self.assertTrue(operation.start())
        self.assertEqual(self.listing(), [os.path.basename(operation.dest)])

    def test_command_after(self):
        """The command after the backup finds it under its final name"""
        output = os.path.join(SCRATCH, 'after')
        self.saveSet('tar', after='ls "[destination]/[backup]" > "%s"' % output)
        self.run_('docs')
        with open(output) as fh:
            self.assertEqual(fh.read().strip(), os.path.join(self.destination, self.listing()[0]))

    def test_command_after_a_backup_that_cannot_start(self):
        """That is when a notification matters most"""
        output = os.path.join(SCRATCH, 'after-failure')
        after = 'echo "[successful]" > "%s"' % output
        blocked = os.path.join(SCRATCH, 'blocked')
        open(blocked, 'w').close()
        with socket.create_server(('127.0.0.1', 0)) as unused:
            port = unused.getsockname()[1]
        for name, paths, changes in [
                ('destination', [SOURCE], {'destination': os.path.join(blocked, 'folder')}),
                ('server', [SOURCE], {'destinationType': 'remote (ssh)', 'remoteHost': '127.0.0.1', 'remotePort': port,
                                      'remoteUsername': 'user', 'remoteFolder': '/backups'}),
                ('no paths', [], {})]:
            with self.subTest(name):
                self.saveSet('tar', after=after)
                path = os.path.join(constants.SETLOC, 'docs.conf')
                conf = config.BackupSetConf(path)
                conf.save(paths, dataclasses.replace(conf.getOptions(), **changes), config.SetTimes(entry='0 0 * 1 0'))
                self.assertFalse(backup.SetBackupOperation(path).start())
                with open(output) as fh:
                    self.assertEqual(fh.read(), '0\n')
                os.remove(output)

    def test_incremental(self):
        """An incremental backup keeps the previous name until it is updated"""
        self.saveSet('rsync', keep=0, incremental=1)
        self.addBackup(OLDER, 'tar')
        self.addBackup(GOOD, 'rsync')
        for stop in [self.killGroup, lambda process: (process.terminate(), process.wait(20))]:
            stop(self.startHanging('docs'))
            self.assertEqual(self.listing(), [OLDER + '.tar', GOOD])
        self.run_('docs')
        self.assertEqual(len(self.listing()), 1)
        backup = self.listing('Backup-docs-')[0]
        self.assertNotEqual(backup, GOOD)
        self.assertTrue(os.path.exists(os.path.join(self.destination, backup, SOURCE.lstrip('/'), 'file')))

    def test_first_incremental_continues(self):
        """A first incremental backup that is cut off isn't started over"""
        self.saveSet('rsync', keep=0, incremental=1)
        self.killGroup(self.startHanging('docs'))
        partial = self.listing('Incomplete-')
        self.assertEqual(self.listing(), partial)
        inode = os.stat(os.path.join(self.destination, partial[0])).st_ino
        self.run_('docs')
        self.assertEqual(self.listing(), self.listing('Backup-docs-'))
        self.assertEqual(os.stat(os.path.join(self.destination, self.listing()[0])).st_ino, inode)
