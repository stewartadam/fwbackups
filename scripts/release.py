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
Keeps a pull request open that prepares the next release, and describes the
release once that pull request is merged.

See docs/contributing/releases.md. Uses only the standard library, git and a
signed-in gh.
"""
import argparse
import datetime
import json
import os
import re
import sys
from xml.sax.saxutils import escape

import release_notes
from release_notes import REPOSITORY, run

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GUIDE = 'docs/contributing/releases.md'

VERSION_FILE = 'fwbackups/VERSION'
CHANGELOG = 'ChangeLog'
SPEC = 'fwbackups.spec'
METAINFO = 'data/com.diffingo.fwbackups.metainfo.xml.in'
BOOK_INFO = 'docs/User_Guide/en-US/Book_Info.xml'
REVISIONS = 'docs/User_Guide/en-US/Revision_History.xml'
FILES = (VERSION_FILE, CHANGELOG, SPEC, METAINFO, BOOK_INFO, REVISIONS)

# The types of notes that make a 1.x.0 release rather than a 1.x.y one, as any
# note marked as breaking does.
MINOR_TYPES = ('feature', 'improvement', 'change')

# The headings in the ChangeLog, and the types of notes listed below each. Those
# marked as breaking are below the first.
HEADINGS = (('Changes that may need your attention', ('change',)),
            ('New features and improvements', ('feature', 'improvement')),
            ('Fixes', ('fix',)),
            ('Other changes', ('misc',)))

BOT = 'github-actions[bot]'
NO_NOTES = 'Notes: none (prepares a release; its changes are in the ChangeLog)'


class ReleaseError(Exception):
    """The release can't be prepared"""


def parseVersion(version):
    """Returns a key that sorts versions, or None if version isn't a valid one"""
    match = re.fullmatch(r'(\d+)\.(\d+)\.(\d+)(?:-(alpha|beta|rc)\.(\d+))?', version)
    if not match:
        return None
    major, minor, patch, stage, number = match.groups()
    # A pre-release comes before its release; the stages sort alphabetically.
    return (int(major), int(minor), int(patch), stage is None, stage or '', int(number or 0))


def isPrerelease(version):
    """Is version an alpha, beta or release candidate?"""
    return '-' in version


def nextVersion(current, tags, notes, branch):
    """
    Returns the version of the next release from branch.

    current is the version there, tags are the names of all tags and notes the
    Notes since the last release. The first number never changes by itself.
    release/ branches only make patch releases. After a pre-release, the next one
    of the same stage follows.
    """
    released = [version for version in (tag.removeprefix('v') for tag in tags) if parseVersion(version)]
    if branch.startswith('release/'):
        released = [version for version in released
                    if parseVersion(version)[:2] == parseVersion(current)[:2]]
    newest = max([current, *released], key=parseVersion)
    major, minor, patch, stable, stage, number = parseVersion(newest)
    if not stable:
        return f'{major}.{minor}.{patch}-{stage}.{number + 1}'
    breaking = [f'#{note.number}' for note in notes if note.breaking]
    if branch.startswith('release/'):
        if breaking:
            raise ReleaseError(f'{branch} only makes patch releases, but these have breaking changes: '
                               f'{", ".join(breaking)}. Choose a version by hand, or correct their notes.')
        return f'{major}.{minor}.{patch + 1}'
    if breaking or any(note.kind in MINOR_TYPES for note in notes):
        return f'{major}.{minor + 1}.0'
    return f'{major}.{minor}.{patch + 1}'


def grouped(entries):
    """Yields (heading, entries) for every heading that has entries"""
    attention = HEADINGS[0][0]
    for heading, kinds in HEADINGS:
        group = [note for note in entries
                 if (heading == attention if note.breaking else note.kind in kinds)]
        if group:
            yield heading, group


def changelogSections(changelog):
    """Returns the text below the heading of each version in the ChangeLog"""
    parts = re.split(r'^\|\| Version (\S+) changes \|\|\n', changelog, flags=re.MULTILINE)
    return dict(zip(parts[1::2], parts[2::2], strict=True))


