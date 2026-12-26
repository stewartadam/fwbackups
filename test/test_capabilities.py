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
Tests how fwbackups finds out what the computer supports. Needs no network.
"""
import os
import shutil
import tempfile
import unittest
from unittest import mock

from fwbackups import capabilities, cron
from fwbackups import const as constants
from fwbackups.capabilities import Capability

# Runs the command with the host's programs, which the sandbox doesn't have
FLATPAK_SPAWN = """
while [ "${1#--}" != "$1" ]; do shift; done
PATH='%s' exec "$@"
"""


@unittest.skipIf(constants.IS_FLATPAK, 'replaces programs that run on the host')
class DetectTests(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.mkdtemp(prefix='fwbackups-test-')
        self.addCleanup(shutil.rmtree, self.scratch)
        self.host = os.path.join(self.scratch, 'host')
        self.sandbox = os.path.join(self.scratch, 'sandbox')
        os.mkdir(self.host)
        os.mkdir(self.sandbox)

    def fake(self, folder, command, script='exit 1'):
        path = os.path.join(folder, command)
        with open(path, 'w') as fh:
            fh.write('#!/bin/sh\n%s\n' % script)
        os.chmod(path, 0o755)

    def useFlatpak(self):
        for patcher in [mock.patch.object(constants, 'IS_FLATPAK', True), mock.patch.dict(os.environ, PATH=self.sandbox)]:
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_installed(self):
        environment = {'PATH': self.host}
        self.assertEqual(capabilities.detect(environment), set())
        for command in Capability:
            self.fake(self.host, command)
        self.assertEqual(capabilities.detect(environment), set(Capability))
        os.remove(os.path.join(self.host, 'crontab'))
        self.assertEqual(capabilities.detect(environment), set(Capability) - {Capability.CRON})

    def test_flatpak(self):
        """Only what is installed on the host counts"""
        self.fake(self.host, 'dpkg')
        os.symlink('/bin/sh', os.path.join(self.host, 'sh'))
        self.fake(self.sandbox, 'rpm')
        self.fake(self.sandbox, 'flatpak-spawn', FLATPAK_SPAWN % self.host)
        self.useFlatpak()
        self.assertEqual(capabilities.detect(), {Capability.DPKG})
        self.assertFalse(cron.is_available())

    def test_unknown(self):
        """That isn't the same as not installed"""
        self.useFlatpak()
        for script, reason in [('echo "Portal call failed" >&2; exit 1', 'Portal call failed'), ('exit 7', '7'), (None, 'flatpak-spawn')]:
            with self.subTest(script=script):
                if script:
                    self.fake(self.sandbox, 'flatpak-spawn', script)
                else:
                    os.remove(os.path.join(self.sandbox, 'flatpak-spawn'))
                self.assertRaisesRegex(capabilities.DetectionError, reason, capabilities.detect)
                self.assertTrue(cron.is_available())
