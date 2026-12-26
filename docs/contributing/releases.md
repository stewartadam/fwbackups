# Releases

The **Release** workflow (`.github/workflows/release.yml`) prepares releases. It runs after every push to `main` and to the `release/*` branches that patch releases come from.

1. While pull requests with [release notes](release-notes.md) are merged, it keeps one pull request open, named `chore(release): prepare <version>`.
2. When that is merged, it builds the source archive and the wheel, and makes a draft release on GitHub with them, their checksums and the notes from `ChangeLog`.
3. Publishing the draft makes the release, and its tag.

Nothing is public before step 3.

## The release pull request

It changes everything that states the version or lists the changes:

* `fwbackups/VERSION`, which fwbackups and the package read
* `ChangeLog`
* The release list and screenshot links in `data/com.diffingo.fwbackups.metainfo.xml.in`, which app stores show
* `Version` and the changelog in `fwbackups.spec`
* The version and revision history of the user guide

Each run makes it again from the latest code. Once you push a commit to its branch, only its description is updated, with a list of the notes merged since. So edit the wording last. To start over, close the pull request; the next run opens a new one.

GitHub holds back the checks of a pull request made by a workflow. Select **Approve workflows to run** on it when you are ready to release.

### The version

fwbackups is an app, not a library, so its versions, `1.x.y`, don't follow semantic versioning strictly:

* `1` only changes when a maintainer chooses it by hand.
* `x` goes up when a note is [marked as breaking with `!`](release-notes.md#breaking-changes).
* `y` goes up for every other release, whatever the types of its notes.

For example, `1.2.3` is followed by `1.2.4` or `1.3.0`. A pre-release is followed by the next one, such as `1.3.0-beta.2` after `1.3.0-beta.1`.

A `release/*` branch only makes `y` releases. The **Release notes** check refuses a breaking change in a pull request for such a branch, and the workflow fails if one got in anyway.

To choose another version, such as `2.0.0`, a first pre-release or the final version after one, run the workflow by hand from the Actions tab, or with:

```sh
gh workflow run release.yml --ref main -f version=1.3.0-beta.1
```

The pull request keeps that version until you choose another or close it.

## Publishing

1. Read the draft under the repository's Releases.
2. To sign the tag, push it before you publish: `git tag -s v1.2.3 -m "Version 1.2.3" <commit>`, with the commit of the draft, then `git push origin v1.2.3`. Without it, publishing makes an unsigned tag.
3. Publish the draft.
4. Check the **User guide** workflow. Publishing starts it, and it uploads the guide to `https://downloads.diffingo.com/fwbackups/docs/<version>-html/`, which the Help menu opens. The newest release also replaces the guide in `docs/html/`, for the links that have no version. A pre-release or a patch of an older version leaves that one alone. To upload a guide again, run the workflow by hand with the release's tag.
5. Update the [Flathub repository](https://github.com/flathub/com.diffingo.fwbackups) in one pull request:
   * Set the new `tag` and `commit` in its `com.diffingo.fwbackups.json`
   * Copy any changes to `finish-args` in this repository's `com.diffingo.fwbackups.json`
   * Run `./regen-deps.sh` there to update `python3-modules.json` from the release's `uv.lock`

Flathub's bot may open a pull request that changes only the tag and commit. Don't merge it by itself if the permissions or dependencies changed too.

No new release is prepared until the draft is published. To add a late fix to it, merge the fix, delete the draft and run the workflow again, which makes a new draft from the latest commit. The fix isn't in its notes unless you add it to `ChangeLog`.

## Patch releases of an older version

Make a branch such as `release/1.2` from the tag, and merge the fixes into it with pull requests that have release notes. The workflow opens a release pull request for that branch too.

Afterwards, unless `main` has a newer release, bring the commit that prepared the release to `main` with a pull request, for example with `git cherry-pick`. It has the version, the `ChangeLog` section and the entry in the metainfo file, which the tests compare. If `main` has a newer release, copy only the section and the entry, below those of newer versions. The pull requests listed in that section are then left out of the next release from `main`.

## Without the workflow

With `gh` signed in and the tags fetched, `python3 scripts/release.py prepare` makes the same changes to the files in your checkout. `python3 scripts/release.py notes` prints the notes for the GitHub release, and `uv build` writes the source archive and the wheel to `dist/`.

## Setup

The **Release** workflow needs **Allow GitHub Actions to create and approve pull requests**, under Settings > Actions > General > Workflow permissions.

The **User guide** workflow uploads to a Cloudflare R2 bucket. It needs an R2 API token with **Object Read & Write** permission for only the `diffingo-downloads` bucket, saved in these repository secrets under Settings > Secrets and variables > Actions:

| Secret | Value |
| --- | --- |
| `R2_ACCESS_KEY_ID` | The token's access key ID |
| `R2_SECRET_ACCESS_KEY` | The token's secret access key |
| `R2_ACCOUNT_ID` | The Cloudflare account ID |

Without them, only that workflow fails. The release is not affected: add the secrets and re-run the failed job.
