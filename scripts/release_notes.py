#!/usr/bin/env python3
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
Checks the release notes in pull request descriptions, and prints the notes of
merged pull requests as ChangeLog entries.

See docs/contributing/release-notes.md. Uses only the standard library; the
changelog command also needs git and a signed-in gh.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import textwrap
from typing import NamedTuple

REPOSITORY = 'stewartadam/fwbackups'
GUIDE = 'docs/contributing/release-notes.md'

# Keep these in step with the tables in the guide. Their order is the order of
# the entries in the ChangeLog.
TYPES = ('feature', 'improvement', 'fix', 'change', 'misc')
AREAS = ('backup', 'restore', 'ssh', 'sets', 'schedule', 'cli', 'preferences',
         'logs', 'translations', 'app', 'other')

MAX_ENTRIES = 3
MAX_ENTRY_LENGTH = 160

# Their descriptions are generated, and can quote other projects' release notes.
EXEMPT_AUTHORS = ('dependabot[bot]', 'hosted-weblate[bot]')


class NotesError(Exception):
    """The release notes in a description are missing or invalid"""


class Note(NamedTuple):
    """One entry of the release notes, and the pull request it is from"""
    kind: str
    area: str
    text: str
    breaking: bool = False
    number: int | None = None

    def __str__(self):
        return f'{self.kind}({self.area}){"!" if self.breaking else ""}: {self.text}'


def _isPlaceholder(text):
    """Is text an unfilled value rather than prose?"""
    return (not re.search(r'[^\W_]', text)
            or re.fullmatch(r'(todo|tbd|n/?a|none|<.*>|\[.*\])\.?', text, re.IGNORECASE) is not None)


def _proseLines(body):
    """Returns the lines of a description outside of comments and code blocks"""
    lines = []
    fence = None
    for line in re.sub(r'<!--.*?-->', '', body or '', flags=re.DOTALL).splitlines():
        marker = re.match(r' {0,3}(`{3,}|~{3,})', line)
        if marker:
            if fence is None:
                fence = marker[1]
            elif marker[1].startswith(fence):
                fence = None
        elif fence is None:
            lines.append(line)
    return lines


def _parseEntry(entry):
    """Returns an entry as a Note"""
    tag = re.match(r'(\w+)\((\w+)\)(!?):\s*(.*)', entry)
    if not tag:
        raise NotesError(f'Start this entry with a type(area): tag, such as fix(restore): {entry}')
    kind, area, breaking, text = tag.groups()
    if kind not in TYPES:
        raise NotesError(f'Unknown type "{kind}"; use one of {", ".join(TYPES)}.')
    if area not in AREAS:
        raise NotesError(f'Unknown area "{area}"; use one of {", ".join(AREAS)}.')
    if _isPlaceholder(text):
        raise NotesError(f'Describe the change after {kind}({area}):.')
    if len(text) > MAX_ENTRY_LENGTH:
        raise NotesError(f'Shorten this entry to {MAX_ENTRY_LENGTH} characters '
                         f'(it has {len(text)}): {text}')
    return Note(kind, area, text, bool(breaking))


def parseNotes(body):
    """
    Reads the Notes: section of a pull request description.

    Returns (entries, reason): a list of Notes, and the reason
    given when there are none. Raises NotesError if the section is not valid.
    """
    lines = _proseLines(body)
    starts = [i for i, line in enumerate(lines) if re.match(r' {0,3}Notes:', line, re.IGNORECASE)]
    if not starts:
        raise NotesError('Add a "Notes:" line with the release notes to the description, '
                         'or "Notes: none (specific reason)".')
    if len(starts) > 1:
        raise NotesError('Use only one "Notes:" line in the description.')
    first = lines[starts[0]].split(':', 1)[1].strip()
    following = []
    for line in lines[starts[0] + 1:]:
        if not line.strip() or re.match(r'\s*#', line):
            break
        following.append(line.strip())

    if first and following:
        raise NotesError('Put one entry on the "Notes:" line, or leave it empty '
                         'and put each entry on a bullet below it.')
    if re.match(r'none\b', first, re.IGNORECASE):
        reason = re.fullmatch(r'none\s+\((.+)\)\.?', first, re.IGNORECASE)
        if not reason or _isPlaceholder(reason[1].strip()):
            raise NotesError('Give a specific reason, as in "Notes: none (only changes the tests)".')
        return [], reason[1].strip()
    if not first and not following:
        raise NotesError('The "Notes:" line is empty. Add an entry, or use '
                         '"Notes: none (specific reason)".')
    if any(not re.match(r'[-*] ', line) for line in following):
        raise NotesError('Put each entry on one line, on a bullet below the empty "Notes:" line.')
    entries = [first] if first else [line[2:].strip() for line in following]
    if len(entries) > MAX_ENTRIES:
        raise NotesError(f'Keep the {MAX_ENTRIES} most important entries (found {len(entries)}).')
    return [_parseEntry(entry) for entry in entries], None


