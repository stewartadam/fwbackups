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
Tests that the commands of a set run when they should, with their tokens filled
in, and that passwords never reach the log.

Needs tar. The SSH server runs inside the test, on a free local port.
"""
import os
import shutil
import socket
import tempfile
import threading
import unittest
from unittest import mock

import paramiko
import test_ssh_folder

from fwbackups import config, fwlogger, sftp
from fwbackups import const as constants
from fwbackups.operations import backup, restore

PASSWORD = 'Tr0ub4dor-&-3'


class SSHServer(test_ssh_folder.SSHServer):
    def check_auth_password(self, username, password):
        return paramiko.AUTH_SUCCESSFUL if password == PASSWORD else paramiko.AUTH_FAILED


def serve(listener, key):
    while True:
        try:
            connection = listener.accept()[0]
        except OSError:  # closed
            return
        transport = paramiko.Transport(connection)
        transport.add_server_key(key)
        transport.set_subsystem_handler('sftp', paramiko.SFTPServer, test_ssh_folder.FileServer)
        # With an event, it neither waits for the client nor raises its errors here
        transport.start_server(threading.Event(), SSHServer())


def setUpModule():
    global listener
    listener = socket.create_server(('127.0.0.1', 0))
    threading.Thread(target=serve, args=(listener, paramiko.ECDSAKey.generate()), daemon=True).start()


def tearDownModule():
    listener.close()


class SetTestCase(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.work)
        self.source = os.path.join(self.work, 'source')
        self.destination = os.path.join(self.work, 'backups')
        self.output = os.path.join(self.work, 'output')
        os.mkdir(self.source)
        os.mkdir(self.destination)
        with open(os.path.join(self.source, 'file'), 'w') as fh:
            fh.write('content')
        self.messages = []
        logger = fwlogger.getLogger()
        logger.connect(self.onLog)
        self.addCleanup(logger.unconnect, self.onLog)

    def onLog(self, severity, message):
        self.messages.append((severity, message))

    def prepare(self, paths=None, **options):
        """Saves the set and returns the operation to back it up"""
        path = os.path.join(constants.SETLOC, 'my docs.conf')
        if os.path.exists(path):
            os.remove(path)
        conf = config.BackupSetConf(path, create=True)
        conf.save(paths or [self.source], {**conf.getOptions(), 'Destination': self.destination, 'PkgListsToFile': 0, **options},
                  {'Custom': False, 'Entry': '0 0 * * *'})
        return backup.SetBackupOperation(path)

    def read(self):
        """Returns what the commands of the set wrote, if anything"""
        if not os.path.exists(self.output):
            return None
        with open(self.output) as fh:
            return fh.read()


class CommandTests(SetTestCase):
    def after(self, text='[successful]'):
        return {'CommandAfter': 'echo "%s" >> "%s"' % (text, self.output)}

    def test_order(self):
        # The command before the backup can still change what is backed up
        operation = self.prepare(CommandBefore='echo before > "%s"; touch "%s/new"' % (self.output, self.source),
                                 **self.after('after $(tar tf "[destination]/[backup]" | grep -c new)'))
        self.assertTrue(operation.start(), self.messages)
        self.assertEqual(self.read(), 'before\nafter 1\n')

    def test_successful(self):
        self.assertTrue(self.prepare(**self.after()).start(), self.messages)
        self.assertEqual(self.read(), '1\n')

    def test_after_a_backup_with_errors(self):
        operation = self.prepare(paths=[self.source, os.path.join(self.work, 'missing')], **self.after('[successful] [backup]'))
        self.assertFalse(operation.start())
        self.assertEqual(self.read(), '0 %s\n' % os.listdir(self.destination)[0])

    def test_after_a_backup_that_failed(self):
        operation = self.prepare(**self.after())
        with mock.patch.object(operation, 'backupPaths', side_effect=OSError('No space left on device')):
            self.assertFalse(operation.start())
        self.assertEqual(self.read(), '0\n')

    def test_not_after_a_cancelled_backup(self):
        operation = self.prepare(**self.after())

        def cancel(*args):
            operation.cancelOperation()
            operation.ifCancel()

        with mock.patch.object(operation, 'backupPaths', cancel):
            self.assertEqual(operation.start(), -2)
        self.assertIsNone(self.read())

    def test_failing_commands_are_reported(self):
        operation = self.prepare(CommandBefore='echo no drive >&2; exit 3')
        self.assertTrue(operation.start(), self.messages)
        errors = ''.join(message for severity, message in self.messages if severity == 'ERROR')
        self.assertIn('status 3', errors)
        self.assertIn('no drive', errors)


class TokenTests(SetTestCase):
    ALL = '[set]|[date]|[backup]|[destination]|[remote_host]|[remote_username]|[remote_port]|[remote_password]'

    def test_local(self):
        operation = self.prepare()
        self.assertEqual(operation.tokens_replace('[set]|[date]|[backup]|[destination]', operation.date), '|'.join([
            'my docs', operation.date, 'Backup-my docs-%s.tar' % operation.date, self.destination]))

    def test_remote(self):
        operation = self.prepare(DestinationType='remote (ssh)', RemoteFolder='/srv/backups', RemoteHost='example.com',
                                 RemotePort=2222, RemoteUsername='me', RemotePassword=config.encodePassword(PASSWORD))
        self.assertEqual(operation.tokens_replace(self.ALL, operation.date), '|'.join([
            'my docs', operation.date, 'Backup-my docs-%s.tar' % operation.date, '/srv/backups',
            'example.com', 'me', '2222', PASSWORD]))

    def test_successful(self):
        operation = self.prepare()
        for successful, expected in [(True, 'exit 1'), (False, 'exit 0'), (None, 'exit [successful]')]:
            self.assertEqual(operation.tokens_replace('exit [successful]', operation.date, successful), expected)

    def test_other_text_is_left_alone(self):
        operation = self.prepare()
        for text, expected in [
                (r'echo \[set] \[destination]', 'echo [set] [destination]'),  # escaped
                (r'\[set] [set]', '[set] my docs'),
                ('[set][set] x[set]x', 'my docsmy docs xmy docsx'),
                ('[unknown] [Set] [ -e "$HOME" ] && ls [a-z]* %F \\n', '[unknown] [Set] [ -e "$HOME" ] && ls [a-z]* %F \\n'),
                ('one [set]\ntwo [set]', 'one my docs\ntwo my docs')]:
            with self.subTest(text=text):
                self.assertEqual(operation.tokens_replace(text, operation.date, True), expected)


class PrivacyTests(SetTestCase):
    def server(self, password=PASSWORD, port=None):
        return {'RemoteHost': '127.0.0.1', 'RemotePort': port or listener.getsockname()[1],
                'RemoteUsername': 'user', 'RemotePassword': config.encodePassword(password)}

    def assertNotLogged(self, password):
        with open(constants.LOGLOC, encoding='utf-8') as fh:
            log = fh.read()
        self.assertIn(self.messages[-1][1], log)
        for text in [log, *(message for severity, message in self.messages)]:
            self.assertNotIn(password, text)
            self.assertNotIn(config.encodePassword(password), text)

    def test_backup(self):
        # The password also gets into the command
        command = 'echo "[remote_password]" > "%s"; exit 1' % self.output
        for engine in ['rsync', 'tar']:
            with self.subTest(engine=engine):
                operation = self.prepare(Engine=engine, DestinationType='remote (ssh)', RemoteFolder=self.destination,
                                         CommandAfter=command, **self.server())
                self.assertTrue(operation.start(), self.messages)
                self.assertEqual(self.read(), PASSWORD + '\n')
                self.assertNotLogged(PASSWORD)

    def test_failed_backup(self):
        with socket.create_server(('127.0.0.1', 0)) as unused:
            port = unused.getsockname()[1]
        for name, options, password in [
                ('wrong password', self.server('Wr0ng-Pa55word'), 'Wr0ng-Pa55word'),
                ('no server', self.server(port=port), PASSWORD),
                ('missing folder', {**self.server(), 'RemoteFolder': '/missing'}, PASSWORD)]:
            with self.subTest(name):
                self.messages.clear()
                operation = self.prepare(**{'DestinationType': 'remote (ssh)', 'RemoteFolder': self.destination, **options})
                self.assertFalse(operation.start())
                self.assertIn('ERROR', [severity for severity, message in self.messages])
                self.assertNotLogged(password)

    def test_unexpected_error(self):
        # This one is logged with a traceback
        operation = self.prepare(DestinationType='remote (ssh)', RemoteFolder=self.destination, Engine='rsync', **self.server())
        with mock.patch.object(sftp, 'put', side_effect=TypeError('unexpected')):
            self.assertFalse(operation.start())
        self.assertIn('Traceback', ''.join(message for severity, message in self.messages))
        self.assertNotLogged(PASSWORD)

    def test_restore(self):
        for name, options, password in [
                ('wrong password', self.server('Wr0ng-Pa55word'), 'Wr0ng-Pa55word'),
                ('missing source', self.server(), PASSWORD)]:
            with self.subTest(name):
                self.messages.clear()
                path = os.path.join(self.work, 'restore.conf')
                config.RestoreConf(path, create=True).save({
                    'SourceType': 'remote folder (SSH)', 'Source': '', 'Destination': self.work + '/restored',
                    'RemoteSource': self.work + '/missing', **options})
                self.assertFalse(restore.RestoreOperation(path).start())
                self.assertIn('ERROR', [severity for severity, message in self.messages])
                self.assertNotLogged(password)
