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
import unittest
from unittest import mock

import asyncssh
import ssh_server

from fwbackups import config, fwlogger, sftp, sshconfig, widgets
from fwbackups import const as constants
from fwbackups.operations import backup

SSH = os.path.join(constants.USERHOME, '.ssh')
CONFIG = os.path.join(SSH, 'config')
KNOWN_HOSTS = os.path.join(SSH, 'known_hosts')
KEY = asyncssh.generate_private_key('ssh-ed25519')


def setUpModule():
    global environment, server
    environment = dict(os.environ)
    os.environ.pop('SSH_AUTH_SOCK', None)  # no keys from the user's agent
    os.mkdir(SSH)
    server = ssh_server.Server('me', 'secret', KEY)


def tearDownModule():
    server.close()
    os.environ.update(environment)


class SSHConfigTestCase(unittest.TestCase):
    def setUp(self):
        self.messages = []
        logger = fwlogger.getLogger()
        logger.setLevel(logging.DEBUG)
        handler = fwlogger.CallbackHandler(lambda record: self.messages.append((record.levelname, record.getMessage())))
        logger.addHandler(handler)
        self.addCleanup(logger.removeHandler, handler)
        self.addCleanup(lambda: os.path.lexists(CONFIG) and os.remove(CONFIG))

    def configure(self, text, path=CONFIG):
        with open(path, 'w') as fh:
            fh.write(text)
        self.addCleanup(lambda: os.path.lexists(path) and os.remove(path))

    def severities(self):
        return [severity for severity, _message in self.messages]


