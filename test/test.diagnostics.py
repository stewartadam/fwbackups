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
Tests for the diagnostics that fwbackups writes to its log.

Run with: python test/test.diagnostics.py
Needs no network and no SSH server. Everything is written to a temporary
folder, including the fwbackups configuration and log.
"""
import os
import shutil
import sys
import tempfile
import unittest

# Use a throwaway home so the real configuration and log are left alone. This
# must happen before fwbackups is imported: it reads the home folder on import.
SCRATCH = tempfile.mkdtemp(prefix='fwbackups-test-')
os.environ['HOME'] = SCRATCH
os.environ['USERPROFILE'] = SCRATCH
os.mkdir(os.path.join(SCRATCH, '.fwbackups'))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir))

from fwbackups import config  # noqa: E402
from fwbackups import const as constants  # noqa: E402
from fwbackups import diagnostics  # noqa: E402
from fwbackups import fwlogger  # noqa: E402
from fwbackups.operations import backup  # noqa: E402

FEDORA_OS_RELEASE = '''NAME="Fedora Linux"
VERSION="43 (Workstation Edition)"
ID=fedora
# a comment
PRETTY_NAME="Fedora Linux 43 (Workstation Edition)"
'''

FLATPAK_INFO = '''[Application]
name=com.diffingo.fwbackups
runtime=runtime/org.gnome.Platform/x86_64/49

[Instance]
instance-id=1234
'''

MOUNTINFO = '''22 1 8:2 / / rw,relatime shared:1 - ext4 /dev/sda2 rw
30 22 0:26 / /tmp rw,nosuid shared:5 - tmpfs tmpfs rw
41 22 8:17 / /run/media/user/My\\040Disk rw shared:9 - fuseblk /dev/sdb1 rw
45 22 0:40 / /home/user/remote rw - fuse.sshfs user@host:/srv rw
46 22 0:41 / /home/user/remote-old rw - nfs4 server:/export rw
'''

DF_OUTPUT = '''Filesystem     Type 1024-blocks    Used Available Capacity Mounted on
/dev/sda2      ext4   102400000 2400000 100000000       3% /
'''

DF_OUTPUT_SPACES = '''Filesystem     Type 1024-blocks    Used Available Capacity Mounted on
//nas/my share cifs        2048    1024      1024      50% /mnt/my share
'''


class ParserTests(unittest.TestCase):
    def test_os_release(self):
        self.assertEqual(diagnostics.parse_os_release(FEDORA_OS_RELEASE), 'Fedora Linux 43 (Workstation Edition)')
        self.assertEqual(diagnostics.parse_os_release('NAME=Arch\nVERSION="rolling"\n'), 'Arch rolling')
        self.assertEqual(diagnostics.parse_os_release('NAME="unterminated\n'), '"unterminated')
        self.assertIsNone(diagnostics.parse_os_release('garbage\n'))

    def test_flatpak_info(self):
        self.assertEqual(diagnostics.parse_flatpak_info(FLATPAK_INFO), 'org.gnome.Platform 49')
        self.assertIsNone(diagnostics.parse_flatpak_info('[Application]\nname=x\n'))
        self.assertIsNone(diagnostics.parse_flatpak_info('not an ini file'))

    def test_mountinfo(self):
        self.assertEqual(diagnostics.parse_mountinfo(MOUNTINFO, '/'), 'ext4')
        self.assertEqual(diagnostics.parse_mountinfo(MOUNTINFO, '/home/user/backups'), 'ext4')
        self.assertEqual(diagnostics.parse_mountinfo(MOUNTINFO, '/tmp/x'), 'tmpfs')
        # must not be mistaken for a path below /tmp
        self.assertEqual(diagnostics.parse_mountinfo(MOUNTINFO, '/tmpfiles'), 'ext4')
        self.assertEqual(diagnostics.parse_mountinfo(MOUNTINFO, '/run/media/user/My Disk/Backups'), 'fuseblk')
        self.assertEqual(diagnostics.parse_mountinfo(MOUNTINFO, '/home/user/remote/a'), 'fuse.sshfs')
        self.assertEqual(diagnostics.parse_mountinfo(MOUNTINFO, '/home/user/remote-old'), 'nfs4')
        self.assertIsNone(diagnostics.parse_mountinfo('', '/'))

    def test_df(self):
        self.assertEqual(diagnostics.parse_df(DF_OUTPUT), ('ext4', 100000000 * 1024, 102400000 * 1024))
        self.assertEqual(diagnostics.parse_df(DF_OUTPUT_SPACES), ('cifs', 1024 * 1024, 2048 * 1024))
        self.assertIsNone(diagnostics.parse_df('df: /nope: No such file or directory\n'))
        self.assertIsNone(diagnostics.parse_df(''))

    def test_version_output(self):
        self.assertEqual(diagnostics.parse_version_output('tar (GNU tar) 1.35\nCopyright\n'), 'tar (GNU tar) 1.35')
        self.assertEqual(diagnostics.parse_version_output('rsync  version 3.2.7  protocol version 31\n'), 'rsync version 3.2.7 protocol version 31')
        self.assertEqual(diagnostics.parse_version_output('', 'bzip2, a block-sorting file compressor.  Version 1.0.8, 13-Jul-2019.\n'),
                         'bzip2, a block-sorting file compressor. Version 1.0.8, 13-Jul-2019.')
        self.assertEqual(diagnostics.parse_version_output('bsdtar 3.5.3 - libarchive 3.5.3 zlib/1.2.11\n'), 'bsdtar 3.5.3 - libarchive 3.5.3 zlib/1.2.11')
        self.assertIsNone(diagnostics.parse_version_output('', ''))

    def test_formatting(self):
        self.assertEqual(diagnostics.format_size(0), '0 bytes')
        self.assertEqual(diagnostics.format_size(1023), '1023 bytes')
        self.assertEqual(diagnostics.format_size(1536), '1.5 KB')
        self.assertEqual(diagnostics.format_size(1717986918), '1.6 GB')
        self.assertEqual(diagnostics.format_duration(4.4), '4s')
        self.assertEqual(diagnostics.format_duration(221), '3m 41s')
        self.assertEqual(diagnostics.format_duration(3725), '1h 2m 5s')


class ProbeTests(unittest.TestCase):
    """The probes against the machine the tests run on"""

    def test_runtime_summary(self):
        import fwbackups
        summary = diagnostics.runtime_summary()
        self.assertIn(fwbackups.__version__, summary)
        self.assertNotIn(SCRATCH, summary)

    def test_run_context(self):
        for trigger in ['scheduled', 'command-line', 'manual', 'one-time', 'something else']:
            self.assertTrue(diagnostics.run_context(trigger))

    def test_filesystem_info(self):
        fstype, free, total = diagnostics.filesystem_info(SCRATCH)
        self.assertTrue(fstype)
        self.assertGreater(total, 0)
        self.assertLessEqual(free, total)
        # a folder that does not exist yet reports on its closest parent
        self.assertEqual(diagnostics.filesystem_info(os.path.join(SCRATCH, 'not', 'yet', 'there'))[0], fstype)
        self.assertNotIn(SCRATCH, diagnostics.describe_filesystem(SCRATCH))

    def test_missing_files_do_not_raise(self):
        # e.g. /run/host/os-release on a Flatpak too old to provide it
        from unittest import mock
        missing = os.path.join(SCRATCH, 'does-not-exist')
        with mock.patch.object(diagnostics, 'OS_RELEASE_FILES', [missing]), \
                mock.patch.object(diagnostics, 'FLATPAK_HOST_OS_RELEASE_FILES', [missing]), \
                mock.patch.object(diagnostics, 'FLATPAK_INFO', missing), \
                mock.patch.object(diagnostics, 'MOUNTINFO', missing), \
                mock.patch.object(constants, 'IS_FLATPAK', True), \
                mock.patch.object(diagnostics, '_run', return_value=None):
            self.assertTrue(diagnostics.os_description())
            self.assertIn('Flatpak', diagnostics.packaging_description())
            self.assertIn('fwbackups', diagnostics.runtime_summary())
            self.assertGreater(diagnostics.filesystem_info(SCRATCH)[2], 0)

    def test_missing_tool(self):
        # must not raise, whatever the tool
        self.assertIn('fwbackups-no-such-tool', diagnostics.tool_version('fwbackups-no-such-tool'))

    @unittest.skipIf(constants.MSWINDOWS, 'the engines use no external tools on Windows')
    def test_tool_versions(self):
        self.assertIsNone(diagnostics.tool_versions('no such engine'))
        for engine, tools in diagnostics.ENGINE_TOOLS.items():
            if not all(shutil.which(tool) for tool in tools):
                continue
            line = diagnostics.tool_versions(engine)
            for tool in tools:
                self.assertIn(tool, line)
        self.assertIn('paramiko', diagnostics.tool_versions('no such engine', remote=True))


@unittest.skipIf(constants.MSWINDOWS or not shutil.which('tar'), 'needs tar')
class BackupLogTests(unittest.TestCase):
    """Runs real local backups and checks what reaches the log"""

    def setUp(self):
        self.work = tempfile.mkdtemp(dir=SCRATCH)
        self.source = os.path.join(self.work, 'source')
        self.destination = os.path.join(self.work, 'destination')
        os.mkdir(self.source)
        os.mkdir(self.destination)
        with open(os.path.join(self.source, 'file'), 'w') as fh:
            fh.write('x' * 4096)
        self.messages = []
        self.logger = fwlogger.getLogger()
        self.logger.setLevel(fwlogger.L_DEBUG)
        self.logger.connect(self.record)

    def tearDown(self):
        self.logger.unconnect(self.record)

    def record(self, severity, message):
        self.messages.append((severity, message))

    def run_backup(self, paths, engine='tar.gz', keep=99, name='diagnostics'):
        options = {
            'BackupHidden': 1, 'CommandAfter': '', 'CommandBefore': '',
            'Destination': self.destination, 'DestinationType': 'local',
            'DiskInfoToFile': 0, 'Enabled': 1, 'Engine': engine, 'Excludes': 'one\ntwo',
            'FollowLinks': 0, 'Incremental': 0, 'Nice': 0, 'OldToKeep': keep,
            'PkgListsToFile': 0, 'Recursive': 1, 'RemoteFolder': '', 'RemoteHost': '',
            'RemotePassword': '', 'RemotePort': 22, 'RemoteUsername': '',
            'Sparse': 0, 'SingleFilesystem': 0,
        }
        set_path = os.path.join(self.work, '%s.conf' % name)
        if os.path.exists(set_path):
            os.remove(set_path)
        config.BackupSetConf(set_path, create=True).save(paths, options, {'Custom': 'False', 'Entry': '0 0 * 1 0'})
        del self.messages[:]
        return backup.SetBackupOperation(set_path, logger=self.logger, trigger='manual').start()

    def lines(self, severity):
        return [message for (level, message) in self.messages if level == severity]

    def test_successful_backup(self):
        self.assertTrue(self.run_backup([self.source]))
        info = '\n'.join(self.lines('INFO'))
        debug = '\n'.join(self.lines('DEBUG'))
        expected_type = diagnostics.filesystem_info(self.destination)[0]
        self.assertIn('Environment: fwbackups', info)
        self.assertIn('Run type:', info)
        self.assertIn('Tools: tar', info)
        self.assertIn('Destination: local folder on %s filesystem' % expected_type, info)
        self.assertIn('Old backups: 0 removed, 0 kept', info)
        self.assertIn('Backup took', info)
        self.assertIn('archive size', info)
        self.assertIn('Set options: Engine=tar.gz, DestinationType=local', debug)
        self.assertIn('Paths=1, Excludes=2', debug)
        self.assertEqual(self.lines('ERROR'), [])
        # Privacy: none of the new lines may carry a path
        for line in self.lines('INFO') + [i for i in self.lines('DEBUG') if 'Set options' in i]:
            self.assertNotIn(self.work, line)

    def test_failing_diagnostics_do_not_fail_the_backup(self):
        from unittest import mock

        def broken(*args, **kwargs):
            raise RuntimeError('diagnostics are broken')
        probes = ['runtime_summary', 'run_context', 'tool_versions', 'describe_filesystem',
                  'free_space', 'format_duration', 'format_size']
        with mock.patch.multiple(diagnostics, **{probe: broken for probe in probes}):
            self.assertTrue(self.run_backup([self.source]))
        info = '\n'.join(self.lines('INFO'))
        self.assertNotIn('Environment:', info)
        self.assertIn('Finished automatic backup operation', info)
        self.assertEqual(self.lines('ERROR'), [])
        self.assertEqual(self.lines('WARNING'), [])
        self.assertIn('diagnostics are broken', '\n'.join(self.lines('DEBUG')))

    def test_command_status(self):
        self.assertTrue(self.run_backup([self.source]))
        info = '\n'.join(self.lines('INFO'))
        self.assertIn('Exit status of tar: 0', info)
        # tar's note about absolute paths is on every backup and is left out
        self.assertNotIn('Removing leading', info)
        self.assertNotIn('printed these messages', info)

    def test_command_warnings(self):
        import socket
        import subprocess
        if 'GNU tar' not in subprocess.run(['tar', '--version'], capture_output=True, text=True).stdout:
            self.skipTest('relies on a warning that GNU tar prints')
        # GNU tar skips sockets with a warning, and still succeeds
        listener = socket.socket(socket.AF_UNIX)
        listener.bind(os.path.join(self.source, 'socket'))
        try:
            self.assertTrue(self.run_backup([self.source]))
        finally:
            listener.close()
        info = '\n'.join(self.lines('INFO'))
        self.assertIn('The backup command succeeded, but printed these messages:', info)
        self.assertIn('socket ignored', info)
        self.assertNotIn('Removing leading', info)

    def test_command_status_per_path(self):
        other = os.path.join(self.work, 'other')
        os.mkdir(other)
        self.assertTrue(self.run_backup([self.source, other], engine='tar'))
        self.assertIn('Exit status of tar: 0 (2 times)', '\n'.join(self.lines('INFO')))

    def test_command_status_on_failure(self):
        self.assertFalse(self.run_backup([self.source, os.path.join(self.work, 'missing')]))
        statuses = [line for line in self.lines('INFO') if 'Exit status of tar: ' in line]
        self.assertEqual(len(statuses), 1)
        self.assertFalse(statuses[0].endswith(': 0'))
        self.assertIn('Process exited with status', '\n'.join(self.lines('ERROR')))

    def test_cleanup_count(self):
        for name in ['Backup-diagnostics-2001-01-01_00-00.tar.gz', 'Backup-diagnostics-2002-01-01_00-00.tar.gz',
                     'Backup-diagnostics-2003-01-01_00-00.tar.gz']:
            open(os.path.join(self.destination, name), 'w').close()
        self.assertTrue(self.run_backup([self.source], keep=1))
        self.assertIn('Old backups: 2 removed, 1 kept', '\n'.join(self.lines('INFO')))

    @unittest.skipUnless(constants.LINUX and os.geteuid() == 0 and shutil.which('mount'), 'needs root on Linux to mount a tmpfs')
    def test_destination_on_tmpfs(self):
        import subprocess
        if subprocess.call(['mount', '-t', 'tmpfs', '-o', 'size=8m', 'tmpfs', self.destination]) != 0:
            self.skipTest('could not mount a tmpfs')
        try:
            self.assertTrue(self.run_backup([self.source]))
            info = '\n'.join(self.lines('INFO'))
            self.assertIn('Destination: local folder on tmpfs filesystem', info)
            self.assertIn('of 8.0 MB', info)
        finally:
            subprocess.call(['umount', self.destination])


if __name__ == '__main__':
    try:
        unittest.main(warnings='ignore')
    finally:
        fwlogger.shutdown()
        shutil.rmtree(SCRATCH, ignore_errors=True)
