It is strongly recommended to download fwbackups from your package manager or by
using an application distribution system like Flatpak, which will automatically
include all dependencies.

If you wish to manually build and install fwbackups, read on.

- [Building fwbackups from source](#building-fwbackups-from-source)
  - [Dependencies](#dependencies)
  - [Try fwbackups (run from source)](#try-fwbackups-run-from-source)
  - [Docker SSH operations test](#docker-ssh-operations-test)
  - [Build \& install](#build--install)
- [Building flatpak](#building-flatpak)

# Building fwbackups from source

## Dependencies

If you do want to build from source, fwbackups is built with [uv](https://docs.astral.sh/uv/getting-started/installation/) and requires:

- Python 3.13 or later
  - asyncssh package, version 2.25.0 or later, with bcrypt and ifaddr
  - pygobject package
  - backports.zstd package, only for Python 3.13
- GTK 4
- libadwaita 1.x
- gettext
- cronie (or any other cron service that provides `crontab`)
- `tar` (archive engine) or `rsync` (direct copy engine) binaries on system `$PATH`
- `pigz` (optional, makes gzip-compressed archive backups faster) and `zstd` (optional, for zstd-compressed archive backups)

These packages can be installed on Fedora-based systems:

```sh
dnf install uv python3-pip cronie rsync gettext gtk4 libadwaita adwaita-icon-theme python3-gobject
python3 -m pip install "asyncssh[bcrypt,ifaddr]>=2.25.0" "backports.zstd; python_version < '3.14'"
```

On Ubuntu/Debian-based systems:

```sh
apt-get install python3-pip cron rsync gettext gtk4 libadwaita-1-0 adwaita-icon-theme python3-gi
python3 -m pip install "asyncssh[bcrypt,ifaddr]>=2.25.0" "backports.zstd; python_version < '3.14'"
```

On MacOS:

```sh
brew install uv rsync gettext gtk4 libadwaita adwaita-icon-theme pygobject3
python3 -m pip install "asyncssh[bcrypt,ifaddr]>=2.25.0" "backports.zstd; python_version < '3.14'"
```

## Try fwbackups (run from source)

If the above dependencies are installed, one can run fwbackups directly from the
source tree without building:

```sh
python -m fwbackups
```

If your OS doesn't have the Python packages, `uv` can install them in a virtual environment. This compiles PyGObject, which needs a C compiler and the development files of GObject Introspection and cairo:

```sh
uv run python -m fwbackups
```

fwbackups is in English when run from source, because the translations are compiled when it is built.

Note that any backups sets will **not** run as scheduled when fwbackups is run
directly from source.

## Docker SSH operations test

The operations test can be run in Docker with a temporary OpenSSH server:

```sh
docker compose -f docker-compose.test.yml run --rm ssh-operations-test
```

This runs `test/test.operations.py` non-interactively against an SSH server in
the same container. The compose file uses a smaller test data set by default;
override `FWBACKUPS_TEST_FILE_COUNT` and `FWBACKUPS_TEST_FILE_SIZE_BYTES` for a
larger run.

## Build & install

Build the package with `uv`, then install it for all users with `pip`:

```sh
uv build
sudo python3 -m pip install --break-system-packages dist/*.whl
```

`pip` keeps the packages from your OS package manager and only downloads what is missing. The `--break-system-packages` option is needed on distributions that reserve the system Python for their own packages.

This installs to `/usr/local` on most systems. cron only looks for programs in `/usr/bin` and `/bin`, so scheduled backups also need:

```sh
sudo ln -s /usr/local/bin/fwbackups-run /usr/bin/fwbackups-run
```

To uninstall fwbackups:

```sh
sudo rm /usr/bin/fwbackups-run
sudo python3 -m pip uninstall --break-system-packages fwbackups
```

fwbackups 1.44.0 and older were installed with meson, which has no uninstall command once its build folder is gone. If you installed one of those from source, remove its files first: `fwbackups*` in the `bin` folder, the `fwbackups` folder in Python's `site-packages` or `dist-packages`, `com.diffingo.fwbackups*` below `share`, and `fwbackups.mo` below `share/locale`.

# Building flatpak

Setup the out-of-source build:

```sh
flatpak remote-add --if-not-exists flathub https://flathub.org/repo/flathub.flatpakrepo
mkdir -p _build_flatpak
```

Build and test the image locally:

```sh
flatpak-builder --user --install --force-clean _build_flatpak com.diffingo.fwbackups.json
flatpak run com.diffingo.fwbackups
```

*Note if you have made local changes to the source code, they need to be committed in order for them to be included in the built flatpak.*

Run the administrator GUI:

```sh
flatpak run com.diffingo.fwbackups
```

Run one of the CLI commands:

```sh
flatpak run --command=fwbackups-run com.diffingo.fwbackups 'setname'
```