def check(body, author=None, base=''):
    """
    Returns a Markdown preview of a description's notes, or raises NotesError.

    base is the branch the pull request merges into.
    """
    if author in EXEMPT_AUTHORS:
        return f'No release notes needed from {author}.'
    entries, reason = parseNotes(body)
    if not entries:
        return f'No release notes: {reason}'
    if base.startswith('release/') and any(note.breaking for note in entries):
        raise NotesError(f'{base} only makes patch releases, so it can\'t take a breaking change, marked with "!".')
    return '\n'.join(f'- {note}' for note in entries)


def selectPulls(pulls, commits):
    """Returns the pull requests that were merged by one of commits, oldest first"""
    commits = set(commits)
    return sorted((pull for pull in pulls
                   if pull['merged_at'] and pull['merge_commit_sha'] in commits),
                  key=lambda pull: pull['number'])


def collectEntries(pulls):
    """
    Returns (entries, warnings) from the notes of pull requests: a list of
    Notes, ordered by area, then by type.
    """
    entries = []
    warnings = []
    for pull in pulls:
        if pull['user']['login'] in EXEMPT_AUTHORS:
            continue
        try:
            notes, _ = parseNotes(pull['body'])
        except NotesError as error:
            warnings.append(f'#{pull["number"]} ({pull["title"]}) is left out: {error}')
            continue
        entries += [note._replace(number=pull['number']) for note in notes]
    # Sorting is stable, so entries of one pull request keep their order.
    entries.sort(key=lambda note: (AREAS.index(note.area), TYPES.index(note.kind), note.number))
    return entries, warnings


def formatEntries(entries):
    """Returns entries from collectEntries as ChangeLog bullets"""
    return ''.join(textwrap.fill(f'{note.text.rstrip(".")} (#{note.number})', width=78,
                                 initial_indent='    - ', subsequent_indent='      ',
                                 break_long_words=False, break_on_hyphens=False) + '\n'
                   for note in entries)


def formatChangelog(pulls):
    """Returns (text, warnings): the pull requests' notes as ChangeLog entries"""
    entries, warnings = collectEntries(pulls)
    return formatEntries(entries), warnings


def run(*command, stdin=None):
    """Runs a command and returns its output"""
    return subprocess.run(command, check=True, input=stdin, stdout=subprocess.PIPE, text=True).stdout.strip()


def closedPulls(repository):
    """Returns every closed pull request of the repository"""
    pulls = []
    page = 1
    while True:
        batch = json.loads(run('gh', 'api', f'repos/{repository}/pulls'
                                            f'?state=closed&per_page=100&page={page}'))
        pulls += batch
        if len(batch) < 100:
            return pulls
        page += 1


def _checkCommand(args):
    """Checks the description in a GitHub event or a text file"""
    author = None
    base = ''
    if args.event:
        with open(args.event, encoding='utf-8') as event:
            pull = json.load(event)['pull_request']
        body, author, base = pull['body'], pull['user']['login'], pull['base']['ref']
    else:
        with open(args.file, encoding='utf-8') as description:
            body = description.read()
    try:
        preview = check(body, author, base)
    except NotesError as error:
        message = f'{error} See {GUIDE}.'
        if args.event:
            # Shown on the pull request; % starts an escape in workflow commands.
            print('::error title=Release notes::' + message.replace('%', '%25'))
        else:
            print(message, file=sys.stderr)
        return 1
    print(preview)
    if os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as summary:
            summary.write(f'## Release notes\n\n{preview}\n')
    return 0


def _changelogCommand(args):
    """Prints the ChangeLog entries for a range of commits"""
    # The tag of the release itself, if it is there already, is not the start.
    start = args.start or run('git', 'describe', '--tags', '--abbrev=0', f'{args.end}^')
    commits = run('git', 'rev-list', f'{start}..{args.end}').splitlines()
    pulls = selectPulls(closedPulls(args.repo), commits)
    text, warnings = formatChangelog(pulls)
    print(f'{len(pulls)} pull requests merged in {start}..{args.end}', file=sys.stderr)
    for warning in warnings:
        print(f'Warning: {warning}', file=sys.stderr)
    print(text, end='')
    return 0


def main(argv=None):
    """Runs the command given on the command line, and returns its exit status"""
    parser = argparse.ArgumentParser(description='Check release notes, or collect them for the '
                                                 f'ChangeLog. See {GUIDE}.')
    commands = parser.add_subparsers(required=True)

    checker = commands.add_parser('check', help='check the notes in a pull request description')
    source = checker.add_mutually_exclusive_group(required=True)
    source.add_argument('file', nargs='?', help='file with the description')
    source.add_argument('--event', help='file with a GitHub pull_request event')
    checker.set_defaults(run=_checkCommand)

    changelog = commands.add_parser('changelog', help='print ChangeLog entries from merged pull requests')
    changelog.add_argument('--from', dest='start', help='start after this tag or commit (default: the last tag)')
    changelog.add_argument('--to', dest='end', default='HEAD', help='end at this tag or commit (default: HEAD)')
    changelog.add_argument('--repo', default=REPOSITORY, help='GitHub repository (default: %(default)s)')
    changelog.set_defaults(run=_changelogCommand)

    args = parser.parse_args(argv)
    return args.run(args)


if __name__ == '__main__':
    sys.exit(main())
