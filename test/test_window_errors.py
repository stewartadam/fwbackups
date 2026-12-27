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
Tests how the window's code handles errors that are its to handle, and that it
doesn't hide others.

Needs GTK 4 and libadwaita, but no display: the window's widgets are stand-ins.
"""
import os
import tempfile
import unittest
from unittest import mock

from fwbackups import ui
from fwbackups.ui.sets_page import SetsPage


class SelectionTests(unittest.TestCase):
    def test_editing_without_a_selection_warns(self):
        app = mock.MagicMock()
        app.ui.main2Iconview.get_model.return_value.get_selected_item.return_value = None
        SetsPage(app).on_main2EditSetButton_clicked(None)
        app.displayWarning.assert_called_once()
        app.setConfigurationWindow.editSet.assert_not_called()

    def test_editing_does_not_blame_the_selection_for_other_errors(self):
        app = mock.MagicMock()
        app.ui.main2Iconview.get_model.side_effect = TypeError
        with self.assertRaises(TypeError):
            SetsPage(app).on_main2EditSetButton_clicked(None)
        app.displayWarning.assert_not_called()

    def test_failing_to_remove_the_schedule_names_the_set(self):
        app = mock.MagicMock()
        app.ui.main2Iconview.get_model.return_value.get_selected_item.return_value.get_string.return_value = 'docs'
        app.displayConfirm.side_effect = lambda *args, onYes: onYes()
        app.regenerateCrontab.side_effect = OSError('disk full')
        page = SetsPage(app)
        with mock.patch.object(page, 'refresh'), mock.patch('os.remove'):
            page.on_main2RemoveSetButton_clicked(None)
        self.assertEqual(app.displayError.call_args.args[1],
                         "Could not remove the automated backup schedule for set 'docs'")

    def test_set_actions_need_a_selection(self):
        for selected in (None, mock.Mock()):
            with self.subTest(selected=selected):
                app = mock.MagicMock()
                app.ui.main2Iconview.get_model.return_value.get_selected_item.return_value = selected
                SetsPage(app).updateSelectionActions()
                app.lookup_action.return_value.set_enabled.assert_called_with(bool(selected))


class SystemCrontabTests(unittest.TestCase):
    """Entries of fwbackups 1.42.x are only removed if there is a backup"""

    TEXT = '1 2 * * * root backup\n3 4 * * * root fwbackups-run set\n'

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = os.path.join(folder.name, 'crontab')
        with open(self.path, 'w') as fh:
            fh.write(self.TEXT)
        patcher = mock.patch.object(ui, 'SYSTEM_CRONTAB', self.path)
        patcher.start()
        self.addCleanup(patcher.stop)

    def read(self, path):
        with open(path) as fh:
            return fh.read()

    def test_removes_old_entries_and_keeps_a_backup(self):
        ui.fwbackupsApp._cleanSystemCrontab(mock.MagicMock(), self.TEXT)
        self.assertEqual(self.read(self.path), '1 2 * * * root backup\n\n')
        self.assertEqual(self.read(self.path + '.fwbk'), self.TEXT)

    def test_changes_nothing_without_a_backup(self):
        for error in (OSError(28, 'No space left on device'), ValueError('unexpected')):
            with self.subTest(type=type(error).__name__):
                app = mock.MagicMock()
                with mock.patch.object(ui.filecopy, 'copy', side_effect=error):
                    ui.fwbackupsApp._cleanSystemCrontab(app, self.TEXT)
                self.assertEqual(self.read(self.path), self.TEXT)
                app.displayInfo.assert_called_once()

    def test_restores_the_backup_if_writing_fails(self):
        for error in (OSError(28, 'No space left on device'), ValueError('unexpected')):
            with self.subTest(type=type(error).__name__):
                def cutOff(path, mode, error=error):
                    """Empties the file, then fails when it is written to"""
                    os.truncate(path, 0)
                    fh = mock.MagicMock()
                    fh.__enter__.return_value.write.side_effect = error
                    fh.__exit__.return_value = False
                    return fh

                app = mock.MagicMock()
                with mock.patch.object(ui, 'open', cutOff, create=True):
                    ui.fwbackupsApp._cleanSystemCrontab(app, self.TEXT)
                self.assertEqual(self.read(self.path), self.TEXT)
                app.displayInfo.assert_called_once()


if __name__ == '__main__':
    unittest.main()
