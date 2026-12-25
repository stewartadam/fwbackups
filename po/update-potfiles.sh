#!/bin/sh
set -eu

POTFILES=po/POTFILES

if [ ! -f ../pyproject.toml ];then
  echo 'Must be called from po/ directory'
  exit 1
fi

pushd ..

# Sorted, so the order doesn't depend on the file system.
{
  find fwbackups -name '*.ui'
  find fwbackups -name '*.py'
  find bin -name 'fwbackups*'
  echo "data/com.diffingo.fwbackups.desktop.in"
  echo "data/com.diffingo.fwbackups.metainfo.xml.in"
} | LC_ALL=C sort > "$POTFILES"

popd
