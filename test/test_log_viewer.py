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
Tests that the log viewer shows new messages when the log file changes.

Needs GTK 4, but no display: the text view is a stand-in with a real buffer and a
real scroll position.
"""
import os
import subprocess
import sys
import time
from unittest import mock

import gi
import pytest

from fwbackups import const as constants
from fwbackups import fwlogger, widgets
from fwbackups.ui.log_page import LogPage

gi.require_version('Gtk', '4.0')
from gi.repository import GLib, Gtk


def line(text):
    return 'Dec 26 08:00:00 :: INFO : %s\n' % text


def write(text, mode='a'):
    with open(constants.LOGLOC, mode, encoding='UTF-8') as fh:
        fh.write(text)


@pytest.fixture
def reader(tmp_path):
    path = tmp_path / 'log.txt'
    path.write_text('one\ntwo\n')
    reader = fwlogger.LogReader(path)
    assert reader.read() == ['one', 'two']
    return reader


@pytest.fixture
def console():
    write(line('old'), 'w')
    view = mock.Mock()
    view.get_buffer.return_value = Gtk.TextBuffer()
    view.get_vadjustment.return_value = Gtk.Adjustment(value=900, upper=1000, page_size=100)
    console = widgets.TextViewConsole(view)
    yield console
    console.monitor.cancel()


def shown(console):
    return console.buffer.get_text(*console.buffer.get_bounds(), True)


def waitFor(condition):
    """Runs the main loop until the condition is met"""
    deadline = time.monotonic() + 20
    while not condition():
        assert time.monotonic() < deadline, 'timed out'
        GLib.MainContext.default().iteration(False)
        time.sleep(0.01)


def test_reads_only_new_lines(reader):
    assert reader.read() == []
    with open(reader.path, 'a') as fh:
        fh.write('three\nfour\n')
    assert reader.read() == ['three', 'four']
    assert reader.read() == []


def test_waits_for_the_rest_of_a_line(reader):
    with open(reader.path, 'ab') as fh:
        fh.write(b'caf\xc3')
        fh.flush()
        assert reader.read() == []
        fh.write(b'\xa9\n')
    assert reader.read() == ['caf\xe9']


def test_unreadable_characters_are_replaced(reader):
    with open(reader.path, 'ab') as fh:
        fh.write(b'bad \xff\n')
    assert reader.read() == ['bad \ufffd']


@pytest.mark.parametrize('content', ['', 'new\n', 'longer than what was there before\nmore\n'])
def test_notices_a_cleared_file(reader, content):
    with open(reader.path, 'w') as fh:
        fh.write(content)
    assert reader.read() is None


def test_notices_a_replaced_or_removed_file(reader):
    os.remove(reader.path)
    assert reader.read() is None
    with open(reader.path, 'w') as fh:
        fh.write('other\nlines\n')
    assert reader.read() is None


def test_shows_messages_of_another_process(console):
    code = 'import sys; open(sys.argv[1], "a").write(sys.argv[2])'
    subprocess.run([sys.executable, '-c', code, str(constants.LOGLOC), line('scheduled')], check=True)
    waitFor(lambda: 'scheduled' in shown(console))
    assert shown(console).count('old') == 1


def test_shows_a_file_that_was_replaced(console):
    os.rename(constants.LOGLOC, str(constants.LOGLOC) + '.1')
    write(line('fresh'))
    waitFor(lambda: 'fresh' in shown(console))
    assert 'old' not in shown(console)


def test_own_messages_are_shown_once(console):
    page = LogPage(mock.Mock())
    page.logconsole = console
    logger = fwlogger.getLogger()

    handler = fwlogger.CallbackHandler(page.onLogMessage)
    logger.addHandler(handler)
    try:
        for i in range(3):
            logger.logmsg('INFO', 'mine %d.' % i)
    finally:
        logger.removeHandler(handler)
    waitFor(lambda: 'mine 2.' in shown(console))
    console.loadNewMessages()  # as when the file monitor reports the same change
    assert [shown(console).count('mine %d.' % i) for i in range(3)] == [1, 1, 1]


def test_clearing_starts_over(console):
    write('', 'w')
    console.clear()
    write(line('Log cleared'))
    console.loadNewMessages()
    assert 'old' not in shown(console)
    assert shown(console).count('Log cleared') == 1


def test_stays_at_the_end_unless_scrolled_up(console):
    position = console.adjustment
    position.set_upper(1500)  # as when messages are added
    assert position.get_value() == 1400
    position.set_value(700)
    position.set_upper(2000)
    assert position.get_value() == 700
    position.set_value(1900)  # back at the end
    position.set_upper(2500)
    assert position.get_value() == 2400


def test_refresh_goes_to_the_end(console):
    console.adjustment.set_value(300)
    console.clear()
    assert console.adjustment.get_value() == 900
    console.adjustment.set_upper(1500)
    assert console.adjustment.get_value() == 1400
