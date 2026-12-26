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
Tests importing, exporting and duplicating sets
"""
import os
import shutil

import pytest

from fwbackups import config, sets
from fwbackups import const as constants

BEFORE_1_43 = """[paths]
path1 = /home
path2 = /srv
[prefs]
autotar = 1
autorpm = 0
tokeep = 4
autodiskinfo = 1
"""


@pytest.fixture(autouse=True)
def noSets():
    shutil.rmtree(constants.SETLOC)
    os.makedirs(constants.SETLOC)


def makeSet(path, **options):
    """Creates the configuration file of a set, and returns its text"""
    config.BackupSetConf(str(path), True).save(['/data'], config.SetOptions(**options), config.SetTimes(entry='5 4 * * *'))
    return read(path)


def read(path):
    with open(path) as fh:
        return fh.read()


def testImport(tmp_path):
    path = tmp_path / 'docs.conf'
    original = makeSet(path, oldToKeep=7)
    assert [sets.importSet(str(path)) for attempt in range(3)] == ['docs', 'docs1', 'docs2']
    assert sorted(os.listdir(constants.SETLOC)) == ['docs.conf', 'docs1.conf', 'docs2.conf']
    for name in ('docs', 'docs1', 'docs2'):
        assert read(sets.getPath(name)) == original


@pytest.mark.parametrize(('uid', 'diskInfo'), [(0, True), (1000, False)])
def testImportFromBefore143(tmp_path, monkeypatch, uid, diskInfo):
    monkeypatch.setattr(constants, 'UID', uid)
    path = tmp_path / 'old.conf'
    path.write_text(BEFORE_1_43)
    assert sets.importSet(str(path)) == 'old'
    setConf = config.BackupSetConf(sets.getPath('old'))
    assert setConf.getPaths() == ['/etc', '/home', '/srv']
    assert setConf.getOptions() == config.SetOptions(pkgListsToFile=False, oldToKeep=4, diskInfoToFile=diskInfo)
    assert setConf.getTimes() == config.SetTimes()
    assert path.read_text() == BEFORE_1_43


def testExport(tmp_path):
    original = makeSet(sets.getPath('docs'))
    exported = tmp_path / 'docs.conf'
    exported.write_text('something longer than the set\n' * 100)
    sets.exportSet('docs', str(tmp_path))
    assert read(exported) == original


def testExportToSetsFolder():
    """The set must not be lost if it is exported to where it is stored already"""
    original = makeSet(sets.getPath('docs'))
    with pytest.raises(shutil.SameFileError):
        sets.exportSet('docs', str(constants.SETLOC))
    assert read(sets.getPath('docs')) == original


def testDuplicate():
    original = makeSet(sets.getPath('docs'))
    assert [sets.duplicateSet('docs') for attempt in range(2)] == ['docs_copy', 'docs_copy_copy']
    assert read(sets.getPath('docs_copy')) == read(sets.getPath('docs_copy_copy')) == original
