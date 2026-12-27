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
import os
import shutil
import subprocess
import sys
import tempfile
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
    'gzip: fast, lightweight': 'gzip: schnell, leicht',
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

# Stands in for the folder that is only there when fwbackups is installed
from fwbackups import const as constants

constants.LOCALEDIR = LOCALEDIR

from fwbackups import config, fwlogger, widgets
from fwbackups.i18n import _
from fwbackups.operations import backup
from fwbackups.ui import loader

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

    @unittest.skipUnless(shutil.which('xvfb-run'), 'needs an isolated display')
    def test_form_choices(self):
        from gi.repository import Adw

        from fwbackups.ui.destination_form import DestinationForm
        from fwbackups.ui.options_form import OptionsForm

        Adw.init()
        destination = DestinationForm()
        self.assertEqual(destination.typeCombobox.get_selected_item().get_string(), 'Lokaler Ordner')
        self.assertEqual(destination.getType(), config.DestinationType.LOCAL)
        destination.typeCombobox.set_selected(1)
        self.assertEqual(destination.getType(), config.DestinationType.REMOTE)
        options = OptionsForm()
        options.compressCheck.set_active(True)
        self.assertEqual(options.compressCombo.get_selected_item().get_string(), 'gzip: schnell, leicht')
        for engine in config.Engine:
            options.showOptions(config.BackupOptions(engine=engine))
            self.assertEqual(options.getOptions()['engine'], engine)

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
        options = config.BackupOptions(destination=SCRATCH, pkgListsToFile=False)
        operation = backup.OneTimeBackupOperation(config.OneTimeSettings([SCRATCH], options))
        self.assertRegex(os.path.basename(operation.dest), r'^Backup-OneTime-\d{4}-')
        with mock.patch('fwbackups.diskinfo.save', return_value=([], [], True)):
            operation.createDiskInfo()
        self.addCleanup(operation.deleteListFiles, [])
        self.assertEqual(os.path.basename(operation.listsPath), 'Disk and Package Information (fwbackups)')

    def test_log_severity(self):
        logger = fwlogger.getLogger()
        logger.error('message')
        with open(constants.LOGLOC, encoding='UTF-8') as fh:
            line = fh.read().splitlines()[-1]
        self.assertRegex(line, ' :: ERROR : message$')
        # The log viewer colors each line by its severity
        console = mock.MagicMock()
        widgets.TextViewConsole.write_log_line(console, line)
        console.write_line.assert_called_once_with(line + os.linesep, console.style_err)


if __name__ == '__main__':
    unittest.main()
