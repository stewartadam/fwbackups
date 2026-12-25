# Contributing

## Tests

Run the tests with `uv run pytest`, or one file with `uv run pytest test/test_cron.py`. They need `tar`, `rsync`, `msgfmt` (from gettext) and `localedef` with the locale sources (from locales on Debian and Ubuntu), but no SSH server and no display.

pytest finds every `test/test_*.py`, so a new test file needs no change to the CI workflow. `test/conftest.py` gives the tests a throwaway home folder, which is emptied before each file, so a test file can import `fwbackups` directly. Run the tests through pytest only: without `conftest.py` they would use your real `~/.fwbackups`.

## Checks

Lint and file checks run as git hooks with [prek](https://prek.j178.dev) (a faster drop-in for pre-commit), from `.pre-commit-config.yaml`. Install the hooks once with `prek install`, or run them all with `prek run --all-files`. CI runs the same hooks, plus a meson build, an import of every module, the tests above and the Docker SSH operations test (see `INSTALL.md`).

Actions in `.github/workflows/` are locked in `.github/workflows/actions.lock`. After changing a `uses:` line, run `gh actions-lock` (install it with `gh extension install github/gh-actions-lock`) and commit the lockfile.

## Release notes

Every pull request says in its description what changes for users, in a `Notes:` section:

```markdown
## Release notes

Notes: fix(restore): Restoring a folder over SSH now keeps file permissions and dates.
```

Use `Notes: none (specific reason)` when users won't notice the change. CI checks the section. See [Release notes](docs/contributing/release-notes.md) for the format and what to write.

Don't edit `ChangeLog` in a pull request. It is written from these notes when a release is made.

## Making a releases

To release a new version, please:

* Add `ChangeLog` entries [from the pull requests' notes](docs/contributing/release-notes.md#writing-the-changelog-for-a-release)
* Update version in `meson.build`
* Update version in `productnumber` in `docs/User_Guide/en_US/Book_Info.xml`
* Update revision history in `docs/User_Guide/en_US/Revision_History.xml`
* Add changelog entry in `fwbackups.spec`
* Generate docs using publican (see `docs/README`)

Then do `meson setup _build;meson dist -C _build`.

## Translations

Translations happen on [Weblate](https://hosted.weblate.org/projects/fwbackups/), which commits translated `po/*.po` files back to this repository. Please don't edit `po/*.po` by hand.

Don't commit `po/fwbackups.pot` (the template with every translatable string) or `po/POTFILES` (the source files it is made from) in a pull request, even when you add or change translatable strings. Pull requests would conflict over them.

After a merge to `main` that changes translatable strings, the Translations workflow regenerates both files and opens a pull request with them, or updates the one that is already open. Weblate picks up the new strings when that pull request is merged. GitHub holds back the checks of pull requests opened by a workflow, so select **Approve workflows to run** on it first.

This needs **Allow GitHub Actions to create and approve pull requests** to be on, under Settings > Actions > General in the repository.

To look at the template locally, run `bash update-potfiles.sh` from the `po/` directory, then `meson setup _build` (once) and `meson compile -C _build fwbackups-pot`. Undo the changes afterwards with `git restore po`.

Scripts in `bin/` keep a `.py` extension in the source tree so `xgettext` parses them as Python; meson drops the extension at install time.

## Editing the UI

With Glade now deprecated, to interactively edit the UI use the [cambalache](https://github.com/xjuan/cambalache) RAD tool.