def releasedElsewhere(changelog, start, version):
    """
    Returns the numbers of the pull requests in ChangeLog sections newer than start.

    These went into a release made from another branch, whose section was copied
    here. The notes of pre-releases are repeated in the release they lead to.
    """
    numbers = set()
    for released, section in changelogSections(changelog).items():
        key = parseVersion(released)
        if key and key > parseVersion(start) and (isPrerelease(version) or not isPrerelease(released)):
            for references in re.findall(r'\((#\d+(?:,\s+#\d+)*)\)', section):
                numbers.update(int(number) for number in re.findall(r'\d+', references))
    return numbers


def _replaceOnce(text, pattern, replacement, path):
    """Replaces the first match of pattern, which has to be there"""
    text, count = re.subn(pattern, lambda _: replacement, text, count=1, flags=re.MULTILINE)
    if not count:
        raise ReleaseError(f'{path} has changed: nothing in it matches {pattern}')
    return text


def updateFiles(files, version, entries, date):
    """Returns files, a dict of contents by path, changed to be version's"""
    files = dict(files)
    day = f'{date:%a %b %d %Y}'
    # The spec follows Python's way of writing pre-releases, as the source archive does.
    rpmVersion = re.sub(r'-(alpha|beta|rc)\.', lambda match: '~' + {'alpha': 'a', 'beta': 'b', 'rc': 'rc'}[match[1]],
                        version)
    # AppStream sorts 1.0.0-rc.1 after 1.0.0.
    storeVersion = version.replace('-', '~')

    files[VERSION_FILE] = f'{version}\n'

    notes = '\n'.join(f'    {heading}:\n{release_notes.formatEntries(group)}' for heading, group in grouped(entries))
    files[CHANGELOG] = _replaceOnce(
        files[CHANGELOG], r'^(?=\|\| Version )',
        f'|| Version {version} changes ||\n  * {day} Stewart Adam <s.adam at diffingo.com>\n{notes}\n', CHANGELOG)

    files[SPEC] = _replaceOnce(files[SPEC], r'(?<=^Version:           ).+$', rpmVersion, SPEC)
    files[SPEC] = _replaceOnce(
        files[SPEC], r'^%changelog\n',
        f'%changelog\n* {day} Stewart Adam <s.adam at diffingo.com> - {rpmVersion}-1\n- Update to {version}\n\n', SPEC)

    kind = ' type="development"' if isPrerelease(version) else ''
    lines = [f'    <release date="{date:%Y-%m-%d}" version="{storeVersion}"{kind}>',
             '      <description translate="no">']
    for heading, group in grouped(entries):
        lines += [f'        <p>{heading}:</p>', '        <ul>']
        lines += [f'          <li>{escape(note.text.rstrip("."))}.</li>' for note in group]
        lines += ['        </ul>']
    lines += ['      </description>', '    </release>']
    if not entries:
        lines = [f'    <release date="{date:%Y-%m-%d}" version="{storeVersion}"{kind} />']
    metainfo = _replaceOnce(files[METAINFO], r'^  <releases>\n', '\n'.join(['  <releases>', *lines, '']), METAINFO)
    # The store shows the screenshots of the release's own tag.
    files[METAINFO] = re.sub(r'(?<=/stewartadam/fwbackups/)v[^/]+(?=/docs/)', f'v{version}', metainfo)

    files[BOOK_INFO] = _replaceOnce(files[BOOK_INFO], r'(?<=<productnumber>).+(?=</productnumber>)', version, BOOK_INFO)

    revision = re.search(r'<revnumber>(\d+)-(\d+)</revnumber>', files[REVISIONS])
    if not revision:
        raise ReleaseError(f'{REVISIONS} has no revision number')
    files[REVISIONS] = _replaceOnce(files[REVISIONS], r'^\t\t<revhistory>\n', f'''\t\t<revhistory>
\t\t\t<revision>
\t\t\t\t<revnumber>{revision[1]}-{int(revision[2]) + 1}</revnumber>
\t\t\t\t<date>{day}</date>
\t\t\t\t<author>
\t\t\t\t\t<firstname>Stewart</firstname>
\t\t\t\t\t<surname>Adam</surname>
\t\t\t\t\t<email>s.adam@diffingo.com</email>
\t\t\t\t</author>
\t\t\t\t<revdescription>
\t\t\t\t\t<simplelist>
\t\t\t\t\t\t<member>Release {version}</member>
\t\t\t\t\t</simplelist>
\t\t\t\t</revdescription>
\t\t\t</revision>
''', REVISIONS)
    return files


