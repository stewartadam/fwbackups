#!/usr/bin/python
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
Tests that connections follow the user's ~/.ssh/config.

The SSH server runs inside the test, on a free local port.
"""
import logging
import os
import socket
import threading
import unittest
from unittest import mock

import paramiko

from fwbackups import config
from fwbackups import const as constants
from fwbackups import fwlogger
from fwbackups import sftp
from fwbackups import sshconfig
from fwbackups import widgets
from fwbackups.operations import backup

SSH = os.path.join(constants.USERHOME, '.ssh')
CONFIG = os.path.join(SSH, 'config')
KEY = paramiko.ECDSAKey.generate()

# The server logs each connection that fwbackups closes as an error
logging.getLogger('paramiko').addHandler(logging.NullHandler())


class SSHServer(paramiko.ServerInterface):
    """Lets in `me' with the password `secret' or KEY, and nobody else"""

    def check_auth_password(self, username, password):
        return paramiko.AUTH_SUCCESSFUL if (username, password) == ('me', 'secret') else paramiko.AUTH_FAILED

    def check_auth_publickey(self, username, key):
        return paramiko.AUTH_SUCCESSFUL if username == 'me' and key == KEY else paramiko.AUTH_FAILED

    def get_allowed_auths(self, username):
        return 'password,publickey'

    def check_channel_request(self, kind, chanid):
        return paramiko.OPEN_SUCCEEDED


class FileServer(paramiko.SFTPServerInterface):
    """Has nothing but folders"""

    def stat(self, path):
        return paramiko.SFTPAttributes.from_stat(os.stat(SSH))

    lstat = stat


def serve(listener, key):
    while True:
        try:
            connection = listener.accept()[0]
        except OSError:  # closed
            return
        transport = paramiko.Transport(connection)
        transport.add_server_key(key)
        transport.set_subsystem_handler('sftp', paramiko.SFTPServer, FileServer)
        transport.start_server(server=SSHServer())


def setUpModule():
    global environment, listener, port
    environment = dict(os.environ)
    os.environ.pop('SSH_AUTH_SOCK', None)  # no keys from the user's agent
    os.mkdir(SSH)
    listener = socket.create_server(('127.0.0.1', 0))
    port = listener.getsockname()[1]
    threading.Thread(target=serve, args=(listener, paramiko.ECDSAKey.generate()), daemon=True).start()


def tearDownModule():
    listener.close()
    os.environ.update(environment)


class SSHConfigTestCase(unittest.TestCase):
    def setUp(self):
        self.messages = []
        patcher = mock.patch.object(fwlogger.getLogger(), 'logmsg', lambda severity, message: self.messages.append((severity, message)))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(lambda: os.path.lexists(CONFIG) and os.remove(CONFIG))

    def configure(self, text):
        with open(CONFIG, 'w') as fh:
            fh.write(text)

    def severities(self):
        return [severity for severity, _message in self.messages]


