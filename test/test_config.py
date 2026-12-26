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
Tests for saving and loading the settings of backup sets.

Run with: uv run pytest test/test_config.py
Needs no network and no SSH server. Everything is written to a temporary
folder, and the crontab is never touched.
"""
import base64
import json
import os
import shutil
import stat
import sys
import tempfile
import unittest
from typing import ClassVar
from unittest import mock

# Use a throwaway home so the real configuration and log are left alone. This
# must happen before fwbackups is imported: it reads the home folder on import.
SCRATCH = tempfile.mkdtemp(prefix='fwbackups-test-')
os.environ['HOME'] = SCRATCH
os.environ['USERPROFILE'] = SCRATCH
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, os.pardir))

import fwbackups
from fwbackups import config, cron, ui
from fwbackups import const as constants
from fwbackups.operations import backup, restore
from fwbackups.ui.set_configuration import SetConfigurationWindow

TIMES = {'Custom': False, 'Entry': '0 0 * * *'}
PASSWORD = 'pässwörd-密码-%'


def tearDownModule():
    shutil.rmtree(SCRATCH)


def setPath(name):
    return os.path.join(constants.SETLOC, name + '.conf')


def read(path):
    with open(path, encoding='utf-8') as fh:
        return fh.read()


def write(path, text):
    with open(path, 'w', encoding='utf-8') as fh:
        fh.write(text)


class ConfigTestCase(unittest.TestCase):
    def setUp(self):
        shutil.rmtree(constants.LOC, ignore_errors=True)
        config._setupConf()

    def makeSet(self, name='docs', paths=('/original',), **options):
        """Saves a set with default options, except for those given"""
        conf = config.BackupSetConf(setPath(name), True)
        conf.save(list(paths), dict(conf.getOptions(), **options), TIMES)
        return conf

    def makeOperations(self, **options):
        """Saves a set, a one-time backup and a restore with the options, and
        returns the operation for each"""
        self.makeSet(**options)
        onetime = config.OneTimeConf(constants.ONETIMELOC, True)
        onetime.save(['/original'], dict(onetime.getOptions(), SingleFilesystem=0, **options))
        settings = config.RestoreSettings({**dict.fromkeys(config.RestoreSettings.OPTIONS, ''), **options})
        return [backup.SetBackupOperation(setPath('docs'), logger=mock.Mock()),
                backup.OneTimeBackupOperation(constants.ONETIMELOC, logger=mock.Mock()),
                restore.RestoreOperation(settings, logger=mock.Mock())]

    def assertNoLeftovers(self):
        self.assertEqual([name for name in os.listdir(constants.SETLOC) if not name.endswith('.conf')], [])


class SpecialCharactersTest(ConfigTestCase):
    def test_values_survive_save_and_reload(self):
        paths = ['/data/100%', '/data/%(Engine)s', '/data/%%', '/data/it\'s "ünï" 文']
        command = 'tar cf "/tmp/$(date +%F)-%%-ü.tar" \'/x\''
        self.makeSet(paths=paths, CommandBefore=command, CommandAfter='date +%F', Excludes='*%\n%20*')
        conf = config.BackupSetConf(setPath('docs'))
        self.assertEqual(conf.getPaths(), sorted(paths))
        options = conf.getOptions()
        self.assertEqual(options['CommandBefore'], command)
        self.assertEqual(options['CommandAfter'], 'date +%F')
        self.assertEqual(options['Excludes'], '*%\n%20*')
        # Saving what was loaded must not change it further
        conf.save(conf.getPaths(), options, TIMES)
        self.assertEqual(config.BackupSetConf(setPath('docs')).getOptions(), options)

    def test_other_configuration_files(self):
        onetime = config.OneTimeConf(constants.ONETIMELOC, True)
        onetime.save(['/100%'], onetime.getOptions())
        self.assertEqual(config.OneTimeConf(constants.ONETIMELOC).getPaths(), ['/100%'])

    def test_existing_files_load_with_the_same_values(self):
        self.makeSet(CommandBefore='BEFORE', CommandAfter='AFTER')
        # `%%' was the only way to save a `%' until now. A single one is found in
        # files that were written by 1.43.7 and older, or edited by hand.
        write(setPath('docs'), read(setPath('docs')).replace('BEFORE', 'date +%%F').replace('AFTER', 'date +%F'))
        options = config.BackupSetConf(setPath('docs')).getOptions()
        self.assertEqual(options['CommandBefore'], 'date +%F')
        self.assertEqual(options['CommandAfter'], 'date +%F')

    def test_exclusions_that_look_like_comments(self):
        excludes = '#first\n#*#\n;*\n#\n*.bak\n\n# spaces = [x]: y\n;last'
        conf = self.makeSet(Excludes=excludes)
        options = config.BackupSetConf(setPath('docs')).getOptions()
        self.assertEqual(options, conf.getOptions())
        self.assertEqual(options['Excludes'], excludes)
        # Also when there is nothing on the first line
        self.makeSet(Excludes='\n#*#')
        self.assertEqual(config.BackupSetConf(setPath('docs')).get('Options', 'Excludes'), '\n#*#')
        onetime = config.OneTimeConf(constants.ONETIMELOC, True)
        onetime.save(['/original'], dict(onetime.getOptions(), Excludes=excludes))
        self.assertEqual(config.OneTimeConf(constants.ONETIMELOC).getOptions()['Excludes'], excludes)

    def test_existing_file_with_comments(self):
        # fwbackups writes no comments, but they can be added by hand
        self.makeSet(Excludes='*.bak\n#*#\n*.tmp', CommandBefore='BEFORE')
        expected = config.BackupSetConf(setPath('docs')).getOptions()
        text = read(setPath('docs'))
        # This is how the exclusions have always been stored
        self.assertIn('\nExcludes = *.bak\n\t#*#\n\t*.tmp\n', text)
        text = text.replace('[Options]\n', '# one\n[Options]\n\t; two = 2\n; Nice = 5\n')
        text = text.replace('CommandBefore = BEFORE\n', 'CommandBefore = BEFORE\n\t# three\n  ;four\n')
        text = text.replace('\t*.tmp\n', '# five\n  # six\n\t*.tmp\n#seven\n')
        write(setPath('docs'), text)
        self.assertEqual(config.BackupSetConf(setPath('docs')).getOptions(), expected)

    def test_password(self):
        for operation in self.makeOperations(RemotePassword=config.encodePassword(PASSWORD)):
            with self.subTest(type(operation).__name__):
                self.assertEqual(operation.options['RemotePassword'], PASSWORD)
        # The format of ASCII passwords has not changed
        self.assertEqual(config.encodePassword('secret'), base64.b64encode(b'secret').decode())

    def test_upgrade_with_special_characters(self):
        # The last version that stored passwords as plain text
        text = read(os.path.join(HERE, 'configs', '1.43.2.conf'))
        text = text.replace('[Paths]', '[Paths]\nPath0 = /100%')
        text = text.replace('RemotePassword = ', 'RemotePassword = ' + PASSWORD)
        text = text.replace('CommandAfter = ', 'CommandAfter = date +%F')
        write(setPath('old'), text)
        for attempt in ('upgrade', 'reload'):
            with self.subTest(attempt):
                conf = config.BackupSetConf(setPath('old'))
                self.assertEqual(conf.getPaths(), ['/100%'])
                self.assertEqual(conf.get('Options', 'CommandAfter'), 'date +%F')
                self.assertEqual(config.decodePassword(conf.get('Options', 'RemotePassword')), PASSWORD)


class OperationOptionsTest(ConfigTestCase):
    def test_port(self):
        for saved, expected in [('', ''), (22, 22), ('2222', 2222)]:
            for operation in self.makeOperations(RemotePort=saved):
                with self.subTest(type(operation).__name__, saved=saved):
                    self.assertEqual(operation.options['RemotePort'], expected)

    def test_types_of_backup_options(self):
        # The window saves the number of old backups as a decimal number
        changes = {'Sparse': 1, 'Recursive': 0, 'Incremental': 'True', 'Nice': -5, 'OldToKeep': 3.0, 'Enabled': 0}
        expected = {'Sparse': True, 'Recursive': False, 'Incremental': True, 'Nice': -5}
        backupSet, onetime, _restore = self.makeOperations(**changes)
        for operation, more in [(backupSet, {'OldToKeep': 3, 'Enabled': False}), (onetime, {})]:
            for option, value in {**expected, **more}.items():
                with self.subTest(type(operation).__name__, option=option):
                    self.assertEqual(operation.options[option], value)
                    self.assertIs(type(operation.options[option]), type(value))
        forced = backup.SetBackupOperation(setPath('docs'), logger=mock.Mock(), forceRun=True)
        self.assertIs(forced.options['Enabled'], True)


class NewFilesTest(ConfigTestCase):
    BACKUP_OPTIONS = f"""DestinationType = local
