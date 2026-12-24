# Copyright (C) 2023 Stewart Adam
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
Tests for reading, migrating and saving the configuration files.

Run with: python test/test.config.py
Needs no network. Everything is written to a temporary folder, including the
fwbackups configuration.

test/configs holds set files as each old version wrote them. migrated.json
is what fwbackups 1.43.8-rc4 turned each of them into, before migrations were
rewritten: the rewrite must give the same result.
"""
import base64
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

from unittest import mock

# Use a throwaway home so the real configuration is left alone. This must
# happen before fwbackups is imported: it reads the home folder on import.
SCRATCH = tempfile.mkdtemp(prefix='fwbackups-test-')
os.environ['HOME'] = SCRATCH
os.environ['USERPROFILE'] = SCRATCH
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, os.pardir))

import fwbackups  # noqa: E402
from fwbackups import config  # noqa: E402
from fwbackups import const as constants  # noqa: E402

SAMPLES = os.path.join(HERE, 'configs')
TIMES = {'Custom': 'False', 'Entry': '0 0 * * *'}

# Stands in for crontab(1): keeps the crontab in the file $FAKE_CRONTAB
FAKE_CRONTAB = '''#!/bin/sh
case "$1" in
  -l) [ -f "$FAKE_CRONTAB" ] && cat "$FAKE_CRONTAB" || { echo "no crontab" >&2; exit 1; } ;;
  -r) rm -f "$FAKE_CRONTAB" ;;
  *) cp "$1" "$FAKE_CRONTAB" ;;
esac
'''


def read(path):
    """Returns what a configuration file holds, as written"""
    return config.readFile(path)


def text(path):
    with open(path, encoding='UTF-8') as fh:
        return fh.read()


class ConfigTest(unittest.TestCase):
    def setUp(self):
        shutil.rmtree(constants.LOC, ignore_errors=True)
        config._setupConf()

    def sample(self, name, target=None):
        """Copies a sample file into the sets folder and returns its path"""
        path = os.path.join(constants.SETLOC, target or name)
        shutil.copy(os.path.join(SAMPLES, name), path)
        return path

    def newSet(self, name='test', **options):
        setConf = config.BackupSetConf(os.path.join(constants.SETLOC, '%s.conf' % name), create=True)
        if options:
            setConf.save(['/tmp'], options, TIMES)
        return setConf


class SetMigrationTest(ConfigTest):
    def test_samples_migrate_as_before(self):
        """Every old set file ends up as 1.43.8-rc4 left it"""
        with open(os.path.join(SAMPLES, 'migrated.json')) as fh:
            expected = json.load(fh)
        self.assertEqual(len(expected), 16)
        for name in sorted(expected):
            with self.subTest(sample=name):
                path = self.sample(name)
                config.BackupSetConf(path)
                written = read(path)
                self.assertEqual(written['General'].pop(config.SCHEMA_OPTION), str(config.SET_SCHEMA.version))
                self.assertEqual(written, expected[name])

    def test_original_is_kept(self):
        """The file from before the migration is kept next to it, hidden"""
        path = self.sample('1.43.1.conf')
        original = text(path)
        config.BackupSetConf(path)
        self.assertNotEqual(text(path), original)
        self.assertEqual(text(config.backupPath(path)), original)
        self.assertTrue(os.path.basename(config.backupPath(path)).startswith('.'))
        self.assertFalse(config.backupPath(path).endswith('.conf'))

    def test_migrated_file_is_not_written_again(self):
        path = self.sample('1.43.0.conf')
        config.BackupSetConf(path)
        with mock.patch.object(config, 'writeFile', side_effect=AssertionError('written again')):
            setConf = config.BackupSetConf(path)
        self.assertEqual(setConf.get('Options', 'RemotePort'), '22')

    def test_values_survive_migration(self):
        """A set with a password, paths, excludes and a schedule"""
        path = self.sample('1.43.2rc3-remote.conf')
        setConf = config.BackupSetConf(path)
        options = setConf.getOptions()
        # Stored in plain text before 1.43.3
        self.assertEqual(base64.b64decode(options['RemotePassword']), b's3cret')
        # '%%' stood for '%' while values were interpolated
        self.assertEqual(options['CommandAfter'], 'echo 100% done')
        self.assertEqual(options['Excludes'], '*.tmp\ncache')
        self.assertEqual(options['Engine'], 'rsync')
        self.assertEqual(options['Incremental'], '1')
        self.assertEqual(options['RemotePort'], '2222')
        self.assertEqual(options['OldToKeep'], '3.0')
        self.assertEqual(setConf.getPaths(), ['/etc', '/home/user/Documents'])
        self.assertEqual(setConf.get('Times', 'Custom'), 'True')
        self.assertEqual(setConf.get('Times', 'Entry'), '30 2 * * 1-5')
        # ...and reads the same from the file as from the migration
        self.assertEqual(config.BackupSetConf(path).getOptions(), options)

    def test_old_sets_keep_crossing_filesystems(self):
        setConf = config.BackupSetConf(self.sample('1.43.7.conf'))
        self.assertEqual(setConf.get('Options', 'SingleFilesystem'), '0')
        self.assertEqual(setConf.get('Options', 'Engine'), 'tar.gz')
        self.assertEqual(setConf.get('Options', 'Enabled'), '0')
        self.assertEqual(self.newSet().get('Options', 'SingleFilesystem'), '1')

    def test_unknown_version(self):
        """A file from a version we have no record of is not refused: what
        it lacks is filled in"""
        path = self.sample('1.43.7.conf')
        with open(path, 'w') as fh:
            fh.write(text(os.path.join(SAMPLES, '1.43.7.conf')).replace('Version = 1.43.7', 'Version = 9.9.9~dev'))
        setConf = config.BackupSetConf(path)
        self.assertEqual(setConf.get('Options', 'SingleFilesystem'), '0')
        self.assertEqual(setConf.get('Options', 'Destination'), '/media/disk')
        self.assertEqual(read(path)['General']['Version'], fwbackups.__version__)

    def test_missing_option_is_filled_in(self):
        setConf = self.newSet(Nice=5, Engine='rsync')
        data = read(setConf.setPath)
        del data['Options']['Sparse']
        del data['Options']['SingleFilesystem']
        del data['Times']['Custom']
        config.writeFile(setConf.setPath, data)
        setConf = config.BackupSetConf(setConf.setPath)
        self.assertEqual(setConf.get('Options', 'Sparse'), '0')
        # Not the default of a new set: an existing one must not change
        self.assertEqual(setConf.get('Options', 'SingleFilesystem'), '0')
        self.assertEqual(setConf.get('Times', 'Custom'), 'False')
        self.assertEqual(setConf.get('Options', 'Nice'), '5')
        self.assertEqual(read(setConf.setPath)['Options']['Sparse'], '0')

    def test_file_from_newer_version(self):
        """Used as far as we understand it, and left alone"""
        setConf = self.newSet(Nice=5)
        data = read(setConf.setPath)
        data['General'][config.SCHEMA_OPTION] = str(config.SET_SCHEMA.version + 1)
        data['General']['Version'] = '99.0.0'
        data['Options']['FromTheFuture'] = 'yes'
        del data['Options']['Sparse']
        config.writeFile(setConf.setPath, data)
        before = text(setConf.setPath)
        setConf = config.BackupSetConf(setConf.setPath)
        self.assertTrue(setConf.newer)
        self.assertEqual(setConf.get('Options', 'Nice'), '5')
        self.assertEqual(setConf.get('Options', 'Sparse'), '0')
        self.assertEqual(text(setConf.setPath), before)
        self.assertFalse(os.path.exists(config.backupPath(setConf.setPath)))

    def test_nothing_else_in_the_sets_folder(self):
        """Only hidden files may be left beside the sets"""
        config.BackupSetConf(self.sample('1.43.2.conf'))
        self.newSet(Nice=1)
        visible = [name for name in os.listdir(constants.SETLOC) if not name.startswith('.')]
        self.assertEqual(sorted(visible), ['1.43.2.conf', 'test.conf'])
        self.assertEqual([name for name in os.listdir(constants.SETLOC) if name.endswith('.tmp')], [])


class ValidationTest(ConfigTest):
    def test_wrong_type(self):
        path = self.newSet().setPath
        with self.assertRaises(config.ValidationError):
            config.OneTimeConf(path)
        with self.assertRaises(config.ValidationError):
            config.RestoreConf(path)

    def test_not_a_configuration_file(self):
        path = os.path.join(constants.SETLOC, 'broken.conf')
        for content in ['this is not a configuration file\n', '[Options]\nNice = 0\n', '[General]\nType = Set\nSchemaVersion = one\n']:
            with self.subTest(content=content):
                with open(path, 'w') as fh:
                    fh.write(content)
                # Also a ConfigError, which is what the interface catches
                with self.assertRaises(config.ConfigError) as caught:
                    config.BackupSetConf(path)
                self.assertIsInstance(caught.exception, config.ValidationError)
                self.assertEqual(text(path), content)

    def test_missing_file(self):
        with self.assertRaises(FileNotFoundError):
            config.BackupSetConf(os.path.join(constants.SETLOC, 'missing.conf'))

    def test_empty_file(self):
        path = os.path.join(constants.SETLOC, 'empty.conf')
        open(path, 'w').close()
        with self.assertRaises(config.ValidationError):
            config.BackupSetConf(path)
        self.assertEqual(config.BackupSetConf(path, create=True).get('Options', 'Engine'), 'tar')


class SaveTest(ConfigTest):
    def test_new_set(self):
        setConf = self.newSet()
        data = read(setConf.setPath)
        self.assertEqual(data['General'], {'Type': 'Set', 'Version': fwbackups.__version__,
                                           config.SCHEMA_OPTION: str(config.SET_SCHEMA.version)})
        self.assertEqual(sorted(data), ['General', 'Options', 'Paths', 'Times'])
        self.assertEqual(data['Times'], TIMES)
        self.assertEqual(data['Options']['Destination'], str(constants.USERHOME))
        self.assertEqual(len(data['Options']), 22)
        self.assertEqual(setConf.getPaths(), [])
        self.assertEqual(setConf.getSetName(), 'test')

    def test_save_and_read_back(self):
        setConf = self.newSet()
        setConf.save(['/b', '/a'], {'Nice': 3, 'OldToKeep': 2.0, 'Excludes': '*.o\n*.tmp', 'Enabled': 0},
                     {'Custom': True, 'Entry': '5 4 * * *'})
        for conf in [setConf, config.BackupSetConf(setConf.setPath)]:
            self.assertEqual(conf.getPaths(), ['/a', '/b'])
            self.assertEqual(conf.get('Options', 'Nice'), '3')
            self.assertEqual(conf.get('Options', 'OldToKeep'), '2.0')
            self.assertEqual(conf.get('Options', 'Excludes'), '*.o\n*.tmp')
            self.assertEqual(conf.get('Options', 'Enabled'), '0')
            self.assertEqual(conf.get('Times', 'Custom'), 'True')
            self.assertEqual(conf.get('Times', 'Entry'), '5 4 * * *')
            # Not given: the default
            self.assertEqual(conf.get('Options', 'Engine'), 'tar')
        self.assertEqual(read(setConf.setPath)['Paths'], {'Path0': '/a', 'Path1': '/b'})

    def test_save_replaces_what_was_there(self):
        setConf = self.newSet(Nice=3)
        setConf.save(['/a'], {'Engine': 'rsync'}, TIMES)
        self.assertEqual(setConf.get('Options', 'Nice'), '0')
        self.assertEqual(setConf.getPaths(), ['/a'])

    def test_booleans_are_stored_one_way(self):
        """The interface compares them to '1'"""
        setConf = self.newSet(Recursive=True, Sparse='True', FollowLinks=1, BackupHidden=False, Enabled='0')
        options = read(setConf.setPath)['Options']
        self.assertEqual([options[name] for name in ['Recursive', 'Sparse', 'FollowLinks', 'BackupHidden', 'Enabled']],
                         ['1', '1', '1', '0', '0'])
        # Not a BOOLEAN in the schema: kept as given
        self.assertEqual(read(setConf.setPath)['Times']['Custom'], 'False')

    def test_percent_sign(self):
        """Used to raise 'invalid interpolation syntax' when saving"""
        setConf = self.newSet(CommandBefore='date +%Y-%m-%d > /tmp/started', CommandAfter='echo 100%% %(done)s')
        setConf = config.BackupSetConf(setConf.setPath)
        self.assertEqual(setConf.get('Options', 'CommandBefore'), 'date +%Y-%m-%d > /tmp/started')
        self.assertEqual(setConf.get('Options', 'CommandAfter'), 'echo 100%% %(done)s')

    def test_non_ascii(self):
        setConf = self.newSet(Destination='/media/Sauvegardes d\u2019\u00e9t\u00e9')
        setConf.save(['/home/user/\u6587\u6863'], setConf.getOptions(), TIMES)
        setConf = config.BackupSetConf(setConf.setPath)
        self.assertEqual(setConf.get('Options', 'Destination'), '/media/Sauvegardes d\u2019\u00e9t\u00e9')
        self.assertEqual(setConf.getPaths(), ['/home/user/\u6587\u6863'])

    def test_missing_option_and_section(self):
        import configparser
        setConf = self.newSet()
        with self.assertRaises(configparser.NoOptionError):
            setConf.get('Options', 'NoSuchOption')
        with self.assertRaises(configparser.NoSectionError):
            setConf.get('NoSuchSection', 'Nice')

    def test_cron_line(self):
        setConf = self.newSet("it's", Nice=1)
        entry = setConf.getCronLineText()
        self.assertEqual(entry[:5], ['0', '0', '*', '*', '*'])
        self.assertEqual(entry[-1], constants.CRON_SIGNATURE)
        if not constants.MSWINDOWS and not constants.IS_FLATPAK:
            self.assertEqual(entry[5], "fwbackups-run -l 'it'\\''s'")


class AtomicWriteTest(ConfigTest):
    def test_failed_save_keeps_the_old_file(self):
        setConf = self.newSet(Nice=3)
        before = text(setConf.setPath)
        with mock.patch.object(config.os, 'replace', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                setConf.save(['/a'], {'Nice': 7}, TIMES)
        self.assertEqual(text(setConf.setPath), before)
        self.assertEqual(os.listdir(constants.SETLOC), ['test.conf'])
        self.assertEqual(config.BackupSetConf(setConf.setPath).get('Options', 'Nice'), '3')

    def test_failed_migration_keeps_the_old_file(self):
        path = self.sample('1.43.0.conf')
        before = text(path)
        with mock.patch.object(config.os, 'replace', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                config.BackupSetConf(path)
        self.assertEqual(text(path), before)
        # ...and it migrates the next time
        self.assertEqual(config.BackupSetConf(path).get('Options', 'SingleFilesystem'), '0')

    def test_never_missing_or_half_written(self):
        """Whenever the new file takes the old one's place, it is complete"""
        setConf = self.newSet(Nice=3)
        seen = []
        replace = os.replace

        def check(source, destination):
            seen.append((read(destination)['Options']['Nice'], read(source)['Options']['Nice']))
            replace(source, destination)
        with mock.patch.object(config.os, 'replace', side_effect=check):
            setConf.save(['/a'], {'Nice': 7}, TIMES)
        self.assertEqual(seen, [('3', '7')])

    @unittest.skipIf(constants.MSWINDOWS, 'needs symbolic links')
    def test_link_is_kept(self):
        """A configuration that links elsewhere (dotfiles) stays a link"""
        real = os.path.join(SCRATCH, 'real.conf')
        link = os.path.join(constants.SETLOC, 'linked.conf')
        shutil.copy(self.newSet(Nice=3).setPath, real)
        os.symlink(real, link)
        config.BackupSetConf(link).save(['/a'], {'Nice': 7}, TIMES)
        self.assertTrue(os.path.islink(link))
        self.assertEqual(read(real)['Options']['Nice'], '7')

    @unittest.skipIf(constants.MSWINDOWS, 'no file modes')
    def test_only_readable_by_the_user(self):
        """It holds the password of the remote host"""
        mode = stat.S_IMODE(os.stat(self.newSet(Nice=3).setPath).st_mode)
        self.assertEqual(mode & 0o077, 0)


