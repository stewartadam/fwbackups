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
Tests that an error in a thread reaches the code that reports it.

Needs GTK 4 and libadwaita, but no display and no SSH server.
"""
import dataclasses
import os
import socket
import unittest
from unittest import mock

import main_loop
import ssh_server

import fwbackups
from fwbackups import config, sftp, ui
from fwbackups import const as constants
from fwbackups.operations import backup, restore
from fwbackups.ui.restore import RestoreWindow


def listBackups(options, folder='/backups'):
    """Chooses a set with these options in the restore window. Returns the stand-in for the app."""
    path = os.path.join(constants.SETLOC, 'docs.conf')
    if os.path.exists(path):
        os.remove(path)
    conf = config.BackupSetConf(path, create=True)
    conf.save(['/etc'], dataclasses.replace(conf.getOptions(), destinationType='remote (ssh)', remoteFolder=folder, **options),
              config.SetTimes(entry='0 0 * 1 0'))
    app = mock.MagicMock()
    RestoreWindow(app)._populateDates('docs')
    main_loop.runUntil(lambda: app.displayInfo.called)
    return app


class PickyError(Exception):
    """Can't be created from another exception, like some of the SSH errors"""

    def __init__(self, host, reason):
        Exception.__init__(self, '%s: %s' % (host, reason))


class ThreadErrorTests(unittest.TestCase):
    def test_original_exception_is_kept(self):
        for error in (OSError(2, 'missing'), PickyError('nas', 'refused')):
            with self.subTest(type=type(error).__name__):
                thread = fwbackups.runFuncAsThread(mock.Mock(side_effect=error))
                thread.join()
                self.assertIs(thread.exception, error)
                self.assertEqual(thread.retval, -1)
                self.assertIn(str(error), thread.traceback)


class MessageTests(unittest.TestCase):
    def test_each_kind_of_error(self):
        for error, title, reason in [
                (sftp.AuthenticationError('denied'), 'Authentication failed', 'verify the username'),
                (TimeoutError('timed out'), "The server 'nas' is not responding", 'verify your settings'),
                (socket.gaierror(-2, 'Name or service not known'), "A connection to 'nas' could not be established", 'Name or service not known'),
                (sftp.SSHError('Protocol error.'), "A connection to 'nas' could not be established", 'Error: Protocol error. Please'),
                (OSError(), "A connection to 'nas' could not be established", 'Error: OSError. Please'),
                (ValueError('odd'), 'Unexpected error', 'ValueError: odd')]:
            with self.subTest(error=error):
                found = sftp.describeError(error, 'nas')
                self.assertEqual(found[0], title)
                self.assertIn(reason, found[1])


class UnreachableServerTests(unittest.TestCase):
    """Nothing listens on the port: neither the folder nor the settings of the
    set are to blame, so the message must be about the connection."""

    def setUp(self):
        unused = socket.socket()  # bound, but it doesn't listen
        self.addCleanup(unused.close)
        unused.bind(('127.0.0.1', 0))
        self.port = unused.getsockname()[1]
        self.options = {'remoteHost': '127.0.0.1', 'remotePort': self.port,
                        'remoteUsername': 'user', 'remotePassword': 'password'}

    def assertConnectionError(self, logger):
        errors = [call.args[0] for call in logger.error.call_args_list]
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("A connection to '127.0.0.1' could not be established", errors[0])

    def test_backup(self):
        operation = backup.BackupOperation.__new__(backup.BackupOperation)
        operation.logger = mock.Mock()
        operation.options = config.SetOptions(**self.options, remoteFolder='/backups', engine='rsync', destinationType='remote (ssh)')
        self.assertFalse(operation.checkRemoteServer())
        self.assertConnectionError(operation.logger)

    def test_restore(self):
        operation = restore.RestoreOperation.__new__(restore.RestoreOperation)
        operation.logger = mock.Mock()
        operation.options = dataclasses.replace(config.RestoreSettings(
            sourceType=config.SourceType.SET, source='/restored/set', destination='/restored', remoteSource='/backups/set'),
            **self.options)
        self.assertFalse(operation.start())
        self.assertConnectionError(operation.logger)

    def test_test_button_in_the_window(self):
        app = mock.MagicMock()
        ui.fwbackupsApp.testConnection(app, None, mock.Mock(), '127.0.0.1', 'user', 'password', self.port, '/backups')
        main_loop.runUntil(lambda: app.displayInfo.called)
        app.displayInfo.assert_called_once()
        self.assertIn('could not be established', app.displayInfo.call_args.args[1])


class TimeoutTests(unittest.TestCase):
    """The server doesn't answer. That has a message of its own, although a
    timeout is a connection error too."""

    def setUp(self):
        for function in ['testConnection', 'connect']:
            patcher = mock.patch.object(sftp, function, side_effect=TimeoutError('timed out'))
            patcher.start()
            self.addCleanup(patcher.stop)
        self.options = {'remoteHost': 'nas', 'remotePort': 22, 'remoteUsername': 'user', 'remotePassword': 'password'}

    def assertTimeout(self, logger):
        errors = [call.args[0] for call in logger.error.call_args_list]
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("The server 'nas' is not responding", errors[0])

    def test_backup(self):
        operation = backup.BackupOperation.__new__(backup.BackupOperation)
        operation.logger = mock.Mock()
        operation.options = config.SetOptions(**self.options, remoteFolder='/backups', destinationType='remote (ssh)')
        self.assertFalse(operation.checkRemoteServer())
        self.assertTimeout(operation.logger)

    def test_restore(self):
        operation = restore.RestoreOperation.__new__(restore.RestoreOperation)
        operation.logger = mock.Mock()
        operation.options = dataclasses.replace(config.RestoreSettings(
            sourceType=config.SourceType.SET, source='/restored/set', destination='/restored', remoteSource='/backups/set'),
            **self.options)
        self.assertFalse(operation.start())
        self.assertTimeout(operation.logger)

    def test_test_button_in_the_window(self):
        app = mock.MagicMock()
        ui.fwbackupsApp.testConnection(app, None, mock.Mock(), 'nas', 'user', 'password', 22, '/backups')
        main_loop.runUntil(lambda: app.displayInfo.called)
        app.displayInfo.assert_called_once()
        self.assertIn('is not responding', app.displayInfo.call_args.args[1])

    def test_list_of_backups_in_the_restore_window(self):
        app = listBackups(self.options)
        app.displayInfo.assert_called_once()
        self.assertIn('is not responding', app.displayInfo.call_args.args[1])


class MissingFolderTests(unittest.TestCase):
    """The connection works, so the message must be about the folder"""

    def test_list_of_backups_in_the_restore_window(self):
        server = ssh_server.Server()
        self.addCleanup(server.close)
        app = listBackups({'remoteHost': '127.0.0.1', 'remotePort': server.port, 'remoteUsername': 'user',
                           'remotePassword': 'secret'}, '/missing')
        app.displayInfo.assert_called_once()
        self.assertEqual(app.displayInfo.call_args.args[1], 'Previous backups could not be found')


if __name__ == '__main__':
    unittest.main()