def releaseNotes(changelog, version, previous, repository=REPOSITORY):
    """Returns version's section of the ChangeLog in Markdown, for the GitHub release"""
    section = changelogSections(changelog).get(version)
    if section is None:
        raise ReleaseError(f'ChangeLog has no entry for {version}')
    blocks = []
    for line in section.splitlines()[1:]:
        text = line.strip()
        if text.startswith('- '):
            blocks.append(text)
        elif re.match(r' {5,}\S', line) and blocks:
            blocks[-1] += f' {text}'
        elif text.endswith(':'):
            blocks.append(f'\n## {text[:-1]}\n')
        elif text:
            blocks.append(text)
    if previous:
        blocks.append(f'\n**All changes:** https://github.com/{repository}/compare/{previous}...v{version}')
    return '\n'.join(blocks).strip() + '\n'


def describePull(version, chosen, warnings, missing):
    """Returns the description of the pull request that prepares version"""
    parts = [(f'Merging this makes a draft of the {version} release on GitHub. Nothing is public until you '
              'publish the draft.'), '']
    if chosen:
        parts += [f'<!-- release-version: {version} -->', 'The version was chosen by hand.', '']
    if missing:
        parts += ['## Not in the ChangeLog yet', '',
                  "This branch has commits of yours, so it isn't updated any more. These were merged since:", '',
                  *(f'- {note.text} (#{note.number})' for note in missing), '']
    parts += ['## Before merging', '',
              ('- Edit the wording in `ChangeLog` and in the metainfo file, which app stores show, by pushing to '
               'this branch. The branch is no longer updated after that.'),
              ('- Select **Approve workflows to run**, as GitHub holds back the checks of pull requests made by '
               'a workflow.'), '',
              '## After merging', '',
              f'Follow [the steps in the guide](https://github.com/{REPOSITORY}/blob/main/{GUIDE}#publishing).', '']
    if warnings:
        parts += ['## Without valid release notes', '', *(f'- {warning}' for warning in warnings), '']
    parts += ['## Release notes', '', NO_NOTES, '']
    return '\n'.join(parts)


def _api(path, method='GET', data=None):
    """Calls GitHub's API and returns the answer"""
    command = ['gh', 'api', '--method', method, path]
    if data is None:
        answer = run(*command)
    else:
        answer = run(*command, '--input', '-', stdin=json.dumps(data))
    return json.loads(answer) if answer else None


def _pages(path):
    """Returns every item of a list in GitHub's API"""
    items = []
    page = 1
    while True:
        batch = _api(f'{path}{"&" if "?" in path else "?"}per_page=100&page={page}')
        items += batch
        if len(batch) < 100:
            return items
        page += 1


def _tags():
    """Returns the names of all tags"""
    return run('git', 'tag', '--list').splitlines()


def _lastTag(stable, end='HEAD'):
    """Returns the newest tag that end contains"""
    exclude = ['--exclude', '*-*'] if stable else []
    return run('git', 'describe', '--tags', '--abbrev=0', '--match', 'v*', *exclude, end)


def _readFiles():
    """Returns the contents of the files a release changes"""
    files = {}
    for path in FILES:
        with open(os.path.join(ROOT, path), encoding='utf-8', newline='') as fh:
            files[path] = fh.read()
    return files