class ConnectionTests(SSHConfigTestCase):
    """Real connections, with the arguments that the backup operations use"""

    def writeKey(self, name, password=None):
        path = os.path.join(SSH, name)
        KEY.write_private_key_file(path, password)
        self.addCleanup(os.remove, path)

    def test_alias_with_port_user_and_key(self):
        self.writeKey('backup')
        self.configure('Host nas\n  HostName 127.0.0.1\n  Port %s\n  User me\n  IdentityFile ~/.ssh/backup\n' % port)
        self.assertTrue(sftp.testConnection('nas', '', '', '', '/'))

    def test_password_with_unusable_keys(self):
        """These make paramiko raise an error instead of trying the password"""
        with open(os.path.join(SSH, 'binary'), 'wb') as fh:
            fh.write(b'\x30\x82\xff\xfe')
        self.configure('Host *\n  IdentityFile ~/.ssh/missing\n  IdentityFile ~/.ssh\n  IdentityFile ~/.ssh/binary\n')
        self.assertTrue(sftp.testConnection('127.0.0.1', 'me', 'secret', port, '/'))

    def test_encrypted_key_without_password(self):
        """The key can't be used, but that has to be a failed login"""
        self.writeKey('encrypted', 'passphrase')
        self.configure('Host *\n  IdentityFile ~/.ssh/encrypted\n')
        with self.assertRaises(paramiko.AuthenticationException):
            sftp.testConnection('127.0.0.1', 'me', '', port, '/')

    def test_encrypted_key_with_password(self):
        self.writeKey('encrypted', 'passphrase')
        self.configure('Host *\n  IdentityFile ~/.ssh/encrypted\n')
        self.assertTrue(sftp.testConnection('127.0.0.1', 'me', 'passphrase', port, '/'))

    def test_missing_configuration(self):
        self.assertTrue(sftp.testConnection('127.0.0.1', 'me', 'secret', port, '/'))
        self.assertEqual(self.messages, [])

    def test_unreadable_configurations(self):
        for content in [b'nonsense\n', b'Host "nas\n', b'Match host\n', b'Host \xff\xfe\n',
                        b'Host *\n  CanonicalizeHostname yes\n', b'Host *\n  CanonicalizeMaxDots x\n']:
            with self.subTest(content):
                self.messages.clear()
                with open(CONFIG, 'wb') as fh:
                    fh.write(content)
                # few enough dots to be canonicalized
                host = 'localhost' if b'yes' in content else '127.0.0.1'
                self.assertTrue(sftp.testConnection(host, 'me', 'secret', port, '/'))
                self.assertEqual(self.severities(), ['WARNING'])

    def test_configuration_is_a_folder(self):
        os.mkdir(CONFIG)
        try:
            self.assertTrue(sftp.testConnection('127.0.0.1', 'me', 'secret', port, '/'))
        finally:
            os.rmdir(CONFIG)
        self.assertEqual(self.severities(), ['WARNING'])


class ResolveTests(SSHConfigTestCase):
    """What is used if the backup set and the configuration differ"""

    def resolve(self, username='', port=22):
        return sshconfig.resolve('nas', username, '', port)

    def test_filled_in_settings_win(self):
        self.configure('Host nas\n  HostName nas.lan\n  Port 2222\n  User other\n')
        self.assertEqual(self.resolve('me', 2200), ('nas.lan', 'me', 2200, []))

    def test_configured_port_is_used_if_none_is_filled_in(self):
        self.configure('Host nas\n  Port 2222\n')
        self.assertEqual(self.resolve('me', ''), ('nas', 'me', 2222, []))
        self.assertEqual(sshconfig.configuredPort('nas'), 2222)

    def test_default_port_that_was_filled_in_is_kept(self):
        """Sets saved before the port was optional have it"""
        self.configure('Host nas\n  Port 2222\n')
        self.assertEqual(self.resolve('me', '22'), ('nas', 'me', 22, []))

    def test_no_port_at_all(self):
        self.assertEqual(self.resolve('me', ''), ('nas', 'me', 22, []))
        self.assertEqual(sshconfig.configuredPort('nas'), 22)

    def test_invalid_ports(self):
        for port in ('ssh', '0', '99999'):
            with self.subTest(port):
                self.messages.clear()
                self.configure('Host nas\n  Port %s\n' % port)
                self.assertEqual(self.resolve('me', ''), ('nas', 'me', 22, []))
                self.assertIn('WARNING', self.severities())

    def test_other_hosts_are_not_affected(self):
        self.configure('Host other\n  HostName other.lan\n  Port 2222\n  User other\n')
        self.assertEqual(self.resolve('me'), ('nas', 'me', 22, []))

    def test_comments_after_values(self):
        self.configure('Host nas\n  HostName nas.lan # upstairs\n  User me # not root\n')
        self.assertEqual(self.resolve(), ('nas.lan', 'me', 22, []))

    def test_match(self):
        self.configure('Match originalhost nas\n  HostName nas.lan\nMatch originalhost other\n  HostName other.lan\n')
        self.assertEqual(self.resolve('me'), ('nas.lan', 'me', 22, []))

    def test_match_with_unknown_criteria_is_skipped(self):
        """paramiko would apply the section to every host"""
        self.configure('Match localnetwork 192.0.2.0/24\n  HostName wrong.lan\nHost nas\n  HostName nas.lan\n')
        self.assertEqual(self.resolve('me'), ('nas.lan', 'me', 22, []))

    def test_match_with_equals_sign(self):
        self.configure('Match=localnetwork 192.0.2.0/24\n  HostName wrong.lan\nMatch = originalhost nas\n  HostName nas.lan\n')
        self.assertEqual(self.resolve('me')[0], 'nas.lan')

    def test_filled_in_username_applies_to_the_configuration(self):
        """Like the one given to ssh with -l"""
        self.configure('Match user me\n  HostName nas.lan\nHost nas\n  User other\n  IdentityFile ~/.ssh/key-%r\n')
        with mock.patch.object(sshconfig, '_isUsableKey', return_value=True):
            self.assertEqual(self.resolve('me'), ('nas.lan', 'me', 22, [os.path.join(SSH, 'key-me')]))
            self.assertEqual(self.resolve(), ('nas', 'other', 22, [os.path.join(SSH, 'key-other')]))

    def test_unsupported_options_are_logged(self):
        self.configure('Host nas\n  HostName nas.lan\n  ProxyJump gateway\n')
        self.assertEqual(self.resolve('me'), ('nas.lan', 'me', 22, []))
        self.assertTrue(any('ProxyJump' in message for _severity, message in self.messages))

    def test_disabled_proxies_are_not_logged(self):
        self.configure('Host nas\n  ProxyJump none\n  ProxyCommand none\n')
        self.resolve('me')
        self.assertFalse(any('Proxy' in message for _severity, message in self.messages))

    def test_configured_username(self):
        self.configure('Host nas\n  User me\n')
        self.assertEqual(sshconfig.configuredUsername('nas'), 'me')
        self.assertEqual(sshconfig.configuredUsername('other'), '')


