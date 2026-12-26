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
"""
Tests how the next release is prepared: its version, its files and its pull request.
"""
import datetime
import json
import os
import re
import sys
from xml.etree import ElementTree

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'scripts'))

import release
import release_notes
from release_notes import Note

DATE = datetime.date(2027, 1, 5)
ENTRIES = [Note('fix', 'backup', 'Sets & "paths" <changed>.', True, 12), Note('feature', 'ssh', 'New', number=11),
           Note('fix', 'cli', 'word ' * 20 + 'end.', number=13)]
REPO = 'repos/stewartadam/fwbackups'


@pytest.mark.parametrize('current, tags, kinds, branch, expected', [
    ('1.44.0', ['v1.44.0'], ['fix', 'misc'], 'main', '1.44.1'),
    ('1.44.0', ['v1.44.0'], ['fix', 'improvement'], 'main', '1.45.0'),
    ('1.44.0', ['v1.44.0'], ['change'], 'main', '1.45.0'),
    ('1.44.0', ['v1.44.0'], ['misc', 'fix!'], 'main', '1.45.0'),
    # A patch release from another branch took 1.44.1
    ('1.44.0', ['v1.44.0', 'v1.44.1', 'v1.43.8rc3', '1.43.7'], ['fix'], 'main', '1.44.2'),
    ('1.44.0', ['v1.44.0', 'v1.45.0'], ['feature'], 'release/1.44', '1.44.1'),
    ('1.45.0-beta.9', ['v1.45.0-beta.9'], ['feature'], 'main', '1.45.0-beta.10'),
])
def test_next_version(current, tags, kinds, branch, expected):
    notes = [Note(kind.rstrip('!'), 'cli', 'Text', kind.endswith('!')) for kind in kinds]
    assert release.nextVersion(current, tags, notes, branch) == expected


def test_no_breaking_change_in_a_patch_release():
    with pytest.raises(release.ReleaseError, match='release/1.44 only makes patch releases.*#12'):
        release.nextVersion('1.44.0', ['v1.44.0'], ENTRIES, 'release/1.44')


def test_versions_are_sorted():
    versions = ['1.10.0', '1.10.0-rc.10', '1.10.0-rc.2', '1.10.0-beta.1', '1.10.0-alpha.2', '1.9.0']
    assert sorted(versions, key=release.parseVersion) == versions[::-1]
    assert release.parseVersion('1.43.8rc3') is None


@pytest.mark.parametrize('version, rpm, store, kind', [
    ('9.1.0', '9.1.0', '9.1.0', None),
    ('9.1.0-beta.2', '9.1.0~b2', '9.1.0~beta.2', 'development'),
])
def test_files(version, rpm, store, kind):
    before = release._readFiles()
    files = release.updateFiles(before, version, ENTRIES, DATE)
    assert files[release.VERSION_FILE] == f'{version}\n'

    section = release.changelogSections(files[release.CHANGELOG])[version]
    assert section.startswith('  * Tue Jan 05 2027 Stewart Adam')
    assert '    Changes that may need your attention:\n    - Sets & "paths" <changed> (#12)\n\n' in section

    assert re.search(r'^Version: +(.+)$', files[release.SPEC], re.MULTILINE)[1] == rpm
    assert f'%changelog\n* Tue Jan 05 2027 Stewart Adam <s.adam at diffingo.com> - {rpm}-1\n' in files[release.SPEC]

    metainfo = ElementTree.fromstring(files[release.METAINFO].encode())
    newest = metainfo.find('releases/release')
    assert (newest.get('version'), newest.get('date'), newest.get('type')) == (store, '2027-01-05', kind)
    assert newest.find('description/ul/li').text == 'Sets & "paths" <changed>.'
    assert len(metainfo.findall('releases/release')) == before[release.METAINFO].count('<release ') + 1
    images = [image.text for image in metainfo.iter('image')]
    assert images
    assert all(f'/fwbackups/v{version}/docs/' in image for image in images)

    assert f'<productnumber>{version}</productnumber>' in files[release.BOOK_INFO]
    numbers = re.findall(r'<revnumber>4-(\d+)</revnumber>', files[release.REVISIONS])
    assert int(numbers[0]) == int(numbers[1]) + 1


def test_a_file_that_changed_shape_is_an_error():
    files = {**release._readFiles(), release.SPEC: 'Name: fwbackups\n'}
    with pytest.raises(release.ReleaseError, match=release.SPEC):
        release.updateFiles(files, '9.1.0', ENTRIES, DATE)


def test_github_notes():
    changelog = release.updateFiles(release._readFiles(), '9.1.0', ENTRIES, DATE)[release.CHANGELOG]
    assert release.releaseNotes(changelog, '9.1.0', 'v9.0.0') == (
        '## Changes that may need your attention\n\n- Sets & "paths" <changed> (#12)\n\n'
        '## New features and improvements\n\n- New (#11)\n\n'
        '## Fixes\n\n- ' + 'word ' * 20 + 'end (#13)\n\n'
        '**All changes:** https://github.com/stewartadam/fwbackups/compare/v9.0.0...v9.1.0\n')


