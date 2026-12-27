"""Accessibility names for custom controls and the data-entry widgets.

GTK supplies names for most ordinary buttons and check buttons. Text entries,
selection widgets and icon-only/composite controls need additional metadata.
The static checks require meaningful metadata even on systems without a display;
the second test loads the actual UI using GTK's test accessibility backend.
"""
import os
import pathlib
import shutil
import subprocess
import sys
from xml.etree import ElementTree

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
GTK_DIR = ROOT / 'fwbackups/ui/gtk'
TYPES = {
    'GtkEntry', 'GtkPasswordEntry', 'GtkSpinButton', 'GtkScale',
    'GtkComboBox', 'GtkComboBoxText', 'GtkDropDown', 'GtkTextView',
    'GtkColumnView', 'GtkGridView', 'GtkProgressBar',
}
CUSTOM_BUTTONS = {
    'OverviewRadioTool': 'Overview',
    'BackupSetsRadioTool': 'Backup Sets',
    'OneTimeRadioTool': 'One-Time Backup',
    'LogViewRadioTool': 'Log Viewer',
    'main2CancelBackupButton': 'Cancel backup',
    'main3CancelBackupButton': 'Cancel backup',
    'preferencesResetDontShowMeButton': 'Reset “Don’t show me again” messages',
}


def test_control_names():
    """Every data-entry and data-view control has a name or associated label."""
    found_buttons = set()
    for path in sorted(GTK_DIR.glob('*.ui')):
        objects = list(ElementTree.parse(path).iter('object'))
        by_id = {obj.get('id'): obj for obj in objects if obj.get('id')}
        for obj in objects:
            name = obj.get('id')
            if obj.get('class') not in TYPES and name not in CUSTOM_BUTTONS:
                continue
            label = obj.find('accessibility/property[@name="label"]')
            relation = obj.find('accessibility/relation[@name="labelled-by"]')
            assert label is not None or relation is not None, (path.name, name)
            if label is not None:
                assert label.text and label.text.strip(), (path.name, name)
                assert label.get('translatable') == 'yes', (path.name, name)
            if relation is not None:
                target = by_id[relation.text]
                assert target.find('property[@name="label"]') is not None, (path.name, name)
            if name in CUSTOM_BUTTONS:
                assert label is not None and label.text == CUSTOM_BUTTONS[name], (path.name, name)
                found_buttons.add(name)
    assert found_buttons == CUSTOM_BUTTONS.keys()


# Use a fresh process: the GTK backend and session must be chosen before the
# first Gtk widget is created. Register the app so GtkBuilder loads its real
# windows and templates, without activating the app or changing any crontab.
GTK_CHECK = """
import gi

gi.require_version('Gtk', '4.0')
from gi.repository import Gtk
from fwbackups.ui import fwbackupsApp

app = fwbackupsApp()
assert app.register(None)
for name in (
    'OverviewRadioTool', 'BackupSetsRadioTool', 'OneTimeRadioTool', 'LogViewRadioTool',
    'main2CancelBackupButton', 'main3CancelBackupButton', 'preferencesResetDontShowMeButton',
    'main2Iconview', 'backupset1PathsTreeview', 'ExportTreeview',
):
    widget = getattr(app.ui, name)
    assert Gtk.test_accessible_has_property(widget, Gtk.AccessibleProperty.LABEL), name
for name in (
    'backupset1NameEntry', 'ManualMinuteEntry', 'ManualHourEntry', 'ManualDaysOfMonthEntry',
    'ManualMonthEntry', 'ManualDaysOfWeekEntry', 'restore1SourceTypeCombobox',
    'restore1DestinationEntry', 'preferencesCustomizeTempDirEntry',
):
    widget = getattr(app.ui, name)
    assert Gtk.test_accessible_has_relation(widget, Gtk.AccessibleRelation.LABELLED_BY), name
# On main, forms are shared templates; in the maintenance branch they remain
# inline widgets. Exercise the corresponding real GTK objects on either branch.
if hasattr(app.ui, 'backupset2Destination'):
    destination = app.ui.backupset2Destination
    fields = (destination.localFolderEntry, destination.server.hostEntry,
              destination.server.folderEntry)
else:
    fields = (app.ui.backupset2LocalFolderEntry, app.ui.backupset2HostEntry,
              app.ui.backupset2RemoteFolderEntry)
for widget in fields:
    assert Gtk.test_accessible_has_relation(widget, Gtk.AccessibleRelation.LABELLED_BY), widget
print('accessibility checks passed', flush=True)
"""


@pytest.mark.skipif(not shutil.which('xvfb-run') and 'CI' not in os.environ, reason='xvfb-run is not installed')
def test_loaded_gtk_accessibility():
    env = dict(os.environ, GTK_A11Y='test', GDK_BACKEND='x11', GSK_RENDERER='cairo',
               DBUS_SESSION_BUS_ADDRESS='disabled:', LANG='C.UTF-8', LANGUAGE='')
    result = subprocess.run(['xvfb-run', '-a', sys.executable, '-c', GTK_CHECK],
                            cwd=ROOT, env=env, capture_output=True, text=True, timeout=60, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'accessibility checks passed' in result.stdout, result.stdout + result.stderr
