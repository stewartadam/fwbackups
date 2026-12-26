# Release notes

Every pull request declares its release notes in its description, under a `Notes:` line. `ChangeLog` is written from them when a release is made, so pull requests don't edit `ChangeLog` and don't conflict over it.

## Format

Use one entry:

```markdown
Notes: fix(restore): Restoring a folder over SSH now keeps file permissions and dates.
```

Or an empty `Notes:` line and one bullet per entry:

```markdown
Notes:
- feature(ssh): Remote hosts can be set up from ~/.ssh/config.
- fix(sets): Exclusions starting with # no longer disappear.
```

Or, when users won't notice the change, a specific reason:

```markdown
Notes: none (only changes how the tests are run)
```

Keep each entry on one line, and leave a blank line or start a heading after the last one. Comments and fenced code blocks in the description are ignored.

### Types

| Type | Use for |
| --- | --- |
| `feature` | Something users could not do before. |
| `improvement` | Something that already worked now works better or is easier. |
| `fix` | Something that was broken now works. |
| `change` | Different behaviour users must know about, such as a removal or a new default. |
| `misc` | A change users notice that fits none of the types above. |

### Areas

Pick the area where a user would look for the change.

| Area | Covers |
| --- | --- |
| `backup` | Running set and one-time backups, and keeping or removing old ones. |
| `restore` | Restoring files, folders and archives. |
| `ssh` | Connecting to remote hosts, and backing up to or restoring from them. |
| `sets` | Creating, editing, importing and exporting sets, and their paths and exclusions. |
| `schedule` | Scheduled backups and the crontab. |
| `cli` | The command-line tools. |
| `preferences` | The preferences, and upgrading settings from older versions. |
| `logs` | The log, the log viewer and notifications. |
| `translations` | Languages and translated text. |
| `app` | The main window, installing, and the Flatpak and other packages. |
| `other` | A change users notice that fits none of the areas above. |

To add an area, change `AREAS` in `scripts/release_notes.py` and this table together.

### Breaking changes

Put a `!` after the tag when users have to do something after updating, or when something they rely on works differently or is gone:

```markdown
Notes: fix(ssh)!: Backups on a remote host can now be read only by the account that made them.
```

It works with every type. The next release then raises the `x` in `1.x.y`, and lists the entry under "Changes that may need your attention". Pull requests for a `release/*` branch can't have one, because [those branches only make patch releases](releases.md#the-version).

## What to write

Entries tell someone who uses fwbackups what is different after they update. They are not a summary of the pull request.

* **Only what a user notices.** For tests, CI, refactoring, developer documentation and cosmetic polish, use `Notes: none (reason)`.
* **The result, not the work.** Write "Cancelling a backup now stops tar and rsync", not "Refactored how child processes are terminated".
* **One change per entry, in one short sentence** of at most 160 characters, not counting the tag. Write in the present tense and use the names users see in the app.
* **At most three entries.** Pick the ones a user would want to hear about.
* **No instructions or implementation details.** Leave out steps, function names and how a fix works.

Update the notes when the scope of the pull request changes.

## The check

The **Release notes** job checks the description when a pull request is opened, updated or edited. It fails when the `Notes:` line is missing, repeated, empty or a placeholder, when `none` has no reason, when an entry has no known `type(area):` tag, when a breaking change is meant for a `release/*` branch, and when there are too many entries or one is too long. After a failure, edit the description; the check runs again by itself.

Pull requests from Dependabot and Weblate are exempt, because their descriptions are generated.

To check a description before opening a pull request, run `python3 scripts/release_notes.py check description.md`.

## The ChangeLog of a release

The [release workflow](releases.md) collects the notes of every pull request merged since the last release, and writes them to `ChangeLog` and the store listing in the pull request that prepares the next one. Polish the wording there: merge entries about the same thing and drop what users won't look for.

To see the notes so far, with `gh` signed in and the tags fetched, run this on an up-to-date `main`:

```sh
git fetch origin --tags
python3 scripts/release_notes.py changelog
```

It prints them as `ChangeLog` bullets, ordered by area. Use `--from` and `--to` to choose another range.

Merged pull requests without valid notes, such as those from before this check existed, are listed as warnings and left out. If one matters, fix its description, then run the command or the workflow again. Changes pushed without a pull request, and Dependabot and Weblate updates, are not included.

A stacked pull request is included when the one below it is merged with a merge commit. Squashing the lower one drops the notes of those merged into it, so copy them over first.