class Release:
    """The next release from a branch, made from the notes merged since the last one"""

    def __init__(self, branch, version, repository):
        self.files = _readFiles()
        current = self.files[VERSION_FILE].strip()
        tags = _tags()
        if version and (not parseVersion(version) or parseVersion(version) <= parseVersion(current)):
            raise ReleaseError(f'{version} is not a version after {current}, such as 1.2.3 or 1.2.3-beta.1')
        if version and f'v{version}' in tags:
            raise ReleaseError(f'v{version} is already released')
        # What follows a pre-release without a version chosen by hand is another pre-release.
        stable = not isPrerelease(version or current)
        start = _lastTag(stable)
        commits = run('git', 'rev-list', f'{start}..HEAD').splitlines()
        pulls = release_notes.selectPulls(release_notes.closedPulls(repository), commits)
        skipped = releasedElsewhere(self.files[CHANGELOG], start.removeprefix('v'), version or current)
        self.entries, self.warnings = release_notes.collectEntries(
            [pull for pull in pulls if pull['number'] not in skipped])
        self.version = version or nextVersion(current, tags, self.entries, branch)
        print(f'{len(self.entries)} notes since {start}: {self.version}', file=sys.stderr)

    def updatedFiles(self):
        """Returns the changed files"""
        return updateFiles(self.files, self.version, self.entries, datetime.datetime.now(datetime.UTC).date())


def _prepareCommand(args):
    """Changes the files here for the next release"""
    release = Release(args.branch, args.version, args.repo)
    for path, content in release.updatedFiles().items():
        with open(os.path.join(ROOT, path), 'w', encoding='utf-8', newline='') as fh:
            fh.write(content)
    for warning in release.warnings:
        print(f'Warning: {warning}', file=sys.stderr)
    print(release.version)


def _commit(repo, branch, title, files):
    """Makes branch the checked out commit plus one that changes files"""
    parent = run('git', 'rev-parse', 'HEAD')
    modes = {path: line.split()[0] for path in files for line in [run('git', 'ls-files', '--stage', path)]}
    tree = _api(f'{repo}/git/trees', 'POST', {
        'base_tree': run('git', 'rev-parse', 'HEAD^{tree}'),
        'tree': [{'path': path, 'mode': modes[path], 'type': 'blob', 'content': content}
                 for path, content in files.items()]})
    # GitHub signs a workflow's commits, which main requires, unless they name an author.
    commit = _api(f'{repo}/git/commits', 'POST', {'message': title, 'tree': tree['sha'], 'parents': [parent]})
    if not commit['verification']['verified']:
        raise ReleaseError(f'GitHub did not sign the commit: {commit["verification"]["reason"]}')
    if _api(f'{repo}/git/matching-refs/heads/{branch}'):
        _api(f'{repo}/git/refs/heads/{branch}', 'PATCH', {'sha': commit['sha'], 'force': True})
    else:
        _api(f'{repo}/git/refs', 'POST', {'ref': f'refs/heads/{branch}', 'sha': commit['sha']})