class BackupOptionsTests(SSHConfigTestCase):
    """The backup operations with an empty port and user name in the set"""

    def operation(self, port):
        self.configure('Host nas\n  Port 2222\n  User me\n')
        path = os.path.join(constants.SETLOC, 'remote.conf')
        config.BackupSetConf(path, True)
        operation = backup.SetBackupOperation(path)
        options = operation.config.getOptions()
        options.update(DestinationType='remote (ssh)', RemoteHost='nas', RemotePort=port)
        with mock.patch.object(operation.config, 'getOptions', return_value=options):
            operation.options = operation.getOptions(operation.config)
        return operation

    def test_empty_port(self):
        operation = self.operation('')
        self.assertEqual(operation.options['RemotePort'], '')
        self.assertEqual(operation.tokens_replace('[remote_username]@[remote_host]:[remote_port]', 'today'), 'me@nas:2222')

    def test_port_of_an_older_set(self):
        operation = self.operation('22')
        self.assertEqual(operation.options['RemotePort'], 22)
        self.assertEqual(operation.tokens_replace('[remote_port]', 'today'), '22')


class FakeSpin(mock.MagicMock):
    """The parts of Gtk.SpinButton that PortSpin uses, which needs a display"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.text, self.value, self.output = '', 0, None

    def _get_child_mock(self, **kwargs):
        return mock.MagicMock(**kwargs)

    def connect(self, signal, handler):
        self.output = handler

    def get_text(self):
        return self.text

    def set_text(self, text):
        self.text = text

    def get_value_as_int(self):
        return self.value

    def set_value(self, value):
        if value != self.value:
            self.value = value
            self.show()

    def show(self):
        if not self.output(self):
            self.text = str(self.value)

    def update(self):
        self.value = int(self.text or 0)
        self.show()

    def step(self, change):
        """The + and - buttons, the arrow keys and the scroll wheel"""
        self.update()
        self.set_value(max(self.value + change, 0))


class PortSpinTests(unittest.TestCase):
    """The port field of the windows, with a stand-in for the GTK widget"""

    def setUp(self):
        self.spin = FakeSpin()
        self.port = widgets.PortSpin(self.spin)

    def test_port_of_an_older_set(self):
        self.port.set('22')
        self.assertEqual((self.port.get(), self.spin.text), (22, '22'))

    def test_no_port(self):
        self.port.set('2222')
        self.port.set('')
        self.assertEqual((self.port.get(), self.spin.text), ('', ''))

    def test_step_up_from_empty_starts_at_22(self):
        self.spin.step(1)
        self.assertEqual((self.port.get(), self.spin.text), (22, '22'))
        self.spin.step(1)
        self.assertEqual((self.port.get(), self.spin.text), (23, '23'))

    def test_low_ports_can_be_typed_and_loaded(self):
        self.spin.set_text('1')
        self.assertEqual((self.port.get(), self.spin.text), (1, '1'))
        self.port.set('')
        self.port.set('1')
        self.assertEqual((self.port.get(), self.spin.text), (1, '1'))
