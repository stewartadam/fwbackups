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
Reads the user's OpenSSH client configuration, ~/.ssh/config

Nothing in it may stop a connection that works without it, so whatever can't be
read or used is logged and ignored.
"""
import os
import re
import shlex

import paramiko

from fwbackups import fwlogger
from fwbackups.i18n import _

DEFAULT_PORT = 22
# Options that change which server is reached, but that we can't follow
UNSUPPORTED = ('Include', 'ProxyCommand', 'ProxyJump')


def _isSupportedMatch(criteria):
    """Returns True if paramiko knows all criteria of a Match line"""
    words = shlex.split(criteria)
    while words:
        criterion = words.pop(0).removeprefix('!')
        if criterion in ('all', 'canonical', 'final'):
            continue
        if criterion not in ('exec', 'host', 'originalhost', 'user', 'localuser'):
            return False
        words = words[1:]  # its value
    return True


def _lookup(host, username=''):
    """Returns a dictionary with the options for host, with lowercase names.
    It is empty if there is no usable configuration. username is the one that
    was filled in, if any: other options can depend on it."""
    path = os.path.expanduser('~/.ssh/config')
    try:
        with open(path, encoding='utf-8') as fh:
            lines = fh.readlines()
        for number, line in enumerate(lines):
            setting = paramiko.SSHConfig.SETTINGS_REGEX.match(line.strip())
            if setting and setting.group(1).lower() == 'match' and not _isSupportedMatch(setting.group(2)):
                # paramiko takes criteria it doesn't know as fulfilled. Replace
                # the line with one that no host matches, to skip the section.
                lines[number] = 'Host !*\n'
        if username:  # the first value of an option is the one that counts
            lines.insert(0, 'User %s\n' % username)
        options = paramiko.SSHConfig.from_text(''.join(lines)).lookup(host)
    except FileNotFoundError:
        return {}
    except Exception as error:  # paramiko raises many kinds for a malformed file
        fwlogger.getLogger().logmsg('WARNING', _('Ignoring the SSH configuration %(a)s, it could not be read: %(b)s') % {'a': path, 'b': error})
        return {}
    # OpenSSH allows a comment after a value, paramiko makes it part of the value
    return {name: re.sub(r'\s+#.*', '', value) if isinstance(value, str) else value
            for name, value in options.items()}


def _isUsableKey(path, password):
    """Returns True if path is a private key that we can load. For a file that
    isn't, paramiko can fail instead of trying the next way to log in."""
    for keyType in (paramiko.RSAKey, paramiko.ECDSAKey, paramiko.Ed25519Key):
        try:
            keyType.from_private_key_file(path, password)
            return True
        except Exception:  # missing, encrypted, another type, not a key...
            continue
    return False


def configuredUsername(host):
    """Returns the user name configured for host, or an empty string"""
    return _lookup(host).get('user', '')


def _port(host, options):
    """Returns the port that the options from _lookup() have for host, or 22"""
    port = options.get('port', DEFAULT_PORT)
    try:
        if 0 < int(port) < 65536:
            return int(port)
    except ValueError:
        pass
    fwlogger.getLogger().logmsg('WARNING', _('Ignoring the invalid port `%(a)s\' for %(b)s in the SSH configuration') % {'a': port, 'b': host})
    return DEFAULT_PORT


def configuredPort(host, username=''):
    """Returns the port that is used for host if none is filled in: the
    configured one, or 22"""
    return _port(host, _lookup(host, username))


def resolve(host, username, password, port):
    """Completes the settings for a connection with the user's configuration.
    Returns the host name, user name, port and list of private key files to use.

    host can be an alias. A user name or port that was filled in is kept, the
    configuration is only used for one that is empty."""
    options = _lookup(host, username)
    port = int(port or _port(host, options))
    if not options:
        return host, username, port, []
    logger = fwlogger.getLogger()
    unsupported = [name for name in UNSUPPORTED if (options.get(name.lower()) or 'none').lower() != 'none']
    if unsupported:
        logger.logmsg('INFO', _('fwbackups does not support these options in the SSH configuration for %(a)s and connects without them: %(b)s') % {'a': host, 'b': ', '.join(unsupported)})
    # paramiko tries the default keys anyway. Offering them twice could reach the
    # number of attempts that the server allows, before the password is tried.
    defaults = [os.path.expanduser('~/.ssh/id_' + name) for name in ('rsa', 'ecdsa', 'ed25519')]
    keys = [path for path in options.get('identityfile', []) if path not in defaults and _isUsableKey(path, password)]
    username = username or options.get('user', '')
    logger.logmsg('DEBUG', _('SSH configuration applied for %(a)s: connecting to %(b)s, port %(c)s') % {'a': host, 'b': options['hostname'], 'c': port})
    return options['hostname'], username, port, keys