def test_notes_released_from_another_branch():
    changelog = ('|| Version 1.45.0-beta.1 changes ||\n    - One (#4)\n'
                 '|| Version 1.44.1 changes ||\n    - Two (#2,\n      #3)\n    - Not #9\n'
                 '|| Version 1.44.0 changes ||\n    - Three (#1)\n')
    assert release.releasedElsewhere(changelog, '1.44.0', '1.45.0') == {2, 3}
    assert release.releasedElsewhere(changelog, '1.44.0', '1.45.0-beta.2') == {2, 3, 4}


class FakeGitHub:
    """Answers the git and gh commands of release.py from memory"""

    def __init__(self, monkeypatch, notes='Notes: fix(cli): It works.'):
        self.pulls = []
        self.commits = []
        self.branchFiles = {}
        self.writes = []
        merged = {'number': 900, 'title': 'PR 900', 'body': notes, 'user': {'login': 'stewartadam'},
                  'merged_at': '2027-01-01T00:00:00Z', 'merge_commit_sha': 'merge'}
        monkeypatch.setattr(release_notes, 'closedPulls', lambda repository: [merged])
        monkeypatch.setattr(release, 'run', self.run)
        self.current = release._readFiles()[release.VERSION_FILE].strip()

    def run(self, *command, stdin=None):
        """Stands in for release_notes.run"""
        if command[0] == 'git':
            return {'tag': f'v{self.current}', 'describe': f'v{self.current}', 'rev-list': 'merge',
                    'rev-parse': 'head', 'ls-files': '100755 blob 0\tfile'}[command[1]]
        if '-H' in command:
            path = re.search(r'/contents/(.+)\?', command[-1])[1]
            return self.branchFiles[path].strip()
        method, path = command[3], command[4].removeprefix(f'{REPO}/')
        if method == 'GET':
            if path.startswith('pulls?'):
                return json.dumps(self.pulls)
            return json.dumps({'commits': self.commits} if path.startswith('compare/') else [])
        data = json.loads(stdin)
        self.writes.append((method, path, data))
        return json.dumps({'sha': 'new', 'verification': {'verified': True}, 'html_url': 'url', 'number': 5})

    def openPull(self, body='', author=release.BOT):
        """Adds an open release pull request"""
        self.pulls = [{'number': 5, 'body': body, 'html_url': 'url'}]
        self.commits = [{'author': {'login': author}}]

    def written(self, path):
        """Returns the data written to the only write to path"""
        [data] = [data for _, written, data in self.writes if written == path]
        return data


def test_propose_opens_a_pull_request(monkeypatch):
    github = FakeGitHub(monkeypatch)
    assert release.main(['propose']) == 0
    assert [(method, path) for method, path, _ in github.writes] == [
        ('POST', 'git/trees'), ('POST', 'git/commits'), ('POST', 'git/refs'), ('POST', 'pulls')]
    tree = github.written('git/trees')['tree']
    assert {entry['path'] for entry in tree} == set(release.FILES)
    assert {entry['mode'] for entry in tree} == {'100755'}
    pull = github.written('pulls')
    assert pull['head'] == 'next-release/main'
    # The Release notes check has to accept the description.
    assert release_notes.parseNotes(pull['body'])[0] == []


def test_propose_without_notes_does_nothing(monkeypatch):
    github = FakeGitHub(monkeypatch, 'Notes: none (only changes the tests)')
    assert release.main(['propose']) == 0
    assert github.writes == []


def test_propose_keeps_a_chosen_version(monkeypatch):
    github = FakeGitHub(monkeypatch)
    assert release.main(['propose', '--version', '99.0.0-beta.1']) == 0
    github.openPull(github.written('pulls')['body'])
    github.writes.clear()
    assert release.main(['propose']) == 0
    assert github.written('pulls/5')['title'] == 'chore(release): prepare 99.0.0-beta.1'


def test_propose_keeps_edits(monkeypatch):
    github = FakeGitHub(monkeypatch, 'Notes:\n- fix(cli): It works.')
    github.openPull(author='stewartadam')
    github.branchFiles = {release.VERSION_FILE: '99.0.0\n',
                          release.CHANGELOG: '|| Version 99.0.0 changes ||\n    - Edited (#9)\n'}
    assert release.main(['propose']) == 0
    assert [path for _, path, _ in github.writes] == ['pulls/5']
    pull = github.written('pulls/5')
    assert pull['title'] == 'chore(release): prepare 99.0.0'
    assert '- It works. (#900)' in pull['body']


@pytest.mark.parametrize('version', ['0.1.0', '99.0', '99.0.0rc1'])
def test_a_wrong_version_is_refused(monkeypatch, capsys, version):
    github = FakeGitHub(monkeypatch)
    assert release.main(['propose', '--version', version]) == 1
    assert version in capsys.readouterr().err
    assert github.writes == []


@pytest.mark.parametrize('version, tags, newest', [
    ('1.45.0', ['v1.44.1', 'v1.45.0', 'v1.46.0-beta.1', 'v1.43.8rc3'], 'true'),
    ('1.44.1', ['v1.44.1', 'v1.45.0'], 'false'),
    ('1.46.0-beta.1', ['v1.45.0', 'v1.46.0-beta.1'], 'false'),
])
def test_newest_version(monkeypatch, capsys, version, tags, newest):
    monkeypatch.setattr(release, '_readFiles', lambda: {release.VERSION_FILE: f'{version}\n'})
    monkeypatch.setattr(release, '_tags', lambda: tags)
    assert release.main(['version']) == 0
    assert capsys.readouterr().out == f'version={version}\nnewest={newest}\n'
