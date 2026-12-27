# Contributing

## Tests

Run the tests with `uv run pytest`, or one file with `uv run pytest test/test_cron.py`. They need `tar`, `rsync`, `zstd`, `pigz` (or one test is skipped), `msgfmt` (from gettext) and `localedef` with the locale sources (from locales on Debian and Ubuntu), but no SSH server and no display. `test/test_window.py` drives the real window in an X server of its own, and is skipped if `xvfb-run` isn't installed.

Add `-n auto` to run the whole suite in parallel, one process per CPU, as CI does. Each process has its own home folder, but tests in different files, or in the same file, then run at the same time and in no fixed order. Don't rely on a fixed port, a shared path such as `/tmp/something`, or an earlier test.

pytest finds every `test/test_*.py`, so a new test file needs no change to the CI workflow. `test/conftest.py` gives the tests a throwaway home folder, which is emptied before each file, so a test file can import `fwbackups` directly. Run the tests through pytest only: without `conftest.py` they would use your real `~/.fwbackups`.

### Coverage

To see which lines the tests run, record their coverage and make an HTML report in `htmlcov/`:

```sh
uv run coverage run -m pytest
uv run coverage combine
uv run coverage html
```

This includes the command-line tools the tests start as separate processes. CI also adds the lines run by the Docker SSH operations test (see `INSTALL.md`). The summary of the **coverage** job lists the coverage of each file and of the lines a pull request changes, and the full HTML report is attached to the workflow run as `coverage-report`. The report for `main` is published at `https://stewartadam.github.io/fwbackups/`. Coverage is reported, not enforced.

`test/flatpak.sh` runs scheduled backups, also two at the same time, opens the window, and runs the tests of backups and restores, including those over SSH, inside the installed Flatpak, where `tar` and `rsync` run on the host. It needs `rsync`, `zstd`, `xvfb-run`, `xwininfo` and `gapplication`. CI builds the Flatpak and runs it. To do the same, [build and install the Flatpak](INSTALL.md#building-flatpak) from your changes first.

`test/flatpak-gui.sh` is a separate black-box GUI smoke test of the installed Flatpak: Dogtail drives the real GTK controls and desktop portal, creates a set, backs it up, restores two files and verifies their hashes, and checks the reserved OneTime name. CI runs it in its own Xvfb display and D-Bus session. It needs `python3-dogtail`, `at-spi2-core`, `openbox`, `xdg-desktop-portal` and `xdg-desktop-portal-gtk` in addition to the Flatpak test dependencies. Run it only in a **disposable Linux user account or VM**, because it exercises the actual crontab: `FWBACKUPS_GUI_TEST_DISPOSABLE_USER=1 test/flatpak-gui.sh`. It refuses an account with existing cron jobs.

## Checks

Lint and file checks run as git hooks with [prek](https://prek.j178.dev) (a faster drop-in for pre-commit), from `.pre-commit-config.yaml`. Install the hooks once with `prek install`, or run them all with `prek run --all-files`. CI runs the same hooks, plus a build of the package, an import of every module, the tests above and the Docker SSH operations test (see `INSTALL.md`).

Actions in `.github/workflows/` are locked in `.github/workflows/actions.lock`. After changing a `uses:` line, run `gh actions-lock` (install it with `gh extension install github/gh-actions-lock`) and commit the lockfile.

## Release notes

Every pull request says in its description what changes for users, in a `Notes:` section:

```markdown
## Release notes

Notes: fix(restore): Restoring a folder over SSH now keeps file permissions and dates.
```

Use `Notes: none (specific reason)` when users won't notice the change. CI checks the section. See [Release notes](docs/contributing/release-notes.md) for the format and what to write.

If updating can break what someone already has or does, such as their settings, backups, schedules or scripts, mark the note as [breaking](docs/contributing/release-notes.md#breaking-changes) with a `!`:

```markdown
Notes: change(cli)!: fwbackups-run no longer accepts --quiet; use --log-level instead.
```

Only a `!` raises the `x` in the version, `1.x.y`.

Don't edit `ChangeLog` in a pull request. It is written from these notes when a release is made.

## Making a release

A workflow keeps a pull request open that prepares the next release. Merging it makes a draft release on GitHub, and publishing the draft makes the release. See [Releases](docs/contributing/releases.md) for the steps, including those that are still done by hand.

## Translations

Translations happen on [Weblate](https://hosted.weblate.org/projects/fwbackups/), which commits translated `po/*.po` files back to this repository. Please don't edit `po/*.po` by hand.

Weblate's pull requests merge by themselves once the required checks pass, unless they change anything other than translations.

The template `po/fwbackups.pot` lists every translatable string. Weblate regenerates it from `main` with its [Update POT file (xgettext)](https://docs.weblate.org/en/latest/admin/addons.html#addon-weblate-gettext-xgettext) add-on, set to read `po/POTFILES`, and commits it with the translations. Don't commit it in a pull request, even when you add or change translatable strings, because pull requests would conflict over it.

Fill in values after `_()` has looked up the translation: write `_('Error: %s') % error`, not `_('Error: %s' % error)`. The second form is never translated, and a test rejects it.

If you add a source file, run `bash update-potfiles.sh` from the `po/` directory and commit `po/POTFILES`, the list of files the template is made from. CI fails if it is out of date.

To look at the template locally, run `xgettext --files-from=po/POTFILES --from-code=UTF-8 --add-comments --output=po/fwbackups.pot`. Undo the change afterwards with `git restore po/fwbackups.pot`.

Scripts in `bin/` keep a `.py` extension in the source tree so `xgettext` parses them as Python; the installed commands don't have it.

## Editing the UI

With Glade now deprecated, to interactively edit the UI use the [cambalache](https://github.com/xjuan/cambalache) RAD tool.
