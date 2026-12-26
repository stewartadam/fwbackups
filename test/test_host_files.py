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
Tests that backups and restores in the Flatpak notice folders that the Flatpak
doesn't share with the host. A folder stands in for such a mount here;
test_flatpak.py uses the real ones.
"""
import base64
import os
import shutil
import tarfile
import tempfile
import unittest
from unittest import mock

import test_ssh_folder

import fwbackups
from fwbackups import config, fwlogger, hostfiles
from fwbackups import const as constants
from fwbackups.operations import Result, backup, restore

setUpModule = test_ssh_folder.setUpModule
write, tree = test_ssh_folder.write, test_ssh_folder.tree


def tearDownModule():
    test_ssh_folder.server.close()


class HostFilesTests(unittest.TestCase):
    def setUp(self):
        self.work = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.work)
        self.home = os.path.join(self.work, 'home')
        self.hidden = os.path.join(self.home, 'apps')  # like ~/.var/app
        self.shared = os.path.join(self.hidden, 'own')  # mounted inside of it
        self.etc = os.path.join(self.work, 'etc')
        self.runHost = os.path.join(self.work, 'run-host')
        for name in ['docs/a', 'apps/other/settings', 'apps/own/b']:
            write(os.path.join(self.home, name))
        write(os.path.join(self.etc, 'fstab'))
        write(os.path.join(self.runHost + self.etc, 'fstab'))
        write(os.path.join(self.runHost + self.etc, 'sub', 'real'), 0o600)
        self.absent = set()
        self.replaced = {self.hidden}
        mounts = os.path.join(self.work, 'mountinfo')
        with open(mounts, 'w') as fh:
            fh.writelines('36 35 98:0 / %s rw - ext4 /dev/x rw\n' % mount for mount in ['/', self.hidden, self.shared, self.etc, self.runHost + self.etc])
        for patch in [mock.patch.object(constants, 'IS_FLATPAK', True), mock.patch.object(hostfiles, 'MOUNTINFO', mounts),
                      mock.patch.object(hostfiles, 'HOST_FOLDER', self.runHost), mock.patch.object(hostfiles, '_askHost', self.askHost)]:
            patch.start()
            self.addCleanup(patch.stop)
        # There is no flatpak-spawn here, so run the commands directly
        executeSub = fwbackups.executeSub

        def executeHere(*args, **kwargs):
            with mock.patch.object(constants, 'IS_FLATPAK', False):
                return executeSub(*args, **kwargs)
        patch = mock.patch.object(fwbackups, 'executeSub', executeHere)
        patch.start()
        self.addCleanup(patch.stop)

    def askHost(self, script, paths):
        """Stands in for the host, which has other folders at hidden and etc"""
        if 'stat' not in script:
            return ['yes' if os.path.lexists(path) else 'no' for path in paths]
        path, = paths
        if path in self.absent:
            return ['']
        if path in self.replaced:
            return ['1 1']
        info = os.lstat(self.runHost + self.etc if path == self.etc else path)
        return ['%i %i' % (info.st_dev, info.st_ino)]

    def backUp(self, *paths, **changes):
        """Backs up to the server. Returns the result, the errors and the folder
        there that stands for / of this computer"""
        remote = tempfile.mkdtemp(dir=self.work)
        path = os.path.join(constants.SETLOC, 'host.conf')
        if os.path.exists(path):
            os.remove(path)
        conf = config.BackupSetConf(path, create=True)
        conf.save(list(paths), {**conf.getOptions(), 'Engine': 'rsync', 'PkgListsToFile': 0, 'DiskInfoToFile': 0,
                          'DestinationType': 'remote (ssh)', 'RemoteHost': '127.0.0.1', 'RemoteUsername': 'user',
                          'RemotePort': test_ssh_folder.server.port,
                          'RemotePassword': base64.b64encode(b'secret').decode('ascii'), 'RemoteFolder': remote, **changes},
                  {'Custom': False, 'Entry': '0 0 * * *'})
        operation = backup.SetBackupOperation(path)
        self.shown = []
        operation.onProgress = lambda progress: self.shown.append(progress.path)
        result, errors = self.run_(operation)
        self.assertIs(result, Result.PARTIAL if errors else Result.SUCCESS)
        return errors, os.path.join(remote, os.path.basename(operation.dest))

    def restore(self, source, destination):
        settings = config.RestoreSettings({**dict.fromkeys(config.RestoreSettings.OPTIONS, ''), 'Source': source, 'Destination': destination,
                                           'SourceType': 'local archive' if os.path.isfile(source) else 'local folder'})
        return self.run_(restore.RestoreOperation(settings))

    def run_(self, operation):
        operation.logger = mock.Mock(wraps=fwlogger.getLogger())
        result = operation.start()
        self.messages = [call.args[1] for call in operation.logger.logmsg.call_args_list if call.args[0] == 'INFO']
        errors = [call.args[1] for call in operation.logger.logmsg.call_args_list if call.args[0] == 'ERROR']
        self.assertEqual(bool(result), not errors, errors)
        return result, '\n'.join(errors)

    def test_hidden_folder_makes_the_backup_partial(self):
        for follow in [0, 1]:
            with self.subTest(followLinks=follow):
                errors, folder = self.backUp(self.home, FollowLinks=follow)
                self.assertIn(self.hidden, errors)
                self.assertEqual(tree(folder + self.home), ['docs', 'docs/a'])

    def hideApps(self):
        """Makes the hidden folder the one where Flatpak installs apps. Returns its path."""
        apps = os.path.join(self.home, '.local', 'share', 'flatpak')
        write(os.path.join(apps, 'app'))
        self.replaced.add(apps)
        with open(hostfiles.MOUNTINFO, 'a') as fh:
            fh.write('36 35 98:0 / %s rw - tmpfs tmpfs rw\n' % apps)
        patch = mock.patch.dict(os.environ, HOME=self.home)
        patch.start()
        self.addCleanup(patch.stop)
        return apps

    def test_installed_apps_are_left_out(self):
        apps = self.hideApps()
        os.symlink(self.home, os.path.join(self.work, 'link'))
        for home, changes in [(self.home, {}), (self.home, {'FollowLinks': 1}), (self.work + '/link', {'FollowLinks': 1})]:
            with self.subTest(home=home, **changes), mock.patch.dict(os.environ, HOME=home):
                # The other hidden folder is still an error if it isn't excluded
                errors, folder = self.backUp(self.home, Excludes=self.hidden, **changes)
                self.assertEqual(errors, '')
                self.assertEqual(tree(folder + self.home), ['.local', '.local/share', 'docs', 'docs/a'])
                self.assertEqual(len([message for message in self.messages if apps in message]), 1, self.messages)

    def test_installed_apps_do_not_hide_other_errors(self):
        apps = self.hideApps()
        errors = self.backUp(self.home)[0]
        self.assertIn(self.hidden, errors)
        self.assertNotIn(apps, errors)

    def test_installed_apps_of_the_set(self):
        # The user asked for them, by name or through a link
        apps = self.hideApps()
        self.assertIn(apps, self.backUp(apps)[0])
        link = os.path.join(self.work, 'link')
        os.symlink(apps, link)
        self.assertIn(link, self.backUp(link, FollowLinks=1)[0])

    def test_hidden_folder_of_the_set(self):
        # What can be accessed inside of it is still backed up
        errors, folder = self.backUp(self.hidden)
        self.assertIn(self.hidden, errors)
        self.assertEqual(tree(folder + self.shared), ['b'])

    def test_hidden_folder_that_is_not_backed_up_does_not_matter(self):
        self.assertEqual(self.backUp(self.home, Excludes=self.hidden)[0], '')
        self.assertEqual(self.backUp(self.home, Recursive=0)[0], '')
        self.assertEqual(self.backUp(os.path.join(self.home, 'docs'), self.shared)[0], '')

    def test_folder_that_the_host_lacks_does_not_matter(self):
        # Flatpak hides ~/.local/share/flatpak even if there is none
        self.absent.add(self.hidden)
        self.assertEqual(self.backUp(self.home)[0], '')

    def test_etc_of_the_host_is_uploaded(self):
        errors, folder = self.backUp(self.etc)
        self.assertEqual(errors, '')
        self.assertEqual(tree(folder + self.etc), ['fstab', 'sub', 'sub/real'])
        self.assertEqual(os.stat(folder + self.etc + '/sub/real').st_mode & 0o777, 0o600)
        # The window shows where they are on the host
        self.assertEqual({path for path in self.shown if path},
                         {self.etc, *(self.etc + '/' + name for name in ('fstab', 'sub', 'sub/real'))})
        # The patterns are for the paths on the host
        folder = self.backUp(self.etc, Excludes=self.etc + '/sub')[1]
        self.assertEqual(tree(folder + self.etc), ['fstab'])

    def test_followed_link_to_a_hidden_folder(self):
        os.symlink(self.etc + '/fstab', os.path.join(self.home, 'docs', 'link'))
        docs = os.path.join(self.home, 'docs')
        self.assertIn('docs/link', self.backUp(docs, FollowLinks=1)[0])
        self.assertEqual(self.backUp(docs)[0], '')

    def test_archive_without_subfolders(self):
        # fwbackups lists the files, tar only gets their names
        operation = backup.BackupOperation()
        operation.options = {'Recursive': False, 'FollowLinks': False}
        self.assertEqual(operation.pathsToArchive([self.etc]), [self.etc, self.etc + '/fstab'])
        operation.options.update(Engine='tar')
        operation.logger = mock.Mock()
        self.assertFalse(operation.checkPaths([self.hidden]))
        self.assertTrue(operation.checkPaths([self.etc]))
        # With subfolders, only tar on the host looks inside
        operation.options.update(Recursive=True)
        self.assertTrue(operation.checkPaths([self.hidden]))

    def test_restore_to_a_hidden_folder_fails(self):
        source = os.path.join(self.home, 'docs')
        for destination in [self.etc, os.path.join(self.hidden, 'new')]:
            with self.subTest(destination=destination):
                before = tree(self.work)
                self.assertIn(destination, self.restore(source, destination)[1])
                self.assertEqual(tree(self.work), before)

    def test_restore_leaves_out_hidden_folders(self):
        source = tempfile.mkdtemp(dir=self.work)
        for name in ['apps/other/new', 'docs/new']:
            write(os.path.join(source, name))
        archive = os.path.join(self.work, 'backup.tar')
        with tarfile.open(archive, 'w') as fh:
            for name in ['apps', 'docs']:
                fh.add(os.path.join(source, name), name)
        for path in [source, archive]:
            with self.subTest(path=path):
                self.assertIn(self.hidden, self.restore(path, self.home)[1])
                self.assertEqual(tree(os.path.join(self.home, 'docs')), ['a', 'new'])
                self.assertFalse(os.path.exists(os.path.join(self.hidden, 'other', 'new')))
                os.remove(os.path.join(self.home, 'docs', 'new'))

    def test_error_if_the_host_does_not_answer(self):
        with mock.patch.object(hostfiles, '_askHost', side_effect=OSError('no answer')):
            self.assertIn('no answer', self.restore(self.home, self.shared)[1])


class NoFlatpakTests(unittest.TestCase):
    def test_everything_is_on_the_host(self):
        with mock.patch.object(hostfiles, '_askHost') as ask:
            files = hostfiles.HostFiles()
            self.assertEqual(files.find('/etc'), '/etc')
            self.assertIsNone(files.find('/does/not/exist'))
            files.checkRead('/etc')
            files.checkWrite('/does/not/exist')
        ask.assert_not_called()
