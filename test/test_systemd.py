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
Tests scheduling with systemd timers.

Uses a stand-in for systemctl, so the real timers are left alone.
"""
import os
import shutil
import tempfile
import unittest
from unittest import mock

from fwbackups import systemd
from fwbackups.scheduling import Schedule

SCRATCH = tempfile.mkdtemp(prefix='fwbackups-test-')
SHIMS = os.path.join(SCRATCH, 'shims')
CALLS = os.path.join(SCRATCH, 'calls')
PROGRAM = os.path.join(SHIMS, 'fwbackups-run')

# Records how it was called. FAIL is a command that it fails for.
SYSTEMCTL = f'''#!/bin/sh
echo "$*" >> "{CALLS}"
if [ "$2" = "$FAIL" ]; then echo "Failed to connect to bus" >&2; exit 1; fi
'''
MIDNIGHT = Schedule.parse('0 0 * * *')
NOON = Schedule.parse('0 12 * * *')


def setUpModule():
    os.mkdir(SHIMS)
    for name, script in (('systemctl', SYSTEMCTL), ('fwbackups-run', '#!/bin/sh\n')):
        path = os.path.join(SHIMS, name)
        with open(path, 'w') as fh:
            fh.write(script)
        os.chmod(path, 0o755)


def tearDownModule():
    shutil.rmtree(SCRATCH, ignore_errors=True)


class UnitNameTests(unittest.TestCase):
    def test_other_characters_are_escaped(self):
        self.assertEqual(systemd.unit_stem('My set'), r'fwbackups-set-My\x20set')
        self.assertEqual(systemd.unit_stem('é@-'), r'fwbackups-set-\xc3\xa9\x40\x2d')

    def test_long_names_stay_short_and_different(self):
        first, second = systemd.unit_stem('é' * 100 + '1'), systemd.unit_stem('é' * 100 + '2')
        self.assertLessEqual(len(first), systemd.MAX_UNIT_STEM)
        self.assertNotEqual(first, second)


class SystemdTestCase(unittest.TestCase):
    def setUp(self):
        config = tempfile.mkdtemp(dir=SCRATCH)
        self.folder = os.path.join(config, 'systemd', 'user')
        self.setEnv(PATH=SHIMS + os.pathsep + os.environ['PATH'], XDG_CONFIG_HOME=config, FAIL='')
        self.calls()

    def setEnv(self, **variables):
        patcher = mock.patch.dict(os.environ, variables)
        patcher.start()
        self.addCleanup(patcher.stop)

    def calls(self):
        """Returns how systemctl was called since the last time"""
        if not os.path.exists(CALLS):
            return []
        with open(CALLS) as fh:
            calls = fh.read().splitlines()
        os.unlink(CALLS)
        return [call.removeprefix('--user ') for call in calls]

    def unit(self, name):
        with open(os.path.join(self.folder, name)) as fh:
            return fh.read().splitlines()


class AvailabilityTests(SystemdTestCase):
    def test_available_when_systemd_answers(self):
        self.assertTrue(systemd.is_available())

    def test_unavailable_when_systemd_does_not_answer(self):
        self.setEnv(FAIL='show')
        self.assertFalse(systemd.is_available())

    def test_unavailable_without_systemctl(self):
        self.setEnv(PATH=SCRATCH)
        self.assertFalse(systemd.is_available())


class ScheduleTests(SystemdTestCase):
    def test_new_set(self):
        systemd.schedule({'docs': MIDNIGHT})
        self.assertIn('OnCalendar=*-*-* 00:00:00', self.unit('fwbackups-set-docs.timer'))
        service = self.unit('fwbackups-set-docs.service')
        self.assertIn(f'ExecStart="{PROGRAM}" "-l" "docs"', service)
        self.assertIn(f'ConditionPathExists={PROGRAM}', service)
        self.assertEqual(self.calls(), ['daemon-reload', 'enable --now fwbackups-set-docs.timer'])

    def test_special_characters_in_the_name(self):
        systemd.schedule({'a "b" $c 100% \\d': MIDNIGHT})
        service = self.unit(systemd.unit_stem('a "b" $c 100% \\d') + '.service')
        self.assertIn(rf'ExecStart="{PROGRAM}" "-l" "a \"b\" $$c 100%% \\d"', service)
        self.assertIn(r'Description=Backup of the fwbackups set a "b" $c 100%% \d', service)

    def test_unchanged_timer_is_not_stopped(self):
        systemd.schedule({'docs': MIDNIGHT})
        self.calls()
        systemd.schedule({'docs': MIDNIGHT})
        self.assertEqual(self.calls(), ['daemon-reload', 'enable --now fwbackups-set-docs.timer'])

    def test_changed_timer_starts_over(self):
        systemd.schedule({'docs': MIDNIGHT})
        self.calls()
        systemd.schedule({'docs': NOON})
        self.assertIn('OnCalendar=*-*-* 12:00:00', self.unit('fwbackups-set-docs.timer'))
        self.assertEqual(self.calls()[:2], ['stop fwbackups-set-docs.timer',
                                            'clean --what=state fwbackups-set-docs.timer'])

    def test_removes_only_timers_of_missing_sets(self):
        systemd.schedule({'docs': MIDNIGHT, 'old': MIDNIGHT})
        own = os.path.join(self.folder, 'fwbackups-own.timer')
        with open(own, 'w'):
            pass
        self.calls()
        systemd.schedule({'docs': MIDNIGHT})
        self.assertEqual(sorted(os.listdir(self.folder)),
                         ['fwbackups-own.timer', 'fwbackups-set-docs.service', 'fwbackups-set-docs.timer'])
        self.assertIn('disable fwbackups-set-old.timer', self.calls())

    def test_nothing_to_do_without_sets(self):
        systemd.schedule({})
        self.assertEqual(self.calls(), [])
        self.assertFalse(os.path.exists(self.folder))

    def test_line_break_in_the_name_adds_no_setting(self):
        systemd.schedule({'a\nExecStart=b': MIDNIGHT})
        service = self.unit(systemd.unit_stem('a\nExecStart=b') + '.service')
        self.assertEqual([line for line in service if line.startswith('ExecStart=')],
                         [rf'ExecStart="{PROGRAM}" "-l" "a\x0aExecStart=b"'])

    def test_failure_is_reported_and_retried(self):
        self.setEnv(FAIL='enable')
        with self.assertRaisesRegex(systemd.SystemdError, 'Failed to connect to bus'):
            systemd.schedule({'docs': MIDNIGHT})
        self.setEnv(FAIL='')
        self.calls()
        systemd.schedule({'docs': MIDNIGHT})
        self.assertIn('enable --now fwbackups-set-docs.timer', self.calls())

    def test_works_without_the_clean_command(self):
        systemd.schedule({'docs': MIDNIGHT})
        self.setEnv(FAIL='clean')
        systemd.schedule({'docs': NOON})
        self.assertIn('OnCalendar=*-*-* 12:00:00', self.unit('fwbackups-set-docs.timer'))

    def test_program_not_installed(self):
        with mock.patch.object(systemd.shutil, 'which', return_value=None), \
                self.assertRaisesRegex(systemd.SystemdError, 'fwbackups-run'):
            systemd.schedule({'docs': MIDNIGHT})


class FlatpakTests(SystemdTestCase):
    def test_starts_the_flatpak(self):
        info = os.path.join(SCRATCH, 'flatpak-info')
        with open(info, 'w') as fh:
            fh.write('[Application]\nname=com.diffingo.fwbackups\n\n[Instance]\n'
                     'app-path=/var/lib/flatpak/app/com.diffingo.fwbackups/x86_64/stable/0123abcd/files\n')
        # Flatpak's own XDG_CONFIG_HOME is not the folder that systemd reads
        self.setEnv(HOST_XDG_CONFIG_HOME=os.environ['XDG_CONFIG_HOME'], XDG_CONFIG_HOME='/nonexistent')
        with mock.patch.object(systemd.constants, 'IS_FLATPAK', True), \
                mock.patch.object(systemd, 'FLATPAK_INFO', info), \
                mock.patch.object(systemd, '_systemctl'):
            systemd.schedule({'docs': MIDNIGHT})
        service = self.unit('fwbackups-set-docs.service')
        self.assertIn('ExecStart="flatpak" "run" "--command=fwbackups-run" "com.diffingo.fwbackups" "-l" "docs"', service)
        self.assertIn('ConditionPathExists=/var/lib/flatpak/app/com.diffingo.fwbackups/x86_64/stable/active', service)


if __name__ == "__main__":
    unittest.main()
