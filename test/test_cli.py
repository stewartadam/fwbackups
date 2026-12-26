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
Tests the command-line tools: that they work in a home folder without fwbackups
settings, and that their exit status tells whether the backup worked.

Run with: uv run pytest test/test_cli.py
Needs tar and rsync, but no network and no SSH server. Everything is written to
a temporary folder, including the fwbackups configuration and log.
"""
import base64
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import tomllib
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir)
OK, FAILED, PARTIAL = 0, 1, 3

# Saves a set in the home folder of the process that runs it
SAVE_SET = """
import json, sys
from fwbackups import config, const
name, changes, *paths = sys.argv[1:]
config._setupConf()
conf = config.BackupSetConf(str(const.SETLOC / (name + '.conf')), create=True)
options = conf.getOptions()
options.update(json.loads(changes))
conf.save(paths, options, {'Custom': 'False', 'Entry': '0 0 * * *'})
"""


# Runs bin/fwbackups-runonce.py, but only writes down the settings of the backup
SAVE_ONE_TIME_SETTINGS = """
import json, runpy, sys
from fwbackups.operations import Result, backup

class Operation:
    def __init__(self, settings, logger):
        with open(output, 'w') as fh:
            json.dump([settings.getPaths(), settings.getOptions()], fh)

    def start(self):
        return Result.SUCCESS