Destination = {constants.USERHOME}
Recursive = 1
PkgListsToFile = 1
DiskInfoToFile = 0
BackupHidden = 1
Incremental = 0
Engine = tar
Sparse = 0
Nice = 0
Excludes = 
FollowLinks = 0
RemoteHost = 
RemotePort = 
RemoteUsername = 
RemotePassword = 
RemoteFolder = 
"""

    def assertFile(self, path, kind, text):
        self.assertEqual(read(path), f'[General]\nVersion = {fwbackups.__version__}\nType = {kind}\n\n{text}\n')

    def test_set(self):
        config.BackupSetConf(setPath('docs'), True)
        self.assertFile(setPath('docs'), 'Set', '[Paths]\n\n[Times]\nCustom = False\nEntry = 0 0 * * *\n\n'
                        '[Options]\nEnabled = 1\nCommandBefore = \nCommandAfter = \nOldToKeep = 1\n' +
                        self.BACKUP_OPTIONS + 'SingleFilesystem = 1\nSchemaVersion = 7\n')

    def test_onetime(self):
        config.OneTimeConf(constants.ONETIMELOC, True)
        self.assertFile(constants.ONETIMELOC, 'OneTime', '[Paths]\n\n[Options]\n' + self.BACKUP_OPTIONS)

    def test_preferences(self):
        config.PrefsConf(create=True)
        self.assertFile(constants.PREFSLOC, 'Preferences', '[Preferences]\nShowNotifications = 1\nDontShowMe_OldVerWarn = 0\n'
                        'DontShowMe_ClearLog = 0\nDontShowMe_CronMissing = 0\nTempDir = \nAlwaysShowDebug = 0\nSchemaVersion = 6\n')

    def test_onetime_is_replaced(self):
        """Each new one-time backup starts from the default values"""
        conf = config.OneTimeConf(constants.ONETIMELOC, True)
        defaults = conf.getOptions()
        changed = dict(defaults, Destination='/elsewhere', RemotePort='2222')
        conf.save(['/b', '/a'], changed)
        self.assertEqual(config.OneTimeConf(constants.ONETIMELOC).getOptions(), changed)
        self.assertEqual(config.OneTimeConf(constants.ONETIMELOC, True).getOptions(), defaults)
        self.assertNotIn('/a', read(constants.ONETIMELOC).split())


class RestoreSettingsTest(ConfigTestCase):
    def setUp(self):
        super().setUp()
        self.options = dict(dict.fromkeys(config.RestoreSettings.OPTIONS, ''), Source='/100%', RemotePort='2222')

    def test_options(self):
        settings = config.RestoreSettings(self.options)
        self.assertEqual(settings.getOptions(), self.options)
        # Operations convert the options that they get
        settings.getOptions()['RemotePort'] = 22
        self.assertEqual(settings.getOptions(), self.options)

    def test_spaces_around_values(self):
        settings = config.RestoreSettings({**self.options, 'RemoteHost': ' server\n', 'Source': '/my files '})
        self.assertEqual(settings.getOptions(), {**self.options, 'RemoteHost': 'server', 'Source': '/my files'})

    def test_missing_options(self):
        with self.assertRaises(config.ValidationError) as caught:
            config.RestoreSettings({option: '' for option in self.options if option not in ('Source', 'RemotePort')})
        self.assertEqual(str(caught.exception), 'These settings are missing: Source, RemotePort')

    def test_file_of_older_versions_is_deleted(self):
        write(constants.RESTORELOC, '[Options]\nRemotePassword = c2VjcmV0\n')
        config._setupConf()
        self.assertFalse(os.path.exists(constants.RESTORELOC))


class OldFilesTest(ConfigTestCase):
    """Files in test/configs are as each old version wrote them. upgraded.json
    is what 1.43.8-rc4 turned them into: later versions must do the same."""

    def assertUpgraded(self, kind, folder, path, conf):
        with open(os.path.join(HERE, 'configs', 'upgraded.json'), encoding='utf-8') as fh:
            expected = json.load(fh)[kind]
        for name, sections in expected.items():
            with self.subTest(name):
                shutil.copy(os.path.join(folder, name), path)
                for attempt in ('upgrade', 'reload'):
                    settings = conf()
                    self.assertEqual(settings.get('General', 'Version'), fwbackups.__version__, attempt)
                    actual = config.ConfigFile(path).generateDict()
                    del actual['General']['Version']
                    number = actual[settings.OPTIONS_SECTION].pop('SchemaVersion')
                    self.assertEqual(number, str(len(settings.UPGRADES)), attempt)
                    self.assertEqual(actual, sections, attempt)

    def test_sets(self):
        self.assertUpgraded('sets', os.path.join(HERE, 'configs'), setPath('old'), lambda: config.BackupSetConf(setPath('old')))

    def test_preferences(self):
        with mock.patch.object(cron, 'is_available', return_value=False):
            self.assertUpgraded('prefs', os.path.join(HERE, 'configs', 'prefs'), constants.PREFSLOC, config.PrefsConf)


    def test_steps_start_at_the_version_of_the_file(self):
        """A new pattern must not catch versions that an earlier step handles"""
        expected = {
            config.BackupSetConf: {
                '1.43': 0, '1.43.0beta1': 0, '1.43.1': 1, '1.43.2beta3': 2, '1.43.2': 2, '1.43.2rc1': 3,
                '1.43.2rc3': 4, '1.43.3rc1': 5, '1.43.3rc2': 5, '1.43.3rc3': 6, '1.43.3': 6, '1.43.7': 6,
                '1.43.8-rc2': 6, '1.43.8-rc3': 7, '2.0.0': 7},
            config.PrefsConf: {
                '1.43.0': 0, '1.43.1': 0, '1.43.2beta1': 1, '1.43.2beta3': 1, '1.43.2rc1': 2, '1.43.2': 2,
                '1.43.3rc5': 2, '1.43.3rc6': 3, '1.43.3': 3, '1.43.4': 3, '1.43.5': 4, '1.43.7': 4,
                '1.43.8-rc1': 5, '2.0.0': 5}}
        for conf, versions in expected.items():
            for version, first in versions.items():
                with self.subTest(conf=conf.__name__, version=version):
                    self.assertEqual(conf._firstUpgrade(version), first)


class SchemaVersionTest(ConfigTestCase):
    def setNumber(self, number):
        text = read(setPath('docs'))
        self.assertIn('\nSchemaVersion = 7\n', text)
        write(setPath('docs'), text.replace('SchemaVersion = 7', f'SchemaVersion = {number}'))

    def test_only_later_steps_run(self):
        """The number counts, whatever the version is"""
        steps = []
        upgrades = config.BackupSetConf.UPGRADES + ((None, lambda conf: steps.append('8')), (None, lambda conf: steps.append('9')))
        for number, expected in ((7, ['8', '9']), (8, ['9']), (9, []), (12, [])):
            for version in (fwbackups.__version__, '1.43.1', '2.0.0-beta.1'):
                with self.subTest(number=number, version=version):
                    self.makeSet(Nice=5)
                    self.setNumber(number)
                    write(setPath('docs'), read(setPath('docs')).replace(fwbackups.__version__, version))
                    steps.clear()
                    with mock.patch.object(config.BackupSetConf, 'UPGRADES', upgrades):
                        conf = config.BackupSetConf(setPath('docs'))
                    self.assertEqual(steps, expected)
                    self.assertEqual(conf.get('Options', 'SchemaVersion'), str(max(number, 9)))
                    self.assertEqual(conf.get('Options', 'Nice'), '5')

    def test_files_without_a_number(self):
        """1.44.0 and older leave out the number when they save a set"""
        for number in ('', 'x', '-1'):
            with self.subTest(number=number):
                self.makeSet(RemotePassword=config.encodePassword(PASSWORD))
                expected = config.BackupSetConf(setPath('docs')).getOptions()
                self.setNumber(number)
                conf = config.BackupSetConf(setPath('docs'))
                self.assertEqual(conf.getOptions(), expected)
                self.assertEqual(conf.get('Options', 'SchemaVersion'), '7')

    def test_current_file_is_not_written(self):
        self.makeSet()
        config.PrefsConf(create=True)
        with mock.patch.object(config.os, 'replace', side_effect=AssertionError('written')):
            config.BackupSetConf(setPath('docs'))
            config.PrefsConf()

    def test_additions_by_later_versions(self):
        """They can add to the file without locking this version out"""
        self.makeSet(Nice=5)
        write(setPath('docs'), read(setPath('docs')).replace('Type = Set\n', 'Type = Set\nLater = 1\n') + '[Later]\nOption = 1\n')
        self.assertEqual(config.BackupSetConf(setPath('docs')).get('Options', 'Nice'), '5')

    def test_not_among_the_options(self):
        self.assertNotIn('SchemaVersion', self.makeSet().getOptions())
        self.assertNotIn('SchemaVersion', config.PrefsConf(create=True).getPreferences())
        # Files that only pass on settings are never upgraded
        config.OneTimeConf(constants.ONETIMELOC, True)
        self.assertNotIn('SchemaVersion', read(constants.ONETIMELOC))


class WrongTypeTest(ConfigTestCase):
    def test_error_names_the_file(self):
        for conf, path, kind in ((config.BackupSetConf, setPath('docs'), 'set'),
                                 (config.OneTimeConf, constants.ONETIMELOC, 'one-time')):
            with self.subTest(kind):
                conf(path, True)
                write(path, read(path).replace('Type = ', 'Type = Other'))
                with self.assertRaises(config.ValidationError) as caught:
                    conf(path)
                self.assertEqual(str(caught.exception), f"'{path}' is not a {kind} configuration file.")


class DamagedPreferencesTest(ConfigTestCase):
    GOOD = '[General]\nType = Preferences\nVersion = 1.44.0\n\n[Preferences]\nShowNotifications = 1\n'
    DAMAGED: ClassVar = {
        'no sections': b'garbage\n',
        'cut off': b'[General]\nType = Prefer',
        'no version': GOOD.replace('Version = 1.44.0\n', '').encode(),
        'no type': GOOD.replace('Type = Preferences\n', '').encode(),
        'an option twice': (GOOD + 'ShowNotifications = 1\n').encode(),
        'missing options': GOOD.encode(),
        'binary': b'\xff\xfe\x00',
    }

    def damage(self, content):
        with open(constants.PREFSLOC, 'wb') as fh:
            fh.write(content)

    def test_reported_and_left_alone(self):
        for name, content in self.DAMAGED.items():
            with self.subTest(name):
                self.damage(content)
                with self.assertRaises(config.ValidationError):
                    config.PrefsConf(create=True)
                with open(constants.PREFSLOC, 'rb') as fh:
                    self.assertEqual(fh.read(), content)

    def test_window_asks_and_keeps_the_file(self):
        app = mock.MagicMock()
        app._damagedPreferencesPath = ui.fwbackupsApp._damagedPreferencesPath
        for name in ('.bak', '.bak2'):
            with self.subTest(name):
                self.damage(name.encode())
                self.addCleanup(os.remove, f'{constants.PREFSLOC}{name}')
                app.reset_mock()
                ui.fwbackupsApp.runSetup(app)
                app._finishSetup.assert_not_called()
                self.assertIn(f'{constants.PREFSLOC}{name}', app.displayConfirm.call_args.args[2])
                self.assertEqual(read(constants.PREFSLOC), name)
                ui.fwbackupsApp._resetPreferences(app)
                app._finishSetup.assert_called_once()
                self.assertEqual(read(f'{constants.PREFSLOC}{name}'), name)
                self.assertEqual(config.PrefsConf().get('Preferences', 'ShowNotifications'), '1')


class FailedSaveTest(ConfigTestCase):
    def assertSaveFails(self, conf, paths=('/new',), exception=OSError, **changes):
        """Checks that a save fails without any effect on the file or conf"""
        before = read(setPath('docs'))
        with self.assertRaises(exception):
            conf.save(list(paths), dict(conf.getOptions(), Nice=5, **changes), TIMES)
        self.assertEqual(read(setPath('docs')), before)
        self.assertEqual(conf.getPaths(), ['/original'])
        self.assertEqual(conf.get('Options', 'Nice'), '0')
        self.assertNoLeftovers()

    @unittest.skipUnless(os.path.exists('/dev/full'), 'needs /dev/full')
    def test_disk_full(self):
        conf = self.makeSet()
        real_open = open

        def full_open(file, *args, **kwargs):
            if isinstance(file, int):
                os.close(file)
                file = '/dev/full'
            return real_open(file, *args, **kwargs)
        with mock.patch.object(config, 'open', full_open, create=True):
            self.assertSaveFails(conf)

    def test_replacing_the_file_fails(self):
        conf = self.makeSet()
        with mock.patch.object(config.os, 'replace', side_effect=PermissionError):
            self.assertSaveFails(conf)

    def test_file_name_that_is_not_utf8(self):
        self.assertSaveFails(self.makeSet(), paths=[os.fsdecode(b'/caf\xe9')], exception=UnicodeEncodeError)

    def test_missing_option(self):
        conf = self.makeSet()
        before = read(setPath('docs'))
        with self.assertRaises(config.ValidationError):
            conf.save(['/new'], {'Nice': 5}, TIMES)
        self.assertEqual(read(setPath('docs')), before)
        self.assertEqual(conf.getPaths(), ['/original'])

    def test_failed_upgrade_keeps_the_old_file(self):
        # The upgrade itself works, but the missing option makes the result invalid
        text = read(os.path.join(HERE, 'configs', '1.43.3rc2.conf')).replace('Engine = tar\n', '')
        write(setPath('docs'), text)
        with self.assertRaises(config.ValidationError):
            config.BackupSetConf(setPath('docs'))
        self.assertEqual(read(setPath('docs')), text)
        self.assertNoLeftovers()

    def test_save_keeps_symlink_and_permissions(self):
        conf = self.makeSet()
        target = os.path.join(SCRATCH, 'elsewhere.conf')
        os.rename(setPath('docs'), target)
        os.chmod(target, 0o640)
        os.symlink(target, setPath('docs'))
        conf.save(['/new'], conf.getOptions(), TIMES)
        self.assertTrue(os.path.islink(setPath('docs')))
        self.assertIn('/new', read(target))
        self.assertEqual(stat.S_IMODE(os.stat(target).st_mode), 0o640)

    def test_merge_defaults(self):
        # Used to import sets from before 1.43.0
        conf = config.BackupSetConf(setPath('docs'), True)
        conf.save(['/new'], {'OldToKeep': 7}, {}, mergeDefaults=True)
        conf = config.BackupSetConf(setPath('docs'))
        self.assertEqual(conf.getPaths(), ['/new'])
        self.assertEqual(conf.get('Options', 'OldToKeep'), '7')
        self.assertEqual(conf.get('Options', 'Engine'), 'tar')


class WindowTest(ConfigTestCase):
    """Runs methods of the main window on a stand-in for it, without a display"""

    def setUp(self):
        super().setUp()
        self.app = mock.Mock()
        self.scheduled = []
        for patcher in (mock.patch.object(cron, 'read', return_value=[]),
                        mock.patch.object(cron, 'write', side_effect=self.writeCrontab),
                        mock.patch.object(ui.widgets, 'doGtkEvents')):
            patcher.start()
            self.addCleanup(patcher.stop)

    def writeCrontab(self, lines):
        self.scheduled = [line.generate_entry_text() for line in lines]
        return True

    def test_damaged_sets_do_not_stop_the_others(self):
        self.makeSet('a-good')
        self.makeSet('z-good')
        good = read(setPath('a-good'))
        damaged = {
            'empty': '',
            'garbage': 'not a configuration file\n',
            'truncated': good[:good.index('[Options]')],
            'wrong-type': good.replace('Type = Set', 'Type = OneTime'),
            'no-schedule': good.replace('Entry = ', 'Other = '),
            'bad-schedule': good.replace('Entry = 0 0 * * *', 'Entry = daily'),
        }
        for name, text in damaged.items():
            self.assertNotEqual(text, good)
            write(setPath(name), text)
        with open(setPath('binary'), 'wb') as fh:
            fh.write(b'\xff\xfe\x00')
        ui.fwbackupsApp.regenerateCrontab(self.app)
        self.assertEqual(len(self.scheduled), 2, self.scheduled)
        self.assertIn("'a-good'", self.scheduled[0])
        self.assertIn("'z-good'", self.scheduled[1])
        # The user hears about each of the damaged ones
        self.assertEqual(self.app.displayError.call_count, len(damaged) + 1)

    def applyRename(self, saveConfiguration):
        """Renames the set `docs' to `papers' in the set window"""
        self.makeSet('docs')
        self.window = SetConfigurationWindow(self.app)
        self.window.action = 'editingSet;docs'
        self.app.ui.backupset1NameEntry.get_text.return_value = 'papers'
        self.app.ui.backupset2DestinationTypeCombobox.get_active.return_value = 0
        with mock.patch.object(self.window, 'saveConfiguration', side_effect=saveConfiguration):
            self.window.on_backupsetApplyButton_clicked(None)

    def test_failed_rename_keeps_the_old_set(self):
        self.applyRename(OSError('No space left on device'))
        self.assertEqual(os.listdir(constants.SETLOC), ['docs.conf'])
        self.assertEqual(self.window.action, 'editingSet;docs')
        self.app.displayError.assert_called_once()
        self.app.ui.backupset.hide.assert_not_called()

    def test_rename(self):
        self.applyRename(lambda conf: conf.save(['/new'], conf.getOptions(), TIMES))
        self.assertEqual(os.listdir(constants.SETLOC), ['papers.conf'])
        self.assertEqual(config.BackupSetConf(setPath('papers')).getPaths(), ['/new'])
        self.app.regenerateCrontab.assert_called_once()
        self.app.displayError.assert_not_called()


if __name__ == '__main__':
    unittest.main()
