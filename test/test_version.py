#!/usr/bin/python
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
Tests that everything that states the version agrees with fwbackups.__version__.
"""
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ElementTree

import fwbackups
from fwbackups import config
from fwbackups import const as constants

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def readText(path):
    with open(path, encoding='utf-8') as fh:
        return fh.read()


def test_version_is_semantic():
    assert re.fullmatch(r'\d+\.\d+\.\d+(-(alpha|beta|rc)\.\d+)?', fwbackups.__version__)


def test_meson_reads_the_same_version():
    script = os.path.join(ROOT, 'scripts', 'get_version.py')
    version = subprocess.run([sys.executable, script], check=True, stdout=subprocess.PIPE, text=True).stdout
    assert version.strip() == fwbackups.__version__


def test_newest_release_in_the_metainfo():
    metainfo = ElementTree.parse(os.path.join(ROOT, 'data', 'com.diffingo.fwbackups.metainfo.xml.in'))
    # AppStream sorts 1.0.0-rc.1 after 1.0.0, so pre-releases are written as 1.0.0~rc.1 there
    assert metainfo.find('releases/release').get('version') == fwbackups.__version__.replace('-', '~')


def test_settings_of_1_43_8_keep_their_values(tmp_path):
    # fwbackups 1.43.8 wrote 1.43.8-rc4 in its settings
    setPath = str(tmp_path / 'docs.conf')
    for path, load in ((setPath, lambda: config.BackupSetConf(setPath, create=True).getOptions()),
                       (constants.PREFSLOC, lambda: config.PrefsConf(create=True).getPreferences())):
        values = load()
        current = readText(path)
        line = f'Version = {fwbackups.__version__}\n'
        assert line in current
        with open(path, 'w', encoding='utf-8') as fh:
            fh.write(current.replace(line, 'Version = 1.43.8-rc4\n'))
        assert load() == values
        assert line in readText(path)
