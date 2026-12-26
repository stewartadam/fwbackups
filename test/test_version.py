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
from xml.etree import ElementTree

import fwbackups
from fwbackups import config
from fwbackups import const as constants

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def readText(path):
    with open(path, encoding='utf-8') as fh:
        return fh.read()


def test_version_is_semantic():
    assert re.fullmatch(r'\d+\.\d+\.\d+(-(alpha|beta|rc)\.\d+)?', fwbackups.__version__)


def test_newest_release_in_the_metainfo():
    metainfo = ElementTree.parse(os.path.join(ROOT, 'data', 'com.diffingo.fwbackups.metainfo.xml.in'))
    # AppStream sorts 1.0.0-rc.1 after 1.0.0, so pre-releases are written as 1.0.0~rc.1 there
    assert metainfo.find('releases/release').get('version') == fwbackups.__version__.replace('-', '~')


def test_spec():
    # The spec follows Python's way of writing pre-releases, as the source archive does: 1.0.0~rc1
    version = re.sub(r'-(alpha|beta|rc)\.', lambda match: '~' + {'alpha': 'a', 'beta': 'b', 'rc': 'rc'}[match[1]], fwbackups.__version__)
    assert re.search(r'^Version: +(.+)$', readText(os.path.join(ROOT, 'fwbackups.spec')), re.MULTILINE)[1] == version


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
