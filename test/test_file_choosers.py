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
Tests how the user is asked for files and folders.

Needs GTK 4, but no display: the chooser is a stand-in.
"""
import unittest
from unittest import mock

from fwbackups import widgets
from fwbackups.widgets import Gtk


class ChoosePathsTests(unittest.TestCase):
    def choose(self, response, *paths, **options):
        """Opens the chooser and answers it"""
        self.chosen, self.cancelled = mock.Mock(), mock.Mock()
        with mock.patch.object(Gtk.FileChooserNative, 'new') as new:
            widgets.choosePaths(None, 'Title', Gtk.FileChooserAction.OPEN, self.chosen,
                                onCancelled=self.cancelled, **options)
        dialog = new.return_value
        dialog.show.assert_called_once_with()
        # It returned without waiting for the answer
        self.chosen.assert_not_called()
        self.assertIn(dialog, widgets._openChoosers)
        dialog.get_files.return_value = [mock.Mock(**{'get_path.return_value': path}) for path in paths]
        [signal, onResponse] = dialog.connect.call_args.args
        self.assertEqual(signal, 'response')
        onResponse(dialog, response)
        dialog.destroy.assert_called_once_with()
        self.assertNotIn(dialog, widgets._openChoosers)
        return dialog

    def test_chosen(self):
        dialog = self.choose(Gtk.ResponseType.ACCEPT, '/a', '/b', multiple=True)
        dialog.set_select_multiple.assert_called_once_with(True)
        self.chosen.assert_called_once_with(['/a', '/b'])
        self.cancelled.assert_not_called()

    def test_cancelled(self):
        self.choose(Gtk.ResponseType.CANCEL)
        self.chosen.assert_not_called()
        self.cancelled.assert_called_once_with()

    def test_pattern(self):
        dialog = self.choose(Gtk.ResponseType.CANCEL, pattern=('*.conf', 'Configuration files'))
        self.assertEqual(dialog.add_filter.call_args.args[0].get_name(), 'Configuration files')


if __name__ == '__main__':
    unittest.main()
