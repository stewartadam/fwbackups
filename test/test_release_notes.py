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
Tests the release notes check and the ChangeLog entries made from the notes.

Run with: python test/test_release_notes.py
Needs only the standard library, and neither git nor GitHub.
"""
import contextlib
import io
import json
import os
import re
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir)
sys.path.insert(0, os.path.join(ROOT, 'scripts'))

import release_notes


def makePull(number, body, sha='a', login='stewartadam', merged='2026-12-24T00:00:00Z',
             base='main'):
    """Returns the parts of GitHub's pull request data that the script reads"""
    return {'number': number, 'title': f'PR {number}', 'body': body, 'user': {'login': login},
            'merged_at': merged, 'merge_commit_sha': sha, 'base': {'ref': base}}


class ParseTest(unittest.TestCase):
    """Reading the Notes: section"""

    def assertInvalid(self, body, message):
        """Asserts that body is refused with an error that matches message"""
        with self.assertRaisesRegex(release_notes.NotesError, message):
            release_notes.parseNotes(body)

    def test_single_entry(self):
        body = '## Summary\r\nText\r\n\r\n## Release notes\r\n\r\nNotes: fix(cli): It works.\r\n'
        self.assertEqual(release_notes.parseNotes(body), ([release_notes.Note('fix', 'cli', 'It works.')], None))

    def test_bullets_end_at_a_blank_line_or_heading(self):
        for end in ('\n- not a note', '## Testing\n- not a note'):
            body = f'Notes:\n- fix(cli): One.\n* feature(ssh): Two.\n{end}'
            self.assertEqual(release_notes.parseNotes(body)[0],
                             [release_notes.Note('fix', 'cli', 'One.'), release_notes.Note('feature', 'ssh', 'Two.')])

    def test_breaking(self):
        self.assertEqual(release_notes.parseNotes('Notes: fix(ssh)!: It differs.')[0],
                         [release_notes.Note('fix', 'ssh', 'It differs.', breaking=True)])

    def test_none_with_reason(self):
        self.assertEqual(release_notes.parseNotes('Notes: none (only changes the tests)'),
                         ([], 'only changes the tests'))

    def test_none_needs_a_reason(self):
        for value in ('none', 'None.', 'none ()', 'none (n/a)', 'none (TODO)'):
            self.assertInvalid(f'Notes: {value}', 'specific reason')

    def test_missing(self):
        for body in (None, '', 'Release notes', '<!-- Notes: fix(cli): Hidden. -->',
                     '```\nNotes: fix(cli): An example.\n```'):
            self.assertInvalid(body, 'Add a "Notes:" line')

    def test_code_block_with_a_longer_fence(self):
        body = '````\n```\nNotes: fix(cli): An example.\n```\n````\nNotes: fix(cli): Real.'
        self.assertEqual(release_notes.parseNotes(body)[0], [release_notes.Note('fix', 'cli', 'Real.')])

    def test_repeated(self):
        self.assertInvalid('Notes: fix(cli): One.\n\nNotes: fix(cli): Two.', 'only one')

    def test_empty(self):
        self.assertInvalid('Notes:\n\nText', 'is empty')

    def test_unfilled_template_is_refused(self):
        with open(os.path.join(ROOT, '.github', 'pull_request_template.md'), encoding='utf-8') as template:
            self.assertInvalid(template.read(), 'is empty')

    def test_wrapped_entry(self):
        self.assertInvalid('Notes: fix(cli): One\ntwo.', 'Put one entry')
        self.assertInvalid('Notes:\n- fix(cli): One\n  two.', 'on one line')

    def test_tags(self):
        self.assertInvalid('Notes: It works.', 'Start this entry')
        self.assertInvalid('Notes: feat(cli): It works.', 'Unknown type "feat"')
        self.assertInvalid('Notes: fix(gui): It works.', 'Unknown area "gui"')
        self.assertInvalid('Notes: fix(cli): TODO', 'Describe the change')

    def test_limits(self):
        longest = 'x' * release_notes.MAX_ENTRY_LENGTH
        self.assertEqual(len(release_notes.parseNotes(f'Notes: fix(cli): {longest}')[0]), 1)
        self.assertInvalid(f'Notes: fix(cli): {longest}x', 'Shorten')
        entries = '- fix(cli): It works.\n' * release_notes.MAX_ENTRIES
        self.assertEqual(len(release_notes.parseNotes(f'Notes:\n{entries}')[0]), 3)
        self.assertInvalid(f'Notes:\n{entries}- fix(cli): It works.', 'most important')


