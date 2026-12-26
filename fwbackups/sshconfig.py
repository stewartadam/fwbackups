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

import asyncssh

from fwbackups import fwlogger
from fwbackups.i18n import _

DEFAULT_PORT = 22
DEFAULT_KEYS = ('~/.ssh/id_ed25519', '~/.ssh/id_ecdsa', '~/.ssh/id_rsa')


def _loadKeys(paths, load, *args):
    """Returns the keys that load can read from paths. ssh also leaves out the
    ones it can't use, but asyncssh gives up."""
    keys = []
    for path in paths:
        try:
            keys.append(load(os.path.expanduser(path), *args))
        except (OSError, ValueError):  # missing, encrypted, not a key...
            continue
    return keys


def _load(config, host, username, port):
    """Returns the asyncssh options to connect to host with the configuration
    file config, or without one if it is None. Leaves out the keys."""
    options = asyncssh.SSHClientConnectionOptions(
        host=host, username=username or (), port=int(port or 0) or (), config=config, client_keys=None)
    if not 0 < options.port < 65536:
        raise ValueError(_('Invalid port: %s') % options.port)
    return options


def _loadUsable(host, username='', port=''):
    """Returns the configuration file to use for host, or None, and the asyncssh
    options with it, like _load()"""
    path = os.path.expanduser('~/.ssh/config')
    if os.path.lexists(path):
        try:
            return path, _load(path, host, username, port)
        except (OSError, ValueError, asyncssh.Error) as error:
            fwlogger.getLogger().logmsg('WARNING', _('Ignoring the SSH configuration %(a)s, it could not be read: %(b)s') % {'a': path, 'b': error})
    return None, _load(None, host, username, port)


def _knownHosts(settings):
    """Returns the files with the keys of known servers, for asyncssh. It fails
    if one doesn't exist, which is normal, and leaves out the default file if
    only GlobalKnownHostsFile is configured."""
    paths = settings.get('UserKnownHostsFile', ['~/.ssh/known_hosts']) + settings.get('GlobalKnownHostsFile', [])
    paths = [os.path.expanduser(path) for path in paths]
    # Not an empty list: asyncssh would use the default file or check nothing
    return [path for path in paths if os.path.exists(path) and os.access(path, os.R_OK)] or b'# none'


def configuredUsername(host):
    """Returns the user name configured for host, or an empty string"""
    return _loadUsable(host)[1].config.get('User', '')


def configuredPort(host, username=''):
    """Returns the port that is used for host if none is filled in: the
    configured one, or 22"""
    return _loadUsable(host, username)[1].port


def resolve(host, username, password, port):
    """Completes the settings for a connection with the user's configuration.
    Returns the asyncssh options for it, and the keyword arguments for
    asyncssh.connect() that lead to them.

    host can be an alias. A user name or port that was filled in is kept, the
    configuration is only used for one that is empty."""
    config, options = _loadUsable(host, username, port)
    paths = options.config.get('IdentityFile', DEFAULT_KEYS)
    # The password can also be the one of a private key
    arguments = {'username': username or (), 'port': int(port or 0) or (), 'config': config,
                 'password': password or None, 'agent_identities': None,
                 'client_keys': _loadKeys(paths, asyncssh.read_private_key, password or None)}
    if options.config.get('IdentitiesOnly'):
        # The agent may have these. Their public key can be next to them.
        arguments['agent_identities'] = _loadKeys(
            [name for path in paths for name in (path, path + '.pub')], asyncssh.read_public_key)
    arguments['known_hosts'] = _knownHosts(options.config)
    try:
        options = asyncssh.SSHClientConnectionOptions(host=host, **arguments)
    except (OSError, ValueError):
        # Without a key, asyncssh loads the default ones, and one is damaged
        arguments['client_keys'] = None
        options = asyncssh.SSHClientConnectionOptions(host=host, **arguments)
    if config:
        fwlogger.getLogger().logmsg('DEBUG', _('SSH configuration applied for %(a)s: connecting to %(b)s, port %(c)s') % {'a': host, 'b': options.host, 'c': options.port})
    return options, arguments