output, script, *arguments = sys.argv[1:]
backup.OneTimeBackupOperation = Operation
sys.argv = [script, *arguments]
runpy.run_path(script, run_name='__main__')
"""


class CommandLineTests(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix='fwbackups-test-')
        self.addCleanup(shutil.rmtree, self.home)
        # LANGUAGE: the names and messages below are the untranslated ones
        self.env = dict(os.environ, HOME=self.home, PYTHONPATH=ROOT, LANGUAGE='C')
        self.source = os.path.join(self.home, 'source')
        self.missing = os.path.join(self.home, 'missing')
        self.destination = os.path.join(self.home, 'destination')
        os.mkdir(self.source)
        with open(os.path.join(self.source, 'file'), 'w') as fh:
            fh.write('content')

    def command(self, tool, *args):
        return [sys.executable, os.path.join(ROOT, 'bin', tool + '.py'), *args]

    def check(self, status, tool, *args):
        """Runs a tool, checks its exit status and returns what it printed"""
        result = subprocess.run(self.command(tool, *args), env=self.env, text=True, timeout=60, check=False,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.assertEqual(result.returncode, status, result.stdout)
        self.assertNotIn('Traceback', result.stdout)
        return result.stdout

    def runOnce(self, status, engine, *paths):
        return self.check(status, 'fwbackups-runonce', '--destination-type=local', '--engine=' + engine,
                          '--recursive', *paths, self.destination)

    def saveSet(self, name, *paths, **options):
        options = {'Destination': self.destination, 'PkgListsToFile': 0, **options}
        subprocess.run([sys.executable, '-c', SAVE_SET, name, json.dumps(options), *paths],
                       env=self.env, check=True)

    def listing(self):
        return sorted(os.listdir(self.destination)) if os.path.exists(self.destination) else []

    def test_runonce_engines(self):
        """fwbackups-runonce makes a backup, starting without any settings"""
        for engine in ['tar', 'tar.gz', 'tar.bz2', 'copy', 'rsync']:
            with self.subTest(engine=engine):
                for folder in [self.destination, os.path.join(self.home, '.fwbackups')]:
                    shutil.rmtree(folder, ignore_errors=True)
                self.runOnce(OK, engine, self.source)
                [name] = self.listing()
                self.assertTrue(name.startswith('Backup-OneTime-'), name)
                path = os.path.join(self.destination, name)
                if engine not in ('copy', 'rsync'):
                    unpacked = tempfile.mkdtemp(dir=self.home)
                    subprocess.run(['tar', 'xf', path, '-C', unpacked], check=True)
                    path = unpacked
                with open(os.path.join(path, self.source.lstrip('/'), 'file')) as fh:
                    self.assertEqual(fh.read(), 'content')

    def test_runonce_options(self):
        """Every option of fwbackups-runonce ends up in the settings of the backup"""
        defaults = {'DestinationType': 'local', 'Engine': 'tar', 'Recursive': '0', 'BackupHidden': '0',
                    'PkgListsToFile': '0', 'DiskInfoToFile': '0', 'Sparse': '0', 'SingleFilesystem': '0',
                    'FollowLinks': '0', 'Incremental': '0', 'Nice': '0', 'Excludes': '', 'RemoteHost': '',
                    'RemoteUsername': '', 'RemotePassword': '', 'RemotePort': ''}
        output = os.path.join(self.home, 'settings.json')
        # Only the first line counts, without its line ending but with its spaces
        passwordFile = os.path.join(self.home, 'password')
        with open(passwordFile, 'w', encoding='utf-8') as fh:
            fh.write(' pässword 1 \nsecond line\n')
        fromFile = base64.b64encode(' pässword 1 '.encode()).decode()
        fromEnvironment = base64.b64encode('pässword 2'.encode()).decode()
        for args, changes in [
                ([], {}),
                (['-r'], {'Recursive': '1'}),
                (['--recursive'], {'Recursive': '1'}),
                (['-i'], {'BackupHidden': '1'}),
                (['--hidden'], {'BackupHidden': '1'}),
                (['-p'], {'PkgListsToFile': '1'}),
                (['--packages2file'], {'PkgListsToFile': '1'}),
                (['-d'], {'DiskInfoToFile': '1'}),
                (['--diskinfo2file'], {'DiskInfoToFile': '1'}),
                (['-s'], {'Sparse': '1'}),
                (['--sparse'], {'Sparse': '1'}),
                (['-ris'], {'Recursive': '1', 'BackupHidden': '1', 'Sparse': '1'}),
                (['-e', 'rsync'], {'Engine': 'rsync'}),
                (['-e', 'copy'], {'Engine': 'rsync'}),
                (['--engine=tar.gz'], {'Engine': 'tar.gz'}),
                (['-n', '5'], {'Nice': '5'}),
                (['--nice=19'], {'Nice': '19'}),
                (['-x', '*.log', '--exclude=cache'], {'Excludes': '*.log\ncache'}),
                (['--destination-type=remote (ssh)', '--remote-host=127.0.0.1', '--remote-port=1',
                  '--remote-username=me', '--remote-password=secret'],
                 {'DestinationType': 'remote (ssh)', 'RemoteHost': '127.0.0.1', 'RemotePort': '1',
                  'RemoteUsername': 'me', 'RemotePassword': 'c2VjcmV0'}),
                (['--remote-password-file=' + passwordFile], {'RemotePassword': fromFile}),
                (['--remote-password-file=' + passwordFile, '--remote-password=secret'],
                 {'RemotePassword': 'c2VjcmV0'}),
                (['environment'], {'RemotePassword': fromEnvironment}),
                (['environment', '--remote-password-file=' + passwordFile], {'RemotePassword': fromFile}),
                (['environment', '--remote-password='], {'RemotePassword': ''})]:
            with self.subTest(args=args):
                env = self.env
                if args[:1] == ['environment']:
                    args = args[1:]
                    env = dict(env, FWBACKUPS_REMOTE_PASSWORD='pässword 2')
                _python, *command = self.command('fwbackups-runonce', '--destination-type=local', '--engine=tar', *args,
                                                 self.source, self.missing, self.destination)
                subprocess.run([sys.executable, '-c', SAVE_ONE_TIME_SETTINGS, output, *command], env=env, timeout=60,
                               stdout=subprocess.DEVNULL, check=True)
                with open(output) as fh:
                    paths, options = json.load(fh)
                self.assertEqual({option: str(value) for option, value in options.items()},
                                 {**defaults, 'Destination': self.destination, 'RemoteFolder': self.destination, **changes})
                self.assertEqual(paths, [self.missing, self.source])
                self.assertFalse(os.path.exists(os.path.join(self.home, '.fwbackups', 'fwbackups-OneTime.conf')))

    def test_password_warning(self):
        """A password on the command line gets a warning that names the private ways"""
        passwordFile = os.path.join(self.home, 'password')
        with open(passwordFile, 'w') as fh:
            fh.write('secret\n')
        warning = 'Warning: other users of this computer can see a password given with --remote-password.'
        for expected, args, variable in [
                (True, ['--remote-password=secret'], None),
                (True, ['--remote-password='], None),
                (False, ['--remote-password-file=' + passwordFile], None),
                (False, [], 'secret'),
                (False, [], None)]:
            with self.subTest(args=args, variable=variable):
                env = self.env if variable is None else dict(self.env, FWBACKUPS_REMOTE_PASSWORD=variable)
                command = self.command('fwbackups-runonce', '--destination-type=local', '--engine=tar', *args,
                                       self.source, self.destination)
                result = subprocess.run(command, env=env, text=True, timeout=60, check=False,
                                        stdin=subprocess.DEVNULL, capture_output=True)
                self.assertEqual(result.returncode, OK, result.stdout + result.stderr)
                self.assertEqual(warning in result.stderr, expected, result.stderr)
                self.assertNotIn(warning, result.stdout)
                self.assertNotIn('secret', result.stdout + result.stderr)
                if expected:
                    self.assertIn('--remote-password-file', result.stderr)
                    self.assertIn('FWBACKUPS_REMOTE_PASSWORD', result.stderr)
                shutil.rmtree(self.destination)

    def test_runonce_verbose(self):
        for args, expected in [([], False), (['-v'], True), (['--verbose'], True)]:
            with self.subTest(args=args):
                output = self.runOnce(OK, 'tar', *args, self.source)
                self.assertEqual(' :: DEBUG : ' in output, expected, output)
                shutil.rmtree(self.destination)

    def test_runonce_errors(self):
        self.runOnce(PARTIAL, 'tar', self.source, self.missing)
        [name] = self.listing()
        self.assertTrue(name.startswith('Partial-Backup-OneTime-'), name)
        self.destination = os.path.join(self.missing, 'destination')
        self.runOnce(FAILED, 'tar', self.source)

    def test_run_without_settings(self):
        """fwbackups-run reports the unknown set, and keeps the new folder private"""
        output = self.check(FAILED, 'fwbackups-run', 'docs')
        self.assertIn('docs.conf', output)
        self.assertIn('was not found', output)
        self.assertEqual(os.stat(os.path.join(self.home, '.fwbackups')).st_mode & 0o777, 0o700)

    def test_settings_folder_cannot_be_created(self):
        open(os.path.join(self.home, '.fwbackups'), 'w').close()
        self.assertIn('Error: ', self.check(FAILED, 'fwbackups-run', 'docs'))
        self.assertIn('Error: ', self.runOnce(FAILED, 'tar', self.source))

    def test_help_changes_nothing(self):
        for tool in ['fwbackups-run', 'fwbackups-runonce']:
            output = self.check(1, tool, '--help')
            self.assertIn('Usage: %s ' % tool, output)
            self.assertIn('-v, --verbose ', output)
            self.assertIn('Exit status:', output)
        self.assertIn('-f, --force ', self.check(1, 'fwbackups-run', '-h'))
        output = self.check(1, 'fwbackups-runonce', '-h', '--engine=tar')
        # Python 3.12 and older repeat the value: -e ENGINE, --engine ENGINE
        for option in ['--engine ENGINE', '--exclude PATTERN', '--remote-password-file FILE',
                       'FWBACKUPS_REMOTE_PASSWORD']:
            self.assertIn(option, output)
        self.assertFalse(os.path.exists(os.path.join(self.home, '.fwbackups')))

    def test_usage_errors(self):
        """Wrong usage says what is wrong, exits with 1 and changes nothing"""
        local, tar = '--destination-type=local', '--engine=tar'
        for message, tool, *args in [
                ('unrecognized arguments: --unknown', 'fwbackups-run', '--unknown', 'docs'),
                ('Requires at least one set name', 'fwbackups-run', '--silent'),
                ('unrecognized arguments: --unknown', 'fwbackups-runonce', '--unknown', self.source, self.destination),
                ('No such engine `zip\'', 'fwbackups-runonce', local, '--engine=zip', self.source, self.destination),
                ('Nice value must be', 'fwbackups-runonce', local, tar, '--nice=20', self.source, self.destination),
                ('Nice value must be', 'fwbackups-runonce', local, tar, '--nice=low', self.source, self.destination),
                ('expected one argument', 'fwbackups-runonce', local, self.source, self.destination, '--engine'),
                ('Could not read the password file', 'fwbackups-runonce', local, tar,
                 '--remote-password-file=' + self.missing, self.source, self.destination),
                ('Requires at least one path', 'fwbackups-runonce', local, tar, self.destination)]:
            with self.subTest(tool=tool, args=args):
                output = self.check(FAILED, tool, *args)
                self.assertIn('Error: ', output)
                self.assertIn(message, output)
                self.assertIn('Run with --help for usage information.', output)
        self.assertFalse(os.path.exists(os.path.join(self.home, '.fwbackups')))
        for message, option in [('Destination type was not specified', tar), ('An engine was not specified', local)]:
            self.assertIn(message, self.check(FAILED, 'fwbackups-runonce', option, self.source, self.destination))
        self.assertEqual(self.listing(), [])

    def test_installed_commands(self):
        """The commands that an installation creates start functions that exist,
        and the files in bin/ start the same ones"""
        with open(os.path.join(ROOT, 'pyproject.toml'), 'rb') as fh:
            project = tomllib.load(fh)['project']
        commands = {**project['scripts'], **project['gui-scripts']}
        self.assertEqual(sorted(commands), ['fwbackups', 'fwbackups-run', 'fwbackups-runonce'])
        for command, target in commands.items():
            with self.subTest(command=command):
                module, function = target.split(':')
                # Not imported here: fwbackups.__main__ needs GTK
                with open(os.path.join(ROOT, *module.split('.')) + '.py') as fh:
                    self.assertIn('\ndef %s(' % function, fh.read())
                with open(os.path.join(ROOT, 'bin', command + '.py')) as fh:
                    source = fh.read()
                self.assertTrue(source.rstrip().endswith('%s()' % function), command)
                self.assertIn(module.split('.')[-1], source)

    def test_option_forms(self):
        """Short options can be combined, long ones shortened, and options can come
        after the other arguments"""
        self.saveSet('docs', self.source)
        output = self.check(OK, 'fwbackups-run', '-vf', 'docs')
        self.assertIn(' :: DEBUG : ', output)
        shutil.rmtree(self.destination)
        self.assertNotIn(' :: ', self.check(OK, 'fwbackups-run', 'docs', '-lv'))
        self.assertEqual(len(self.listing()), 1)
        shutil.rmtree(self.destination)
        output = self.check(OK, 'fwbackups-runonce', self.source, self.destination, '-rve', 'tar.gz',
                            '--dest=local', '-x', '*.tmp', '-x*.log', '--exclude=*.bak', '--nice', '5')
        self.assertIn(' :: DEBUG : ', output)
        [name] = self.listing()
        self.assertTrue(name.endswith('.tar.gz'), name)
        # Everything after -- is a path, even if it looks like an option
        self.assertIn('Requires at least one set name', self.check(FAILED, 'fwbackups-run', '-l', '--'))
        self.assertIn("'-v.conf' was not found", self.check(FAILED, 'fwbackups-run', '--', '-v').replace(
            os.path.join(self.home, '.fwbackups', 'Sets') + os.sep, ''))

    def test_run_status(self):
        """The worst result counts, and every set gets its turn"""
        self.saveSet('good', self.source)
        self.saveSet('partial', self.source, self.missing)
        self.saveSet('empty')
        self.saveSet('disabled', self.source, Enabled=0)
        with open(os.path.join(self.home, '.fwbackups', 'Sets', 'damaged.conf'), 'w') as fh:
            fh.write('[General]\nVersion = 1\n')
        for status, names, expected in [
                (OK, ['good'], ['Backup-good']),
                (OK, ['disabled'], []),
                (FAILED, ['empty'], []),
                (PARTIAL, ['partial', 'good'], ['Backup-good', 'Partial-Backup-partial']),
                (FAILED, ['unknown', 'partial', 'good'], ['Backup-good', 'Partial-Backup-partial'])]:
            with self.subTest(names=names):
                shutil.rmtree(self.destination, ignore_errors=True)
                self.check(status, 'fwbackups-run', *names)
                self.assertEqual([name.rsplit('-', 4)[0] for name in self.listing()], expected)
        # Prints a traceback, also with --silent, but must not stop there
        shutil.rmtree(self.destination)
        result = subprocess.run(self.command('fwbackups-run', '--silent', 'damaged', 'good'), env=self.env,
                                text=True, timeout=60, stdout=subprocess.PIPE, check=False)
        self.assertEqual(result.returncode, FAILED)
        self.assertIn('Traceback', result.stdout)
        self.assertNotIn('Starting automatic backup', result.stdout)
        self.assertEqual(len(self.listing()), 1)

    def test_damaged_preferences_do_not_stop_backups(self):
        self.saveSet('docs', self.source)
        path = os.path.join(self.home, '.fwbackups', 'fwbackups-prefs.conf')
        for damaged in ('garbage\n', '[General]\nType = Prefer'):
            for run in (lambda: self.check(OK, 'fwbackups-run', 'docs'), lambda: self.runOnce(OK, 'tar', self.source)):
                with self.subTest(damaged=damaged):
                    shutil.rmtree(self.destination, ignore_errors=True)
                    with open(path, 'w') as fh:
                        fh.write(damaged)
                    output = run()
                    self.assertEqual(len(self.listing()), 1)
                    self.assertEqual(output.count('The preferences could not be read'), 1, output)
                    with open(path) as fh:  # the window asks about it
                        self.assertEqual(fh.read(), damaged)

    def test_partial_updated_in_place(self):
        """An incremental backup that is still partial may keep its name"""
        self.saveSet('docs', self.source, self.missing, Engine='rsync', Incremental=1)
        os.mkdir(self.destination)
        if time.localtime().tm_sec > 45:  # both runs must be in the same minute
            time.sleep(61 - time.localtime().tm_sec)
        for _ in range(2):
            self.check(PARTIAL, 'fwbackups-run', 'docs')
            self.assertEqual(len(self.listing()), 1)

    def test_cancelled(self):
        """Being told to stop isn't a success"""
        started = os.path.join(self.home, 'started')
        self.saveSet('docs', self.source, CommandBefore='touch "%s"; sleep 2' % started)
        for number in [signal.SIGINT, signal.SIGTERM]:
            with self.subTest(signal=number):
                process = subprocess.Popen(self.command('fwbackups-run', '-l', 'docs'), env=self.env,
                                           stdout=subprocess.DEVNULL)
                deadline = time.time() + 20
                while not os.path.exists(started):
                    self.assertLess(time.time(), deadline, 'The backup did not start')
                    time.sleep(0.05)
                process.send_signal(number)
                self.assertEqual(process.wait(20), FAILED)
                self.assertEqual(self.listing(), [])
                os.remove(started)

    def test_terminated(self):
        """After being terminated, fwbackups-run leaves out the remaining sets"""
        started = os.path.join(self.home, 'started')
        self.saveSet('docs', self.source, CommandBefore='touch "%s"; sleep 2' % started)
        self.saveSet('good', self.source)
        for number, expected in [(signal.SIGINT, 1), (signal.SIGTERM, 0)]:
            with self.subTest(signal=number):
                process = subprocess.Popen(self.command('fwbackups-run', '-l', 'docs', 'good'), env=self.env,
                                           stdout=subprocess.DEVNULL)
                deadline = time.time() + 20
                while not os.path.exists(started):
                    self.assertLess(time.time(), deadline, 'The backup did not start')
                    time.sleep(0.05)
                process.send_signal(number)
                self.assertEqual(process.wait(20), FAILED)
                self.assertEqual(len(self.listing()), expected)
                shutil.rmtree(self.destination, ignore_errors=True)
                os.remove(started)
