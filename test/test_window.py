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
Tests the real window with window_smoke.py: every signal handler named in the .ui
files exists, and sets, one-time backups and restores work from the window.

Needs an X server of its own (Xvfb), so it is skipped where that isn't installed.
"""
import glob
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))

# Stands in for cron, so that the real crontab is left alone
CRONTAB = '''#!/bin/sh
if [ "$1" = -l ]; then
  cat "$HOME/crontab" 2>/dev/null || true
else
  cat "$1" > "$HOME/crontab"
fi
'''


def read(path):
    with open(path) as fh:
        return fh.read()


# GitHub's runners have Xvfb, so there a missing one is an error instead of a skipped test
@unittest.skipUnless(shutil.which('xvfb-run') or 'CI' in os.environ, 'xvfb-run is not installed')
class WindowTests(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.scratch, ignore_errors=True)
        for name in ('home', 'bin', 'source', 'destination', 'restored'):
            os.mkdir(self.path(name))
        with open(self.path('source', 'letter.txt'), 'w') as fh:
            fh.write('hello')
        with open(self.path('bin', 'crontab'), 'w') as fh:
            fh.write(CRONTAB)
        # Without systemd, the window schedules with cron
        with open(self.path('bin', 'systemctl'), 'w') as fh:
            fh.write('#!/bin/sh\nexit 1\n')
        for name in ('crontab', 'systemctl'):
            os.chmod(self.path('bin', name), 0o755)

    def path(self, *names):
        return os.path.join(self.scratch, *names)

    def test_backup_and_restore(self):
        env = dict(os.environ,
                   HOME=self.path('home'),
                   TMPDIR=self.scratch,
                   PATH=self.path('bin') + os.pathsep + os.environ['PATH'],
                   PYTHONPATH=os.path.dirname(HERE),
                   LANG='C.UTF-8',
                   LANGUAGE='',
                   DBUS_SESSION_BUS_ADDRESS='disabled:',
                   GDK_BACKEND='x11',
                   GSK_RENDERER='cairo',
                   GTK_A11Y='none')
        result = subprocess.run(['xvfb-run', '-a', sys.executable, os.path.join(HERE, 'window_smoke.py'),
                                 self.path('source'), self.path('destination'), self.path('restored')],
                                check=False, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=120)
        self.assertIn('\nfinished\n', result.stdout, result.stdout)
        # A handler that is missing or fails is only printed: GTK ignores the exception
        self.assertNotIn('Traceback', result.stdout)
        self.assertNotIn('missing handler', result.stdout)
        self.assertEqual(result.returncode, 0, result.stdout)

        letter = self.path('source', 'letter.txt')
        for pattern in ('Backup-docs-*.tar', 'Backup-OneTime-*.tar.bz2'):
            archives = glob.glob(self.path('destination', pattern))
            self.assertEqual(len(archives), 1, archives)
            with tarfile.open(archives[0]) as archive:
                self.assertIn(letter.lstrip('/'), [name.lstrip('/') for name in archive.getnames()])
        self.assertEqual(read(self.path('restored', letter.lstrip('/'))), 'hello')
        self.assertIn("'docs'", read(self.path('home', 'crontab')))


if __name__ == '__main__':
    unittest.main()
