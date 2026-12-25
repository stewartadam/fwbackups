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
Tests that translations are loaded, and that they don't change anything that is
read back later, such as the names of backups.

test_translations.py runs this file in a process of its own, because fwbackups
reads the language on import and the other tests need it in English.

Needs msgfmt (from gettext) to compile a small German catalog, and localedef with
the locale sources (from locales on Debian and Ubuntu). Uses a temporary home folder,
so the fwbackups configuration and log are left alone.
"""
import io
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

# Everything below must happen before fwbackups is imported: it reads the home
# folder and loads the translations on import.
SCRATCH = tempfile.mkdtemp(prefix='fwbackups-test-')
os.environ['HOME'] = SCRATCH
os.makedirs(os.path.join(SCRATCH, '.fwbackups', 'Sets'))
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir)
sys.path.insert(0, ROOT)

# The C library only translates in a real language's locale. German may not be
# installed, so build it in the temporary folder.
LOCALES = os.path.join(SCRATCH, 'locales')
os.mkdir(LOCALES)
subprocess.run(['localedef', '-i', 'de_DE', '-f', 'UTF-8', os.path.join(LOCALES, 'de_DE.UTF-8')], check=True)
os.environ['LOCPATH'] = LOCALES
os.environ['LC_ALL'] = 'de_DE.UTF-8'
os.environ['LANGUAGE'] = 'de'

CATALOG = {
    'Idle': 'Untätig',
    'Local folder': 'Lokaler Ordner',
    'Backup': 'Sicherung',
    'OneTime': 'Einmalig',
    'ERROR': 'FEHLER',
    'Disk Information': 'Laufwerksinformationen',
}
LOCALEDIR = os.path.join(SCRATCH, 'locale')
MESSAGES = os.path.join(LOCALEDIR, 'de', 'LC_MESSAGES')
os.makedirs(MESSAGES)
PO = 'msgid ""\nmsgstr "Content-Type: text/plain; charset=UTF-8\\n"\n'
for msgid, msgstr in CATALOG.items():
    PO += f'\nmsgid "{msgid}"\nmsgstr "{msgstr}"\n'
subprocess.run(['msgfmt', '-o', os.path.join(MESSAGES, 'fwbackups.mo'), '-'],
               input=PO.encode('utf-8'), check=True)

# Stands in for the module that meson generates when it installs fwbackups
sys.modules['fwbackups.localedir'] = types.SimpleNamespace(LOCALEDIR=LOCALEDIR)

from fwbackups import config  # noqa: E402
from fwbackups import const as constants  # noqa: E402
from fwbackups import fwlogger  # noqa: E402
from fwbackups import widgets  # noqa: E402
from fwbackups.i18n import _  # noqa: E402
from fwbackups.operations import backup  # noqa: E402
from fwbackups.ui import loader  # noqa: E402

UI = '''<interface>
  <object class="GtkStringList" id="types">
    <items><item translatable="yes">Local folder</item></items>
  </object>
</interface>
'''


def tearDownModule():
    shutil.rmtree(SCRATCH, ignore_errors=True)


class LoadingTestCase(unittest.TestCase):
    def test_python_strings(self):
        self.assertEqual(_('Idle'), 'Untätig')

    def test_untranslated_strings_stay_as_they_are(self):
        self.assertEqual(_('Not in the catalog'), 'Not in the catalog')

    def test_ui_files(self):
        path = os.path.join(SCRATCH, 'test.ui')
        with open(path, 'w') as fh:
            fh.write(UI)
        ui = loader.UILoader([path], self)
        self.assertEqual(ui._builder.get_object('types').get_string(0), 'Lokaler Ordner')


class FixedNamesTestCase(unittest.TestCase):
    """The catalog translates these strings, but they must not change"""

    def test_existing_backups_are_found(self):
        names = ['Backup-docs-2026-01-01_10-00.tar', 'Partial-Backup-docs-2026-01-02_10-00']
        found = [name for (name, *rest) in backup.listBackups(names, 'docs')]
        self.assertCountEqual(found, names)

    def test_names_of_new_files(self):
        options = {'BackupHidden': 1, 'Destination': SCRATCH, 'DestinationType': 'local',
                   'DiskInfoToFile': 0, 'Engine': 'tar', 'Excludes': '', 'FollowLinks': 0, 'Incremental': 0,
                   'Nice': 0, 'PkgListsToFile': 0, 'Recursive': 1, 'RemoteFolder': '', 'RemoteHost': '',
                   'RemotePassword': '', 'RemotePort': 22, 'RemoteUsername': '', 'Sparse': 0, 'SingleFilesystem': 0}
        config.OneTimeConf(constants.ONETIMELOC, True).save([SCRATCH], options)
        operation = backup.OneTimeBackupOperation(constants.ONETIMELOC)
        self.assertRegex(os.path.basename(operation.dest), r'^Backup-OneTime-\d{4}-')
        with mock.patch('fwbackups.execute', return_value=(0, None, io.StringIO())):
            path = operation.createDiskInfo()
        self.addCleanup(os.remove, path)
        self.assertRegex(os.path.basename(path), '^Disk Information - tmp')

    def test_log_severity(self):
        logger = fwlogger.getLogger()
        logger.logmsg('ERROR', 'message')
        with open(constants.LOGLOC, encoding='UTF-8') as fh:
            line = fh.read().splitlines()[-1]
        self.assertRegex(line, ' :: ERROR : message$')
        # The log viewer colors each line by its severity
        console = mock.MagicMock()
        widgets.TextViewConsole.write_log_line(console, line)
        console.write_line.assert_called_once_with(line + os.linesep, console.style_err)


if __name__ == '__main__':
    unittest.main()
