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
Tests for uploading over SFTP, against a stand-in for the server.

Needs no network and no SSH server; test.operations.py covers a real one.
"""
import os
import shutil
import stat
import tempfile
import threading
import unittest
from unittest import mock

from fwbackups import OperationCancelled, sftp


class FakeAttributes:
    def __init__(self, mode, size=0):
        self.st_mode = mode
        self.st_size = size


class FakeServer:
    """Stands in for sshclient.SFTPClient, keeping "remote" files in a
    dictionary. Uploading a file whose name is in `failing` raises the error
    for a remote size that does not match; one in `truncating`
    is stored short, without an error."""

    def __init__(self, failing=(), truncating=()):
        self.folders = {'/'}
        self.files = {}
        self.failing = failing
        self.truncating = truncating

    def stat(self, path):
        if path in self.folders:
            return FakeAttributes(stat.S_IFDIR)
        if path in self.files:
            return FakeAttributes(stat.S_IFREG, self.files[path])
        raise OSError('No such file')

    lstat = stat

    def mkdir(self, path):
        self.folders.add(path)

    def put(self, src, dst):
        size = os.path.getsize(src)
        if os.path.basename(src) in self.failing:
            raise OSError('size mismatch in put!  0 != %i' % size)
        if os.path.basename(src) in self.truncating:
            size = size // 2
        self.files[dst] = size
        return FakeAttributes(stat.S_IFREG, size)


class UploadTests(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp(prefix='fwbackups-test-')
        self.source = os.path.join(self.work, 'source')
        os.makedirs(os.path.join(self.source, 'sub', 'deeper'))
        for name in ['a', 'b', os.path.join('sub', 'c'), os.path.join('sub', 'deeper', 'd')]:
            with open(os.path.join(self.source, name), 'w') as fh:
                fh.write('x' * 1000)

    def tearDown(self):
        shutil.rmtree(self.work, ignore_errors=True)

    def test_folder_upload_counts_files_and_bytes(self):
        server = FakeServer()
        stats = {}
        self.assertTrue(sftp.put(server, self.source, '/backups', stats=stats))
        self.assertEqual(stats, {'files': 4, 'localBytes': 4000, 'remoteBytes': 4000})
        self.assertIn('/backups/source/sub/deeper/d', server.files)

    def test_folder_upload_reports_every_failure_and_uploads_the_rest(self):
        server = FakeServer(failing=['b', 'd'])
        stats = {}
        with self.assertRaises(sftp.UploadError) as caught:
            sftp.put(server, self.source, '/backups', stats=stats)
        self.assertEqual(len(caught.exception.errors), 2)
        message = str(caught.exception)
        self.assertIn(os.path.join(self.source, 'b'), message)
        self.assertIn(os.path.join(self.source, 'sub', 'deeper', 'd'), message)
        self.assertIn('size mismatch', message)
        # the files that could be uploaded still were
        self.assertEqual(stats['files'], 2)
        self.assertIn('/backups/source/a', server.files)
        self.assertIn('/backups/source/sub/c', server.files)

    def test_file_upload_failure_is_raised(self):
        server = FakeServer(failing=['a'])
        with self.assertRaises(IOError):
            sftp.put(server, os.path.join(self.source, 'a'), '/backups')

    def test_stats_show_a_short_remote_file(self):
        server = FakeServer(truncating=['a'])
        stats = {}
        self.assertTrue(sftp.put(server, os.path.join(self.source, 'a'), '/backups', stats=stats))
        self.assertEqual(stats, {'files': 1, 'localBytes': 1000, 'remoteBytes': 500})

    def test_missing_source_is_not_uploaded(self):
        self.assertFalse(sftp.put(FakeServer(), os.path.join(self.work, 'missing'), '/backups'))

    def test_folder_upload_stops_when_the_connection_is_lost(self):
        server = FakeServer()
        server.put = mock.Mock(side_effect=sftp.SSHError('Connection lost'))
        with self.assertRaisesRegex(sftp.SSHError, 'Connection lost'):
            sftp.put(server, self.source, '/backups')


class TasksTests(unittest.TestCase):
    """How folders are transferred: several files at once"""

    def test_tasks_run_at_the_same_time(self):
        tasks = sftp._Tasks()
        # Only passed once this many threads wait for each other
        barrier = threading.Barrier(sftp.PARALLEL_TRANSFERS)
        for _number in range(sftp.PARALLEL_TRANSFERS * 3):
            tasks.add(None, barrier.wait, 10)
        self.assertLessEqual(tasks._threads, sftp.PARALLEL_TRANSFERS)
        tasks.finish()

    def test_steps_run_after_their_parts(self):
        done = []

        def folder(name, depth, step):
            for number in range(3):
                child = '%s/%i' % (name, number)
                if depth:
                    childStep = tasks.step(step, done.append, child)
                    tasks.add(childStep, folder, child, depth - 1, childStep)
                else:
                    tasks.add(step, done.append, child)

        tasks = sftp._Tasks()
        step = tasks.step(None, done.append, '')
        tasks.add(step, folder, '', 3, step)
        tasks.finish()
        self.assertEqual(len(done), 1 + 3 + 9 + 27 + 81)
        for position, name in enumerate(done[:-1]):
            self.assertGreater(done.index(os.path.dirname(name).rstrip('/')), position)

    def test_an_error_stops_the_rest(self):
        done = []
        tasks = sftp._Tasks()

        def fail():
            for number in range(1000):
                tasks.add(step, done.append, number)
            raise OperationCancelled

        step = tasks.step(None, done.append, 'step')
        tasks.add(step, fail)
        with self.assertRaises(OperationCancelled):
            tasks.finish()
        self.assertNotIn('step', done)

    def test_nothing_to_do(self):
        sftp._Tasks().finish()
