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
Tests what only a real Flatpak does: tar and rsync run on the host there, outside
of the sandbox. Skipped everywhere else.

Needs pgrep on the host.
"""
import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from unittest import mock

import fwbackups
from fwbackups import config, hostfiles
from fwbackups import const as constants
from fwbackups.operations import Result, backup, restore


def setUpModule():
    if not constants.IS_FLATPAK:
        raise unittest.SkipTest('only runs inside the Flatpak')


class ShellTests(unittest.TestCase):
    def run_(self, command):
        sub = fwbackups.executeSub(command, shell=True, stdoutfd=subprocess.PIPE)
        output = sub.communicate()[0]
        return sub.returncode, output

    def test_whole_command_runs_on_the_host(self):
        # This file only exists in the sandbox
        check = 'test -e /.flatpak-info && echo sandbox || echo host'
        for command, lines in [
                ('%s; %s' % (check, check), 2), ('true && (%s)' % check, 1), ('echo x | (%s)' % check, 1),
                ('echo $(%s)' % check, 1), ('x=1\n%s' % check, 1)]:
            with self.subTest(command=command):
                self.assertEqual(self.run_(command), (0, 'host\n' * lines))

    def test_text_and_status_are_kept(self):
        self.assertEqual(self.run_('printf "%s|" "two  words" \'$HOME\' "it\'s" \\*; exit 3'), (3, "two  words|$HOME|it's|*|"))


class PackageListTests(unittest.TestCase):
    def test_packages_of_the_host(self):
        tools = [tool for tool in ['rpm', 'pacman', 'dpkg'] if fwbackups.execute('command -v ' + tool, shell=True, stdoutfd=subprocess.DEVNULL)[0] == 0]
        self.assertTrue(tools, 'The host has no package manager that fwbackups knows')
        operation = backup.BackupOperation()
        self.addCleanup(operation.deleteListFiles, [])
        paths = operation.createPkgLists()
        self.assertEqual([os.path.basename(path).split(' - ')[0].lower() for path in paths], tools)
        if 'dpkg' in tools:
            with open(paths[tools.index('dpkg')]) as fh:
                self.assertRegex(fh.read(), r'(?m)^ii +dpkg ')


class CancelTests(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.work)
        self.source = os.path.join(self.work, 'source')
        self.destination = os.path.join(self.work, 'backups')
        os.mkdir(self.source)
        os.mkdir(self.destination)
        with open(os.path.join(self.source, 'big'), 'wb') as fh:
            fh.truncate(2 ** 40)  # takes no space, but a long time to back up

    def runningOnHost(self, tool):
        """Returns whether the tool is still working on this backup"""
        # The brackets keep the pattern from matching the command that has it
        pattern = '[%s]%s .*%s' % (tool[0], tool[1:], self.work)
        return fwbackups.execute(['pgrep', '-f', pattern], stdoutfd=subprocess.DEVNULL)[0] == 0

    def waitFor(self, tool, running, message):
        """Waits until the tool is running on the host, or no longer is"""
        deadline = time.monotonic() + 20
        while self.runningOnHost(tool) != running:
            self.assertLess(time.monotonic(), deadline, message)
            time.sleep(0.1)

    def test_cancel_stops_the_tool_on_the_host(self):
        for engine, tool in [('tar.gz', 'tar'), ('rsync', 'rsync')]:
            with self.subTest(engine=engine):
                path = os.path.join(constants.SETLOC, engine + '.conf')
                conf = config.BackupSetConf(path, create=True)
                conf.save([self.source], {**conf.getOptions(), 'Destination': self.destination, 'Engine': engine, 'PkgListsToFile': 0},
                          {'Custom': False, 'Entry': '0 0 * * *'})
                operation = backup.SetBackupOperation(path)
                thread = threading.Thread(target=operation.start)
                thread.start()
                try:
                    self.waitFor(tool, True, 'The backup did not start')
                finally:
                    operation.cancelOperation()
                    thread.join()
                self.waitFor(tool, False, '%s is still running' % tool)
                self.assertEqual(os.listdir(self.destination), [])

    def test_cancel_stops_every_part_of_a_user_command(self):
        operation = backup.BackupOperation()
        sub = fwbackups.executeSub('true; tail -f /dev/null "%s/source/big"; echo end > "%s/end"' % (self.work, self.work), shell=True)
        operation.pids.append(sub.pid)
        self.waitFor('tail', True, 'The command did not start')
        operation.cancelOperation()
        sub.wait()
        self.waitFor('tail', False, 'tail is still running')
        self.assertFalse(os.path.exists(os.path.join(self.work, 'end')))


class PrivateFolderTests(unittest.TestCase):
    def test_backup_fails_if_the_host_does_not_have_the_folder(self):
        # /tmp in the sandbox is not the one of the host
        folder = tempfile.mkdtemp(dir='/tmp')
        self.addCleanup(shutil.rmtree, folder)
        source = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, source)
        for engine in ['tar', 'tar.gz', 'rsync']:
            with self.subTest(engine=engine):
                path = os.path.join(constants.SETLOC, 'private.conf')
                if os.path.exists(path):
                    os.remove(path)
                conf = config.BackupSetConf(path, create=True)
                conf.save([source], {**conf.getOptions(), 'Destination': folder, 'Engine': engine, 'PkgListsToFile': 0},
                          {'Custom': False, 'Entry': '0 0 * * *'})
                self.assertIs(backup.SetBackupOperation(path).start(), Result.FAILED)
                self.assertEqual(os.listdir(folder), [])


class HostFilesTests(unittest.TestCase):
    def test_etc_and_usr_are_read_from_the_host(self):
        files = hostfiles.HostFiles()
        self.assertEqual(files.find('/etc/passwd'), '/run/host/etc/passwd')
        self.assertEqual(files.find('/usr/bin'), '/run/host/usr/bin')
        self.assertIsNone(files.find('/does/not/exist'))
        self.assertIsNone(files.find('/'))
        self.assertTrue(files.hasSharedFolders('/'))

    def test_data_of_other_apps_is_shared(self):
        apps = os.path.join(os.environ['XDG_CACHE_HOME'], '..', '..')  # ~/.var/app
        self.assertTrue(hostfiles.HostFiles().state(apps))

    def test_installed_apps_are_hidden(self):
        # Not in $HOME, which is a temporary folder here
        home = os.path.realpath(os.path.join(os.environ['XDG_CACHE_HOME'], *[os.pardir] * 4))
        apps = os.path.join(home, '.local', 'share', 'flatpak')
        with mock.patch.dict(os.environ, HOME=home):
            files = hostfiles.HostFiles()
            if files.state(apps) is None:
                self.skipTest('The user has no Flatpak apps')
            self.assertTrue(files.isInstalledApps(apps))
            self.assertFalse(files.isInstalledApps(os.path.dirname(apps)))

    def test_home_folder_is_shared(self):
        files = hostfiles.HostFiles()
        home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, home)
        self.assertEqual(files.find(home), home)
        files.checkWrite(os.path.join(home, 'new'))

    def test_restore_to_a_folder_of_the_sandbox_fails(self):
        source = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, source)
        path = os.path.join(constants.LOC, 'restore.conf')
        for destination in ['/etc/restored', '/usr/restored', '/app/restored']:
            with self.subTest(destination=destination):
                conf = config.RestoreConf(path, True)
                conf.save({**conf.getOptions(), 'Source': source, 'Destination': destination, 'SourceType': 'local folder'})
                self.assertIs(restore.RestoreOperation(path).start(), Result.FAILED)
                self.assertFalse(os.path.exists(destination))

    def test_backup_of_etc_is_not_partial(self):
        destination = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, destination)
        path = os.path.join(constants.SETLOC, 'etc.conf')
        conf = config.BackupSetConf(path, create=True)
        conf.save(['/etc/passwd', '/usr/bin/env'], {**conf.getOptions(), 'Destination': destination, 'Engine': 'tar', 'PkgListsToFile': 0},
                  {'Custom': False, 'Entry': '0 0 * * *'})
        self.assertIs(backup.SetBackupOperation(path).start(), Result.SUCCESS)