class ConnectionTests(SSHConfigTestCase):
    """Real connections, with the arguments that the backup operations use"""

    def writeKey(self, name, passphrase=None, key=KEY):
        path = os.path.join(SSH, name)
        key.write_private_key(path, passphrase=passphrase, rounds=50)
        self.addCleanup(os.remove, path)

    def test_alias_with_port_user_and_key(self):
        self.writeKey('backup')
        self.configure('Host nas\n  HostName 127.0.0.1\n  Port %s\n  User me\n  IdentityFile ~/.ssh/backup\n' % server.port)
        self.assertTrue(sftp.testConnection('nas', '', '', '', '/'))

    def test_default_key(self):
        self.writeKey('id_ed25519')
        self.assertTrue(sftp.testConnection('127.0.0.1', 'me', '', server.port, '/'))

    def test_password_with_unusable_keys(self):
        """These make asyncssh raise an error instead of trying the password"""
        with open(os.path.join(SSH, 'binary'), 'wb') as fh:
            fh.write(b'\x30\x82\xff\xfe')
        self.configure('Host *\n  IdentityFile ~/.ssh/missing\n  IdentityFile ~/.ssh\n  IdentityFile ~/.ssh/binary\n')
        self.assertTrue(sftp.testConnection('127.0.0.1', 'me', 'secret', server.port, '/'))

    def test_usable_key_after_unusable_ones(self):
        self.writeKey('encrypted', 'another')
        self.writeKey('backup')
        self.configure('Host *\n  IdentityFile ~/.ssh/missing\n  IdentityFile ~/.ssh/encrypted\n  IdentityFile ~/.ssh/backup\n')
        for password in ['', 'wrong']:
            with self.subTest(password=password):
                self.assertTrue(sftp.testConnection('127.0.0.1', 'me', password, server.port, '/'))

    def test_password_with_unusable_default_keys(self):
        self.writeKey('id_ed25519', 'another')
        self.assertTrue(sftp.testConnection('127.0.0.1', 'me', 'secret', server.port, '/'))
        with open(os.path.join(SSH, 'id_rsa'), 'w') as fh:
            fh.write('not a key')
        self.addCleanup(os.remove, os.path.join(SSH, 'id_rsa'))
        self.assertTrue(sftp.testConnection('127.0.0.1', 'me', 'secret', server.port, '/'))

    def test_encrypted_key_without_password(self):
        """The key can't be used, but that has to be a failed login"""
        self.writeKey('encrypted', 'passphrase')
        self.configure('Host *\n  IdentityFile ~/.ssh/encrypted\n')
        with self.assertRaises(sftp.AuthenticationError):
            sftp.testConnection('127.0.0.1', 'me', '', server.port, '/')

    def test_encrypted_key_with_password(self):
        self.writeKey('encrypted', 'passphrase')
        self.configure('Host *\n  IdentityFile ~/.ssh/encrypted\n')
        self.assertTrue(sftp.testConnection('127.0.0.1', 'me', 'passphrase', server.port, '/'))

    def test_included_file_and_jump_host(self):
        gateway = ssh_server.Server('guard', None, KEY)
        self.addCleanup(gateway.close)
        self.writeKey('backup')
        self.configure('Include hosts\n')
        self.configure('Host gateway\n  HostName 127.0.0.1\n  Port %i\n  User guard\n  IdentityFile ~/.ssh/backup\n'
                       'Host nas\n  HostName 127.0.0.1\n  Port %i\n  ProxyJump gateway\n' % (gateway.port, server.port),
                       os.path.join(SSH, 'hosts'))
        # Its key has to be known, unlike the one of the server itself
        with self.assertRaisesRegex(sftp.SSHError, 'not trusted'):
            sftp.testConnection('nas', 'me', 'secret', '', '/')
        self.configure(gateway.knownHost() + '\n', KNOWN_HOSTS)
        self.assertTrue(sftp.testConnection('nas', 'me', 'secret', '', '/'))
        self.assertEqual(gateway.jumps, 1)

    def test_key_of_the_server(self):
        self.configure(server.knownHost() + '\n', KNOWN_HOSTS)
        self.assertTrue(sftp.testConnection('127.0.0.1', 'me', 'secret', server.port, '/'))
        for known in [KNOWN_HOSTS, os.path.join(SSH, 'other_known_hosts')]:
            with self.subTest(known=known):
                os.path.exists(KNOWN_HOSTS) and os.remove(KNOWN_HOSTS)
                self.configure('Host *\n  UserKnownHostsFile %s\n' % known)
                self.configure(server.knownHost(KEY) + '\n', known)
                with self.assertRaisesRegex(sftp.SSHError, 'known_hosts') as caught:
                    sftp.testConnection('127.0.0.1', 'me', 'secret', server.port, '/')
                self.assertNotIsInstance(caught.exception, sftp.AuthenticationError)

    def test_missing_known_hosts_files(self):
        # Such as from `UserKnownHostsFile ~/.ssh/known_hosts ~/.ssh/known_hosts2'
        other, missing = os.path.join(SSH, 'other_known_hosts'), os.path.join(SSH, 'missing')
        self.configure(server.knownHost(KEY) + '\n', other)
        # The default file doesn't count then, whatever is in it
        self.configure(server.knownHost(KEY) + '\n', KNOWN_HOSTS)
        self.configure('Host *\n  UserKnownHostsFile %s\n' % missing)
        self.assertTrue(sftp.testConnection('127.0.0.1', 'me', 'secret', server.port, '/'))
        self.configure('Host *\n  UserKnownHostsFile %s %s\n' % (missing, other))
        with self.assertRaisesRegex(sftp.SSHError, 'known_hosts'):
            sftp.testConnection('127.0.0.1', 'me', 'secret', server.port, '/')

    def test_global_known_hosts_file_is_an_addition(self):
        other = os.path.join(SSH, 'other_known_hosts')
        for wrong, right in [(KNOWN_HOSTS, other), (other, KNOWN_HOSTS)]:
            with self.subTest(wrong=wrong):
                self.configure('Host *\n  GlobalKnownHostsFile %s\n' % other)
                self.configure(server.knownHost(KEY) + '\n', wrong)
                self.configure('', right)
                with self.assertRaisesRegex(sftp.SSHError, 'known_hosts'):
                    sftp.testConnection('127.0.0.1', 'me', 'secret', server.port, '/')

    def test_host_key_checking_cannot_be_turned_off_or_made_stricter(self):
        self.configure('Host *\n  StrictHostKeyChecking yes\n')
        self.assertTrue(sftp.testConnection('127.0.0.1', 'me', 'secret', server.port, '/'))
        self.configure('Host *\n  StrictHostKeyChecking no\n')
        self.configure(server.knownHost(KEY) + '\n', KNOWN_HOSTS)
        with self.assertRaisesRegex(sftp.SSHError, 'known_hosts'):
            sftp.testConnection('127.0.0.1', 'me', 'secret', server.port, '/')

    def test_errors(self):
        with socket.create_server(('127.0.0.1', 0)) as closed:
            unused = closed.getsockname()[1]
        for expected, arguments in [
                (sftp.AuthenticationError, ('127.0.0.1', 'me', 'wrong', server.port)),
                (ConnectionRefusedError, ('127.0.0.1', 'me', 'secret', unused)),
                (socket.gaierror, ('host.invalid', 'me', 'secret', '22'))]:
            with self.subTest(expected=expected), self.assertRaises(expected):
                sftp.testConnection(*arguments, '/')

    def test_silent_server(self):
        with socket.create_server(('127.0.0.1', 0)) as silent, self.assertRaises(TimeoutError):
            sftp.connect('127.0.0.1', 'me', 'secret', silent.getsockname()[1], timeout=0.2)

    def test_missing_configuration(self):
        self.assertTrue(sftp.testConnection('127.0.0.1', 'me', 'secret', server.port, '/'))
        self.assertEqual(self.messages, [])

    def test_unreadable_configurations(self):
        for content in [b'Host "nas\n', b'Match host\n', b'Host \xff\xfe\n',
                        b'Host *\n  Compression maybe\n', b'Host *\n  CanonicalizeMaxDots x\n']:
            with self.subTest(content):
                self.messages.clear()
                with open(CONFIG, 'wb') as fh:
                    fh.write(content)
                self.assertTrue(sftp.testConnection('127.0.0.1', 'me', 'secret', server.port, '/'))
                self.assertEqual(self.severities(), ['WARNING'])

    def test_configuration_is_a_folder(self):
        os.mkdir(CONFIG)
        try:
            self.assertTrue(sftp.testConnection('127.0.0.1', 'me', 'secret', server.port, '/'))
        finally:
            os.rmdir(CONFIG)
        self.assertEqual(self.severities(), ['WARNING'])


