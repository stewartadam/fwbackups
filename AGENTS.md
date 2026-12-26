# Agent instructions

Read [CONTRIBUTING.md](CONTRIBUTING.md) before you change anything. It covers the tests, the checks and the translations.

## Pull requests

- Every description needs a `Notes:` section. Follow [Release notes](docs/contributing/release-notes.md), and check it with `python3 scripts/release_notes.py check description.md`.
- Decide for every pull request whether it is [breaking](docs/contributing/release-notes.md#breaking-changes): can updating break someone's settings, backups, schedules or scripts, or make them do something first? If so, put a `!` after the tag, as in `change(cli)!:`, and say in the summary what breaks. Only a `!` raises the `x` in `1.x.y`, so a missing one ships a breaking change as a patch.
- If you aren't sure whether a change is breaking, ask the maintainer.
- Don't edit `ChangeLog` or the version. [The release workflow](docs/contributing/releases.md) does that.
