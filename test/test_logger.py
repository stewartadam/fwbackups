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
Tests the lines that the logger writes to the log file and prints. The log viewer
reads the severity from them, and users' own scripts may too.
"""
import logging
import re

import pytest

from fwbackups import const as constants
from fwbackups import fwlogger

LINE = r'[A-Z]\w\w \d\d \d\d:\d\d:\d\d :: %s : %s\n'


@pytest.fixture
def logger():
    logger = fwlogger.getLogger()
    logger.setLevel(logging.DEBUG)
    yield logger
    fwlogger.setPrintToo(False)
    logger.setLevel(logging.DEBUG)


@pytest.fixture
def logged(logger):
    """Returns what was added to the log file"""
    logger.info('start')
    with open(constants.LOGLOC, encoding='UTF-8') as fh:
        fh.read()
        yield fh.read


@pytest.mark.parametrize('severity', ['DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL'])
def test_line_format(logger, logged, severity):
    getattr(logger, severity.lower())('caf\xe9 100% %s\nsecond line')
    assert re.fullmatch(LINE % (severity, 'caf\xe9 100% %s\nsecond line'), logged())


def test_severities_below_the_level_are_left_out(logger, logged):
    logger.setLevel(logging.INFO)
    logger.debug('hidden')
    assert logged() == ''


def test_each_message_is_written_once(logger, logged):
    assert fwlogger.getLogger() is logger
    logger.info('message')
    assert logged().count('message') == 1


def test_prints_the_same_line(logger, logged, capsys):
    logger.info('only in the file')
    assert fwlogger.setPrintToo(True) is False
    logged()
    logger.info('message')
    assert capsys.readouterr().out == logged() != ''
    assert fwlogger.setPrintToo(True) is True
    logger.info('again')
    assert capsys.readouterr().out.count('again') == 1
    assert fwlogger.setPrintToo(False) is True
    logger.info('only in the file')
    assert capsys.readouterr().out == ''