def _proposeCommand(args):
    """Opens or updates the pull request that prepares the next release"""
    repo = f'repos/{args.repo}'
    # Not release/..., which are the protected branches that patch releases come from.
    branch = f'next-release/{args.branch}'
    owner = args.repo.split('/', maxsplit=1)[0]
    pulls = _api(f'{repo}/pulls?state=open&base={args.branch}&head={owner}:{branch}')
    pull = pulls[0] if pulls else None

    chosen = args.version
    if pull and not chosen:
        marker = re.search(r'<!-- release-version: (\S+) -->', pull['body'] or '')
        chosen = marker[1] if marker else None
    release = Release(args.branch, chosen, args.repo)
    if not release.entries and not chosen:
        print('Nothing to release: no merged pull request has release notes.')
        return

    version = release.version
    missing = []
    commits = _api(f'{repo}/compare/{args.branch}...{branch}')['commits'] if pull else []
    if any((commit['author'] or {}).get('login') != BOT for commit in commits):
        content = run('gh', 'api', '-H', 'Accept: application/vnd.github.raw+json',
                      f'{repo}/contents/{VERSION_FILE}?ref={branch}')
        if args.version and args.version != content.strip():
            raise ReleaseError(f'{branch} has commits by others. Close its pull request to start over.')
        version = content.strip()
        changelog = run('gh', 'api', '-H', 'Accept: application/vnd.github.raw+json',
                        f'{repo}/contents/{CHANGELOG}?ref={branch}')
        listed = set(re.findall(r'#\d+', changelogSections(changelog).get(version, '')))
        missing = [note for note in release.entries if f'#{note.number}' not in listed]
        print(f'::warning::{branch} has commits by others, so only its description is updated.')
    else:
        _commit(repo, branch, f'chore(release): prepare {version}', release.updatedFiles())

    data = {'title': f'chore(release): prepare {version}',
            'body': describePull(version, bool(chosen), release.warnings, missing)}
    if pull:
        pull = _api(f'{repo}/pulls/{pull["number"]}', 'PATCH', data)
    else:
        pull = _api(f'{repo}/pulls', 'POST', {**data, 'base': args.branch, 'head': branch})
    print(f'{version}: {pull["html_url"]}')


def _statusCommand(args):
    """Prints whether the version here still needs a tag and a draft, for GITHUB_OUTPUT"""
    version = _readFiles()[VERSION_FILE].strip()
    tagged = f'v{version}' in _tags()
    drafted = tagged or any(release['tag_name'] == f'v{version}'
                            for release in _pages(f'repos/{args.repo}/releases'))
    print(f'version={version}')
    print(f'released={json.dumps(tagged)}')
    print(f'draft={json.dumps(not drafted)}')


def _versionCommand(args):
    """Prints the version here and whether it is the newest full release, for GITHUB_OUTPUT"""
    version = _readFiles()[VERSION_FILE].strip()
    released = [tag.removeprefix('v') for tag in _tags()]
    newest = not isPrerelease(version) and not any(
        parseVersion(other) > parseVersion(version) for other in released
        if parseVersion(other) and not isPrerelease(other))
    print(f'version={version}')
    print(f'newest={json.dumps(newest)}')


def _notesCommand(args):
    """Prints the notes of the version here, in Markdown"""
    files = _readFiles()
    version = files[VERSION_FILE].strip()
    # The tag of the release itself, if it is there already, is not the previous one.
    previous = _lastTag(not isPrerelease(version), 'HEAD^')
    print(releaseNotes(files[CHANGELOG], version, previous, args.repo), end='')


def main(argv=None):
    """Runs the command given on the command line, and returns its exit status"""
    parser = argparse.ArgumentParser(description=f'Prepare releases. See {GUIDE}.')
    parser.add_argument('--repo', default=REPOSITORY, help='GitHub repository (default: %(default)s)')
    commands = parser.add_subparsers(required=True)
    for name, command, text in (
            ('prepare', _prepareCommand, 'change the files here for the next release'),
            ('propose', _proposeCommand, 'open or update the pull request for the next release')):
        subparser = commands.add_parser(name, help=text)
        subparser.add_argument('--branch', default='main', help='branch to release from (default: %(default)s)')
        subparser.add_argument('--version', help='version to release (default: chosen from the notes)')
        subparser.set_defaults(run=command)
    status = commands.add_parser('status', help='print whether the version here is released')
    status.set_defaults(run=_statusCommand)
    version = commands.add_parser('version', help='print the version here and whether it is the newest')
    version.set_defaults(run=_versionCommand)
    notes = commands.add_parser('notes', help='print the notes of the version here in Markdown')
    notes.set_defaults(run=_notesCommand)

    args = parser.parse_args(argv)
    try:
        args.run(args)
    except ReleaseError as error:
        print(f'::error::{error}' if os.environ.get('GITHUB_ACTIONS') else error, file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