class CheckCommandTest(unittest.TestCase):
    """The check that CI runs"""

    def runCheck(self, body, login='stewartadam', base='main'):
        """Returns the (exit status, output) of the check for a pull request"""
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, 'event.json')
            with open(path, 'w', encoding='utf-8') as event:
                json.dump({'pull_request': makePull(1, body, login=login, base=base)}, event)
            output = io.StringIO()
            with contextlib.redirect_stdout(output), \
                    mock.patch.dict(os.environ, {'GITHUB_STEP_SUMMARY': ''}):
                status = release_notes.main(['check', '--event', path])
        return status, output.getvalue()

    def test_valid(self):
        self.assertEqual(self.runCheck('Notes: fix(cli): It works.'),
                         (0, '- fix(cli): It works.\n'))

    def test_invalid(self):
        status, output = self.runCheck('Notes: 100% done.')
        self.assertEqual(status, 1)
        self.assertTrue(output.startswith('::error '))
        self.assertIn('100%25 done.', output)

    def test_no_breaking_changes_on_release_branches(self):
        body = 'Notes: change(ssh)!: It differs.'
        self.assertEqual(self.runCheck(body), (0, '- change(ssh)!: It differs.\n'))
        status, output = self.runCheck(body, base='release/1.45')
        self.assertEqual(status, 1)
        self.assertIn('release/1.45 only makes patch releases', output)

    def test_generated_descriptions_are_exempt(self):
        for login in release_notes.EXEMPT_AUTHORS:
            self.assertEqual(self.runCheck(None, login)[0], 0)
        self.assertEqual(self.runCheck(None, 'someone[bot]')[0], 1)


class ChangelogTest(unittest.TestCase):
    """Making ChangeLog entries from merged pull requests"""

    def test_only_pulls_merged_in_the_range(self):
        pulls = [makePull(4, '', sha='c'), makePull(3, '', sha='b'),
                 makePull(2, '', sha='a', merged=None), makePull(1, '', sha='a')]
        self.assertEqual([pull['number'] for pull in release_notes.selectPulls(pulls, ['a', 'b'])],
                         [1, 3])

    def test_entries_are_ordered_and_wrapped(self):
        words = ' '.join(['word'] * 20)
        text, warnings = release_notes.formatChangelog([
            makePull(1, 'Notes: fix(cli): Last.'),
            makePull(2, f'Notes:\n- fix(backup): {words}.\n- feature(backup): First.'),
            makePull(3, 'Notes: none (only changes the tests)'),
            makePull(4, 'Notes: fix(cli): Not a note.', login='dependabot[bot]')])
        self.assertEqual(warnings, [])
        self.assertEqual(text, '    - First (#2)\n'
                               '    - ' + ' '.join(['word'] * 14) + '\n'
                               '      ' + ' '.join(['word'] * 6) + ' (#2)\n'
                               '    - Last (#1)\n')

    def test_invalid_notes_are_reported(self):
        text, warnings = release_notes.formatChangelog([makePull(7, 'No notes here')])
        self.assertEqual(text, '')
        self.assertEqual(len(warnings), 1)
        self.assertIn('#7', warnings[0])


class GuideTest(unittest.TestCase):
    """The guide describes what the script accepts"""

    def test_tables_match(self):
        with open(os.path.join(ROOT, release_notes.GUIDE), encoding='utf-8') as guide:
            documented = re.findall(r'^\| `(\w+)` \|', guide.read(), re.MULTILINE)
        self.assertEqual(tuple(documented), release_notes.TYPES + release_notes.AREAS)


if __name__ == '__main__':
    unittest.main()
