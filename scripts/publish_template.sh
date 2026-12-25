#!/bin/bash
# Proposes the regenerated translation template (po/fwbackups.pot and po/POTFILES
# in the working tree) in a pull request, if its strings differ from the committed
# ones. Keeps a single pull request, always one commit on top of main.
#
# Run by .github/workflows/translations.yml on main. Needs git, gettext, jq, and gh
# with GH_TOKEN and GITHUB_REPOSITORY set.
set -euo pipefail

BRANCH=automatic/translation-template
TITLE='chore(l10n): update translation template'
POT=po/fwbackups.pot
API="repos/$GITHUB_REPOSITORY"

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

# Prints a template without what changes when no string does: source locations,
# the order and the creation date.
normalize() {
  msgcat --no-location --no-wrap --sort-output "$1" | sed '/^"POT-Creation-Date:/d'
}

# Prints the normalized template of a commit. The .pot extension matters: msgcat
# rejects the template's charset placeholder in any other file.
normalize_commit() {
  git show "$1:$POT" > "$work/commit.pot"
  normalize "$work/commit.pot"
}

normalize "$POT" > "$work/new"
normalize_commit HEAD > "$work/main"

ref=$(gh api "$API/git/matching-refs/heads/$BRANCH" \
  --jq ".[] | select(.ref == \"refs/heads/$BRANCH\") | .object.sha")
pull=$(gh api "$API/pulls?state=open&base=main&head=${GITHUB_REPOSITORY%%/*}:$BRANCH" \
  --jq '.[0].html_url // empty')

if diff -u "$work/main" "$work/new"; then
  echo "The template on main is up to date."
  if [ -n "$ref" ]; then
    # Closes the pull request too, if it is still open.
    gh api -X DELETE "$API/git/refs/heads/$BRANCH"
  fi
  exit 0
fi

# Every update holds back the checks for approval again, so leave a pull request
# alone that already has these strings and was made from the same old template.
if [ -n "$pull" ]; then
  git fetch --quiet --depth=2 "https://github.com/$GITHUB_REPOSITORY.git" "$ref"
  normalize_commit "$ref" > "$work/proposed"
  if [ "$(git rev-parse "$ref^:$POT")" = "$(git rev-parse "HEAD:$POT")" ] \
      && cmp --silent "$work/proposed" "$work/new"; then
    echo "$pull is up to date."
    exit 0
  fi
fi

# GitHub signs commits that a workflow makes through the API, which the ruleset of
# main requires. A commit pushed with git would not be signed.
base=$(git rev-parse HEAD)
tree=$(jq -n --arg base "$base" --rawfile pot "$POT" --rawfile potfiles po/POTFILES '{
    base_tree: $base,
    tree: [
      {path: "po/fwbackups.pot", mode: "100644", type: "blob", content: $pot},
      {path: "po/POTFILES", mode: "100644", type: "blob", content: $potfiles}
    ]
  }' | gh api "$API/git/trees" --input - --jq .sha)
commit=$(gh api "$API/git/commits" -f message="$TITLE" -f tree="$tree" \
  -f "parents[]=$base" --jq .sha)

if [ -n "$ref" ]; then
  gh api -X PATCH "$API/git/refs/heads/$BRANCH" -f sha="$commit" -F force=true --silent
else
  gh api "$API/git/refs" -f ref="refs/heads/$BRANCH" -f sha="$commit" --silent
fi

if [ -n "$pull" ]; then
  echo "Updated $pull"
  exit 0
fi

body="## Summary

Regenerates the translation template from \`main\`, so Weblate can pick up new and changed strings. The Translations workflow opened this pull request, and updates it when \`main\` changes; don't edit it by hand.

## Testing

Select **Approve workflows to run** to start the checks.

## Release notes

Notes: none (only updates the template for translators)"

if ! gh api "$API/pulls" -f title="$TITLE" -f head="$BRANCH" -f base=main -f body="$body" \
    --jq '"Opened " + .html_url'; then
  echo "::error::Could not open the pull request. Turn on 'Allow GitHub Actions to create and approve pull requests' under Settings > Actions > General, then run this job again."
  exit 1
fi
