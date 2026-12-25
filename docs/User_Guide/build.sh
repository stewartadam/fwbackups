#!/bin/sh
# Builds the user guide into docs/html and docs/pdf. Needs Publican, but not
# root: the diffingo brand is installed into a temporary copy of Publican's data.
set -eu
cd "$(dirname "$0")"

data=$(mktemp -d)
trap 'rm -rf "$data"' EXIT
cp -R /usr/share/publican/. "$data"

(
  cd ../publican-diffingo
  publican build --formats=xml --langs=all --publish
  publican install_brand --path="$data/Common_Content"
)

# FOP looks for images relative to its configuration file, not to the book, so
# without this the PDF has none.
sed "s|<base>.*</base>|<base>file://$PWD/tmp/en-US/xml/</base>|" \
  /usr/share/publican/fop/fop.xconf > "$data/fop/fop.xconf"

rm -rf tmp ../html ../pdf
status=0
publican build --formats=html,html-single,pdf --langs=all \
  --common_config="$data" --common_content="$data/Common_Content" \
  > "$data/build.log" 2>&1 || status=$?
cat "$data/build.log"
[ "$status" -eq 0 ] || exit "$status"
# FOP only logs missing images, and Publican succeeds anyway.
if grep -q 'Image not found' "$data/build.log"; then
  echo "The PDF is missing images; see the errors above." >&2
  exit 1
fi

mkdir ../pdf
cp -R tmp/en-US/html ../html
cp tmp/en-US/html-single/index.html ../html/index-single.html
cp tmp/en-US/pdf/fwbackups*.pdf ../pdf