class OneTimeAndRestoreTest(ConfigTest):
    def test_one_time_defaults(self):
        """Options that the caller leaves out get their default. The lack
        of SingleFilesystem used to stop fwbackups-runonce."""
        oneTime = config.OneTimeConf(constants.ONETIMELOC, True)
        oneTime.save(['/a'], {'Engine': 'tar.gz', 'Recursive': 1})
        options = config.OneTimeConf(constants.ONETIMELOC).getOptions()
        self.assertEqual(options['Engine'], 'tar.gz')
        self.assertEqual(options['SingleFilesystem'], '0')
        self.assertEqual(len(options), 18)
        self.assertEqual(config.OneTimeConf(constants.ONETIMELOC).getPaths(), ['/a'])

    def test_create_starts_over(self):
        config.OneTimeConf(constants.ONETIMELOC, True).save(['/a'], {'Engine': 'rsync'})
        oneTime = config.OneTimeConf(constants.ONETIMELOC, True)
        self.assertEqual(oneTime.get('Options', 'Engine'), 'tar')
        self.assertEqual(oneTime.getPaths(), [])
        config.RestoreConf(constants.RESTORELOC, True).save({'Source': '/backup.tar'})
        self.assertEqual(config.RestoreConf(constants.RESTORELOC).getOptions()['Source'], '/backup.tar')
        self.assertEqual(config.RestoreConf(constants.RESTORELOC, True).getOptions()['Source'], str(constants.USERHOME))

    def test_restore_defaults(self):
        restore = config.RestoreConf(constants.RESTORELOC, True)
        self.assertEqual(sorted(restore.getOptions()),
                         ['Destination', 'RemoteHost', 'RemotePassword', 'RemotePort',
                          'RemoteSource', 'RemoteUsername', 'Source', 'SourceType'])

    @unittest.skipIf(constants.MSWINDOWS, 'needs tar')
    def test_runonce(self):
        """The launcher runs a backup from the options it is given alone"""
        home = tempfile.mkdtemp(dir=SCRATCH)
        os.makedirs(os.path.join(home, '.fwbackups', 'Sets'))
        source, destination = os.path.join(home, 'source'), os.path.join(home, 'destination')
        os.mkdir(source)
        with open(os.path.join(source, 'file.txt'), 'w') as fh:
            fh.write('contents')
        result = subprocess.run(
            [sys.executable, os.path.join(HERE, os.pardir, 'bin', 'fwbackups-runonce.py'),
             '--destination-type=local', '--engine=tar', '-r', source, destination],
            env=dict(os.environ, HOME=home, USERPROFILE=home), capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        archives = [name for name in os.listdir(destination) if name.endswith('.tar')]
        self.assertEqual(len(archives), 1, result.stdout + result.stderr)
        self.assertFalse(archives[0].startswith(('Incomplete-', 'Partial-')), archives)


class PreferencesTest(ConfigTest):
    DEFAULTS = {'ShowNotifications': '1', 'DontShowMe_OldVerWarn': '0', 'DontShowMe_ClearLog': '0',
                'DontShowMe_CronMissing': '0', 'TempDir': '', 'AlwaysShowDebug': '0'}

    def prefs(self, version):
        shutil.copy(os.path.join(SAMPLES, 'prefs', '%s.conf' % version), constants.PREFSLOC)
        return config.PrefsConf()

    def test_new(self):
        with self.assertRaises(FileNotFoundError):
            config.PrefsConf()
        prefs = config.PrefsConf(create=True)
        self.assertEqual(prefs.getPreferences(), self.DEFAULTS)
        self.assertEqual(read(constants.PREFSLOC)['General'][config.SCHEMA_OPTION], str(config.PREFS_SCHEMA.version))

    def test_samples(self):
        expected = {
            '1.43.4': dict(self.DEFAULTS, DontShowMe_ClearLog='1'),
            '1.43.7': dict(self.DEFAULTS, ShowNotifications='0', AlwaysShowDebug='1', TempDir='/var/tmp'),
            '1.43.8-rc4': dict(self.DEFAULTS, DontShowMe_CronMissing='1'),
        }
        for version in sorted(expected):
            with self.subTest(version=version):
                self.assertEqual(self.prefs(version).getPreferences(), expected[version])
                self.assertEqual(read(constants.PREFSLOC)['Preferences'], expected[version])
                self.assertEqual(config.PrefsConf().getPreferences(), expected[version])

    def test_set(self):
        prefs = config.PrefsConf(create=True)
        prefs.set('Preferences', 'DontShowMe_ClearLog', 1)
        prefs.set('Preferences', 'ShowNotifications', False)
        prefs.set('Preferences', 'TempDir', '/var/tmp/100%')
        prefs = config.PrefsConf()
        self.assertEqual(prefs.get('Preferences', 'DontShowMe_ClearLog'), '1')
        self.assertEqual(prefs.get('Preferences', 'ShowNotifications'), '0')
        self.assertIs(prefs.getboolean('Preferences', 'ShowNotifications'), False)
        self.assertIs(prefs.getboolean('Preferences', 'DontShowMe_ClearLog'), True)
        self.assertEqual(prefs.get('Preferences', 'TempDir'), '/var/tmp/100%')

    def test_save(self):
        prefs = config.PrefsConf(create=True)
        prefs.save({'AlwaysShowDebug': 1})
        self.assertEqual(config.PrefsConf().getPreferences(), dict(self.DEFAULTS, AlwaysShowDebug='1'))

    @unittest.skipIf(constants.MSWINDOWS or constants.IS_FLATPAK, 'needs a stand-in for crontab')
    def test_crontab_entries_are_marked(self):
        """Preferences from before 1.43.3rc6: the crontab entries of that
        time are replaced by ones that carry our comment"""
        binFolder = tempfile.mkdtemp(dir=SCRATCH)
        crontab = os.path.join(binFolder, 'crontab.txt')
        with open(os.path.join(binFolder, 'crontab'), 'w') as fh:
            fh.write(FAKE_CRONTAB)
        os.chmod(os.path.join(binFolder, 'crontab'), 0o755)
        with open(crontab, 'w') as fh:
            fh.write('# mine\n0 1 * * * fwbackups-run -l documents\n5 5 * * * other-job\n')
        self.newSet('documents', Nice=1)
        environment = {'PATH': binFolder + os.pathsep + os.environ['PATH'], 'FAKE_CRONTAB': crontab}
        with mock.patch.dict(os.environ, environment):
            prefs = self.prefs('1.43.2beta3')
        self.assertEqual(prefs.getPreferences(), dict(self.DEFAULTS, DontShowMe_ClearLog='1', AlwaysShowDebug='1'))
        self.assertEqual(text(crontab).splitlines(),
                         ['# mine', '5 5 * * * other-job',
                          "0 0 * * * fwbackups-run -l 'documents' " + constants.CRON_SIGNATURE])
        # Only once
        with mock.patch.object(config, 'resignCrontabEntries', side_effect=AssertionError('again')):
            config.PrefsConf()


if __name__ == '__main__':
    try:
        unittest.main(warnings='ignore')
    finally:
        shutil.rmtree(SCRATCH, ignore_errors=True)