class ResolveTests(SSHConfigTestCase):
    """What is used if the backup set and the configuration differ"""

    def resolve(self, username='', port=22):
        """Returns the host name, user name, port and private keys to use"""
        options, arguments = sshconfig.resolve('nas', username, '', port)
        return options.host, options.username, options.port, arguments['client_keys']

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

    def test_match_localnetwork(self):
        import ifaddr  # asyncssh[ifaddr], or the whole configuration is ignored
        self.configure('Match localnetwork 203.0.113.0/24\n  HostName wrong.lan\nMatch localnetwork 198.51.100.0/24\n  HostName nas.lan\n')
        # Not the addresses of the computer that runs the tests
        adapter = ifaddr.Adapter('eth0', 'eth0', [ifaddr.IP('198.51.100.7', 24, 'eth0')])
        with mock.patch.object(ifaddr, 'get_adapters', return_value=[adapter]):
            self.assertEqual(self.resolve('me'), ('nas.lan', 'me', 22, []))

    def test_filled_in_username_applies_to_the_configuration(self):
        """Like the one given to ssh with -l"""
        self.configure('Match user me\n  HostName nas.lan\nHost nas\n  User other\n')
        self.assertEqual(self.resolve('me'), ('nas.lan', 'me', 22, []))
        self.assertEqual(self.resolve(), ('nas', 'other', 22, []))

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
