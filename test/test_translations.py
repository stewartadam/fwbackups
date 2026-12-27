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
Tests fwbackups in German, with the test cases in translation_cases.py.
"""
import os
import shutil
import subprocess
import sys


def test_translations():
    cases = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'translation_cases.py')
    command = [sys.executable, cases, '--verbose']
    env = dict(os.environ)
    if shutil.which('xvfb-run'):
        command = ['xvfb-run', '-a', *command]
        env.update(GDK_BACKEND='x11', GSK_RENDERER='cairo', GTK_A11Y='none', DBUS_SESSION_BUS_ADDRESS='disabled:')
    result = subprocess.run(command, env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, check=False)
    assert result.returncode == 0, result.stdout
