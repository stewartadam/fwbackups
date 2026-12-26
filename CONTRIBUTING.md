# Contributing

## Tests

Run the tests with `uv run pytest`, or one file with `uv run pytest test/test_cron.py`. They need `tar`, `rsync`, `msgfmt` (from gettext) and `localedef` with the locale sources (from locales on Debian and Ubuntu), but no SSH server and no display.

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

`test/flatpak.sh` runs scheduled backups, also two at the same time, opens the window, and runs the tests of backups and restores, including those over SSH, inside the installed Flatpak, where `tar` and `rsync` run on the host. It needs `rsync`, `xvfb-run`, `xwininfo` and `gapplication`. CI builds the Flatpak and runs it. To do the same, [build and install the Flatpak](INSTALL.md#building-flatpak) from your changes first.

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
* Update the version in `fwbackups/VERSION`, such as `1.2.3` or `1.2.3-beta.1`. Everything else reads it from there
* Add the release to `data/com.diffingo.fwbackups.metainfo.xml.in`, with `~` instead of `-` for a pre-release, such as `1.2.3~beta.1`. The tests check that the two match
* Update version in `productnumber` in `docs/User_Guide/en_US/Book_Info.xml`
* Update revision history in `docs/User_Guide/en_US/Revision_History.xml`
* Add changelog entry in `fwbackups.spec`
* Generate docs using publican (see `docs/README`)
* Upload the HTML docs to `https://downloads.diffingo.com/fwbackups/docs/<version>-html/`, with the version exactly as in `fwbackups/VERSION`, because the Help menu opens that address. Upload them to `docs/html/` too, for the links that have no version

Then do `meson setup _build;meson dist -C _build`.

Once the release is tagged, update the [Flathub repository](https://github.com/flathub/com.diffingo.fwbackups) in one pull request:

* Set the new `tag` and `commit` in its `com.diffingo.fwbackups.json`
* Copy any changes to `finish-args` in this repository's `com.diffingo.fwbackups.json`
* Run `./regen-deps.sh` there to update `python3-modules.json` from the release's `uv.lock`

Flathub's bot may open a pull request that changes only the tag and commit. Don't merge it by itself if the permissions or dependencies changed too.

## Translations

Translations happen on [Weblate](https://hosted.weblate.org/projects/fwbackups/), which commits translated `po/*.po` files back to this repository. Please don't edit `po/*.po` by hand.

Weblate's pull requests merge by themselves once the required checks pass, unless they change anything other than translations.

The template `po/fwbackups.pot` lists every translatable string. Weblate regenerates it from `main` with its [Update POT file (Meson)](https://docs.weblate.org/en/latest/admin/addons.html#addon-weblate-gettext-meson) add-on and commits it with the translations. Don't commit it in a pull request, even when you add or change translatable strings, because pull requests would conflict over it.

Fill in values after `_()` has looked up the translation: write `_('Error: %s') % error`, not `_('Error: %s' % error)`. The second form is never translated, and a test rejects it.

If you add a source file, run `bash update-potfiles.sh` from the `po/` directory and commit `po/POTFILES`, the list of files the template is made from. CI fails if it is out of date.

To look at the template locally, run `meson setup _build` (once) and `meson compile -C _build fwbackups-pot`. Undo the change afterwards with `git restore po/fwbackups.pot`.

Scripts in `bin/` keep a `.py` extension in the source tree so `xgettext` parses them as Python; meson drops the extension at install time.

## Editing the UI

With Glade now deprecated, to interactively edit the UI use the [cambalache](https://github.com/xjuan/cambalache) RAD tool.
