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
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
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
        for engine in ['tar', 'tar.gz', 'tar.bz2', 'rsync']:
            with self.subTest(engine=engine):
                for folder in [self.destination, os.path.join(self.home, '.fwbackups')]:
                    shutil.rmtree(folder, ignore_errors=True)
                self.runOnce(OK, engine, self.source)
                [name] = self.listing()
                self.assertTrue(name.startswith('Backup-OneTime-'), name)
                path = os.path.join(self.destination, name)
                if engine != 'rsync':
                    unpacked = tempfile.mkdtemp(dir=self.home)
                    subprocess.run(['tar', 'xf', path, '-C', unpacked], check=True)
                    path = unpacked
                with open(os.path.join(path, self.source.lstrip('/'), 'file')) as fh:
                    self.assertEqual(fh.read(), 'content')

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
            self.assertIn('Exit status:', self.check(1, tool, '--help'))
        self.assertFalse(os.path.exists(os.path.join(self.home, '.fwbackups')))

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
