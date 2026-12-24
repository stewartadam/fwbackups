# Copyright (C) 2023 Stewart Adam
# This file is part of fwbackups.

# fwbackups is free software; you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 2 of the License, or
# (at your option) any later version.

# fwbackups is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.

# You should have received a copy of the GNU General Public License
# along with fwbackups; if not, write to the Free Software
# Foundation, Inc., 51 Franklin St, Fifth Floor, Boston, MA  02110-1301  USA
"""
Configuration files for fwbackups.

Each kind of file (backup set, one-time backup, restore, preferences) is
described once by a Schema: its options with their defaults, and the
migrations that bring a file written by an older version up to date. A file
records the number of the schema it was written with in its General section,
so migrating it does not depend on which fwbackups version wrote it.

To add an option, add it to the schema: files that lack it get the value to
fill in when they are next read. To change what existing values mean, add a
migration and raise the schema's version by one.
"""
import base64
import configparser
import copy
import os
import shutil
import sys
import tempfile

from collections import namedtuple

from . import const as constants
import fwbackups
from fwbackups.i18n import _

# The option in the General section that holds a file's schema number
SCHEMA_OPTION = 'SchemaVersion'

STRING = 'string'
BOOLEAN = 'boolean'  # stored as '0' or '1'


class ConfigError(Exception):
    """Errors in the configuration file."""

    def __init__(self, value):
        Exception.__init__(self, value)
        self.value = value

    def __str__(self):
        return repr(self.value)


class ValidationError(ConfigError):
    """Validation errors in the configuration file."""


def _setupConf():
    """Setup the configuration directory"""
    for directory in [constants.LOC, constants.SETLOC]:
        if not os.path.exists(directory):
            try:
                os.mkdir(directory, 0o700)
            except OSError as error:
                raise ConfigError(_("Could not create configuration folder `%s':") % error)
        # Passwords that are base64-encoded are stored, so make sure they are secure
        if constants.LINUX or constants.DARWIN:
            if os.stat(constants.LOC).st_mode != 16832:
                os.chmod(constants.LOC, 0o700)
        if not fwbackups.CheckPerms(directory):
            raise ConfigError(_("You do not have read and write permissions on folder `%s'.") % directory)


def _newParser():
    """Returns a parser for our files: option names are case-sensitive, and
    values are stored as they are (a '%' has no special meaning)"""
    parser = configparser.ConfigParser(interpolation=None)
    parser.optionxform = str
    return parser


def readFile(path):
    """Reads a configuration file. Returns a dictionary of its sections, each
    a dictionary of options. Raises a ValidationError if it cannot be parsed."""
    parser = _newParser()
    with open(path, 'r', encoding='UTF-8') as fh:
        try:
            parser.read_file(fh)
        except (configparser.Error, UnicodeDecodeError) as error:
            raise ValidationError(_("The configuration file '%(a)s' could not be read: %(b)s") % {'a': path, 'b': error})
    return dict((section, dict(parser.items(section))) for section in parser.sections())


def writeFile(path, data):
    """Writes the sections in data to a configuration file. The file is
    replaced in one step, so that it always holds either the old contents or
    the new ones, whatever happens while it is being written."""
    parser = _newParser()
    for section, options in data.items():
        parser.add_section(section)
        for option, value in options.items():
            parser.set(section, option, str(value))
    # Replace the file a link points to, not the link
    path = os.path.realpath(path)
    folder, name = os.path.split(path)
    # Hidden and not ending in .conf, so that it is never taken for a set
    fd, temporaryPath = tempfile.mkstemp(dir=folder, prefix='.%s.' % name, suffix='.tmp')
    try:
        with os.fdopen(fd, 'w', encoding='UTF-8') as fh:
            parser.write(fh)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:  # not supported by every filesystem
                pass
        os.replace(temporaryPath, path)
    finally:
        if os.path.exists(temporaryPath):
            os.remove(temporaryPath)


def backupPath(path):
    """Returns where the copy of a configuration file from before its last
    migration is kept"""
    folder, name = os.path.split(os.path.realpath(path))
    return os.path.join(folder, '.%s.bak' % name)


class ConfigFile(configparser.ConfigParser):
    """Reads a configuration file as it is, without checking what is in it.
    Used for files that are not ours, such as sets from fwbackups 1.42.

    Option names are case-sensitive. If create is True and the file does not
    exist, an empty one is created. Changes are saved by write() only."""

    def __init__(self, conffile, create=False):
        configparser.ConfigParser.__init__(self, interpolation=None)
        self.optionxform = str
        self.__conffile = conffile
        if create and not os.path.exists(self.__conffile):
            writeFile(self.__conffile, {})
        self.read()

    def read(self):
        """Read and parse the configuration file's data."""
        with open(self.__conffile, 'r', encoding='UTF-8') as fh:
            self.read_file(fh)

    def write(self):
        """Write the text representation to the configuration file."""
        writeFile(self.__conffile, dict((section, dict(self.items(section))) for section in self.sections()))


# name: the option's name in the file. default: its value in a new file.
# kind: STRING or BOOLEAN. fill: its value for an existing file that lacks it,
# where that must differ from the default so that old files keep behaving the
# way they did.
_Option = namedtuple('Option', ['name', 'default', 'kind', 'fill'])


def Option(name, default, kind=STRING, fill=None):
    """Describes one option of a configuration file"""
    return _Option(name, str(default), kind, str(default if fill is None else fill))


def toBoolean(value):
    """Returns how a BOOLEAN option is stored: '1' or '0'"""
    return '1' if str(value).strip().lower() in ('1', 'true', 'yes', 'on') else '0'


def renameLowercase(options, names):
    """Renames options that were written in lowercase, back when option names
    were not case-sensitive, to the given names"""
    for name in names:
        if name not in options and name.lower() in options:
            options[name] = options.pop(name.lower())


def unescapePercent(data):
    """Files used to be read with '%%' standing for a single '%'"""
    for options in data.values():
        for option, value in options.items():
            options[option] = value.replace('%%', '%')


class Schema:
    """Describes one kind of configuration file.

    fileType is the value of Type in the file's General section. version is
    the number of the current schema. sections maps the name of each section
    to its Options. freeSections names the sections that hold any number of
    options, such as the paths of a set.

    migrations maps a schema number to the function that changes a file's
    data (a dictionary of sections) from that schema to the next one. A
    migration may return a function to call before the migrated file is
    saved, for work outside the file. legacyVersion is called with the data of
    a file that has no schema number, and returns the schema it was written
    with."""

    def __init__(self, fileType, version, sections, freeSections=(), migrations=None, legacyVersion=None):
        self.fileType = fileType
        self.version = version
        self.sections = sections
        self.freeSections = freeSections
        self.migrations = migrations or {}
        self.legacyVersion = legacyVersion

    def defaults(self):
        """Returns the data of a new file"""
        data = {'General': {}}
        for section in self.freeSections:
            data[section] = {}
        for section, options in self.sections.items():
            data[section] = dict((option.name, option.default) for option in options)
        self.stamp(data)
        return data

    def stamp(self, data):
        """Marks data as written by this version, with the current schema"""
        data['General'] = {'Version': fwbackups.__version__, 'Type': self.fileType, SCHEMA_OPTION: str(self.version)}

    def checkType(self, data, path):
        """Raises a ValidationError if data is not from this kind of file"""
        general = data.get('General', {})
        # 'type' is from before option names were case-sensitive
        if general.get('Type', general.get('type')) != self.fileType:
            raise ValidationError(_("'%(a)s' is not a fwbackups configuration file of type '%(b)s'.") % {'a': path, 'b': self.fileType})

    def versionOf(self, data, path):
        """Returns the number of the schema that data was written with"""
        general = data.get('General', {})
        if SCHEMA_OPTION in general:
            try:
                version = int(general[SCHEMA_OPTION])
                if version < 1:
                    raise ValueError
                return version
            except ValueError:
                raise ValidationError(_("The configuration file '%(a)s' has an invalid schema version '%(b)s'.") % {'a': path, 'b': general[SCHEMA_OPTION]})
        if self.legacyVersion is not None:
            return self.legacyVersion(data)
        return self.version

    def migrate(self, data, version):
        """Brings data from the schema numbered version up to the current
        one. Returns the functions to call before saving the result."""
        hooks = []
        for step in range(version, self.version):
            migration = self.migrations.get(step)
            if migration is not None:
                hook = migration(data)
                if hook is not None:
                    hooks.append(hook)
        return hooks

    def complete(self, data, new=False):
        """Fills in the sections and options that data lacks, and stores
        every BOOLEAN the same way. new is True for options that were left
        out when saving, False for those missing from an existing file."""
        for section in self.freeSections:
            data.setdefault(section, {})
        for section, options in self.sections.items():
            values = data.setdefault(section, {})
            for option in options:
                if option.name not in values:
                    values[option.name] = option.default if new else option.fill
                elif option.kind == BOOLEAN:
                    values[option.name] = toBoolean(values[option.name])

    def kindOf(self, section, name):
        """Returns the kind of an option, STRING if the schema lacks it"""
        for option in self.sections.get(section, ()):
            if option.name == name:
                return option.kind
        return STRING


class Conf:
    """A configuration file that follows a Schema. Subclasses set `schema`."""
    schema = None
    # True for files that only pass settings to the next operation: an empty
    # one is filled with the default values instead of being refused
    resetIfEmpty = False

    def __init__(self, path, create=False, reset=False):
        """Opens the configuration file at path, bringing it up to date if an
        older version wrote it. If create is True and the file is missing or
        empty, it is created with the default values. If reset is True, it is
        replaced by one with the default values in any case."""
        self._path = str(path)
        # True if a newer fwbackups wrote the file. It is then used as far as
        # we understand it, and only changed when it is saved.
        self.newer = False
        if reset or (create and not os.path.exists(self._path)):
            self._data = self.schema.defaults()
            self._write()
            return
        data = readFile(self._path)
        if not data and (create or self.resetIfEmpty):
            self._data = self.schema.defaults()
            self._write()
            return
        self.schema.checkType(data, self._path)
        original = copy.deepcopy(data)
        version = self.schema.versionOf(data, self._path)
        self.newer = version > self.schema.version
        hooks = [] if self.newer else self.schema.migrate(data, version)
        self.schema.complete(data)
        self._data = data
        if self.newer:
            return
        self.schema.stamp(data)
        if data != original:
            for hook in hooks:
                hook()
            if version < self.schema.version:
                shutil.copy2(self._path, backupPath(self._path))
            self._write()

    def _write(self):
        """Saves the configuration, General section first"""
        data = {'General': self._data['General']}
        data.update(self._data)
        writeFile(self._path, data)

    def _replace(self, sections):
        """Replaces the configuration by the default values, changed by the
        options given for each section in `sections`, and saves it."""
        data = self.schema.defaults()
        for section, options in sections.items():
            for option, value in options.items():
                data[section][option] = str(value)
        self.schema.complete(data, new=True)
        self._data = data
        self.newer = False
        self._write()

    def get(self, section, option):
        """Returns value stored in option of section."""
        if section not in self._data:
            raise configparser.NoSectionError(section)
        if option not in self._data[section]:
            raise configparser.NoOptionError(option, section)
        return self._data[section][option]

    def getboolean(self, section, option):
        """Returns the value of option in section as True or False."""
        value = self.get(section, option)
        if value.lower() not in configparser.ConfigParser.BOOLEAN_STATES:
            raise ValueError('Not a boolean: %s' % value)
        return configparser.ConfigParser.BOOLEAN_STATES[value.lower()]

    def set(self, section, option, value):
        """Sets the value of option in section, and saves."""
        if section not in self._data:
            raise configparser.NoSectionError(section)
        value = str(value)
        if self.schema.kindOf(section, option) == BOOLEAN:
            value = toBoolean(value)
        self._data[section][option] = value
        self._write()
        return True


#################
# Backup sets
#################

def _setCronFormat(data):
    """The cron format changed, and the sparse, excludes and niceness options
    were added in 1.43.0rc3. The followlinks option was added in 1.43.1."""
    times, options = data.setdefault('Times', {}), data.setdefault('Options', {})
    times['entry'] = ' '.join(times.get('entry', '').split(' ')[:5] + ['fwbackups-run'])
    options.update({'excludes': '', 'nice': '0', 'sparse': '0', 'followlinks': '0'})


def _setRemoteDestinations(data):
    """Support for remote destinations was added in 1.43.2. The import in
    1.43.1 for followlinks was messed up."""
    options = data.setdefault('Options', {})
    options.setdefault('followlinks', '0')
    options.update({'destinationtype': 'local', 'remotehost': '', 'remoteport': '22',
                    'remoteusername': '', 'remotepassword': '', 'remotefolder': ''})


def _setCaseSensitive(data):
    """Option names became case-sensitive in 1.43.2rc1"""
    renameLowercase(data.setdefault('General', {}), ['Version', 'Type'])
    renameLowercase(data.setdefault('Times', {}), ['Custom', 'Entry'])
    renameLowercase(data.setdefault('Options', {}),
                    ['Enabled', 'CommandBefore', 'CommandAfter', 'OldToKeep',
                     'DestinationType', 'Destination', 'Recursive',
                     'PkgListsToFile', 'DiskInfoToFile', 'BackupHidden',
                     'Engine', 'Sparse', 'Nice', 'Excludes', 'FollowLinks',
                     'RemoteHost', 'RemotePort', 'RemoteUsername',
                     'RemotePassword', 'RemoteFolder'])


def _setIncremental(data):
    """Incremental backups were added in 1.43.2rc2"""
    data.setdefault('Options', {}).setdefault('Incremental', '0')


def _setObscurePassword(data):
    """The remote password was obscured in 1.43.3rc1"""
    options = data.setdefault('Options', {})
    options['RemotePassword'] = base64.b64encode(options.get('RemotePassword', '').encode('utf-8')).decode('ascii')


def _setRemoveSparce(data):
    """A typo ("Sparce") in the migrations of earlier versions left a
    lowercase "sparce" option in the file"""
    data.setdefault('Options', {}).pop('sparce', None)


def _setSingleFilesystem(data):
    """SingleFilesystem was added in 1.43.8-rc3. Sets from before then keep
    crossing filesystem boundaries, as they always did."""
    data.setdefault('Options', {})['SingleFilesystem'] = '0'


def _setLegacyVersion(data):
    """Returns the schema of a set that was written before sets recorded it,
    going by the fwbackups version that wrote it"""
    general = data.get('General', {})
    lowercase = 'Version' not in general
    version = general.get('Version', general.get('version', ''))
    if version == '1.43' or version.startswith('1.43.0'):
        return 1
    if version == '1.43.1':
        return 2
    # 1.43.2beta1 called itself '1.43.2', and there was no 1.43.2beta2
    if version == '1.43.2beta3' or (version == '1.43.2' and lowercase):
        return 3
    if version == '1.43.2rc1':
        return 4
    if version in ['1.43.2rc2', '1.43.2rc3', '1.43.2']:
        return 5
    if version in ['1.43.3rc1', '1.43.3rc2']:
        return 6
    if version in ['1.43.8-rc1', '1.43.8-rc2'] or \
            version.startswith(('1.43.3', '1.43.4', '1.43.5', '1.43.6', '1.43.7')):
        return 7
    # 1.43.8-rc3, 1.43.8-rc4 and anything we do not know
    return 8


SET_SCHEMA = Schema(
    'Set', 9,
    sections={
        # Scheduling defaults to 12AM daily
        'Times': [
            Option('Custom', 'False'),
            Option('Entry', '0 0 * * *'),
        ],
        'Options': [
            Option('Enabled', 1, BOOLEAN),
            Option('CommandBefore', ''),
            Option('CommandAfter', ''),
            Option('OldToKeep', 1),
            Option('DestinationType', 'local'),
            Option('Destination', constants.USERHOME),
            Option('Recursive', 1, BOOLEAN),
            Option('PkgListsToFile', 1, BOOLEAN),
            Option('DiskInfoToFile', 0, BOOLEAN),
            Option('BackupHidden', 1, BOOLEAN),
            Option('SingleFilesystem', 1, BOOLEAN, fill=0),
            Option('Incremental', 0, BOOLEAN),
            Option('Engine', 'tar'),
            Option('Sparse', 0, BOOLEAN),
            Option('Nice', 0),
            Option('Excludes', ''),
            Option('FollowLinks', 0, BOOLEAN),
            Option('RemoteHost', ''),
            Option('RemotePort', ''),
            Option('RemoteUsername', ''),
            Option('RemotePassword', ''),
            Option('RemoteFolder', ''),
        ],
    },
    freeSections=['Paths'],
    migrations={
        1: _setCronFormat,
        2: _setRemoteDestinations,
        3: _setCaseSensitive,
        4: _setIncremental,
        5: _setObscurePassword,
        6: _setRemoveSparce,
        7: _setSingleFilesystem,
        8: unescapePercent,
    },
    legacyVersion=_setLegacyVersion)


def _pathOptions(paths):
    """Returns the Paths section for a list of paths"""
    return dict(('Path%s' % number, path) for number, path in enumerate(sorted(paths)))


class BackupSetConf(Conf):
    """Easy way to read and write a backup set configuration file"""
    schema = SET_SCHEMA

    def __init__(self, setPath, create=False):
        """Opens the set configuration at setPath and ensures that it is valid.
           If create is True, then a new configuration file will be created."""
        self.setPath = setPath
        Conf.__init__(self, setPath, create)

    def getSetName(self):
        """Returns the set name being used"""
        setName = os.path.basename(os.path.splitext(self.setPath)[0])
        return setName

    def getPaths(self):
        """Return all the paths, sorted alphabetically, in the set configuration"""
        return sorted(self._data['Paths'].values())

    def getOptions(self):
        """Returns a dictionary of all options and their values"""
        return dict(self._data['Options'])

    def getCronLineText(self):
        """Returns the cron line in text form"""
        try:
            entry = self.get('Times', 'Entry').split(' ')[:5]
            if constants.MSWINDOWS:  # needs an abs path because pycron=system user
                entry.append('"%s" "%s\\fwbackups-run.py" -l "%s"' % (sys.executable, constants.INSTALL_DIR, fwbackups.escapeQuotes(self.getSetName(), 2)))
            else:
                command = 'fwbackups-run -l \'%s\'' % fwbackups.escapeQuotes(self.getSetName(), 1)
                if constants.IS_FLATPAK:
                    command = 'dbus-run-session -- flatpak run --command=/bin/env com.diffingo.fwbackups -- ' + command
                entry.append(command)
            # Add signature to end
            entry.append(constants.CRON_SIGNATURE)
            return entry
        except Exception:
            return None

    def save(self, paths, options, times, mergeDefaults=False):
        """Saves a set configuration file from the dictionaries options and
           times, as well as paths which is a list of paths to backup. Options
           that are not given get their default value. mergeDefaults is no
           longer needed, and is accepted for older callers."""
        self._replace({'Paths': _pathOptions(paths), 'Options': options, 'Times': times})


#################
# One-time backups
#################

ONETIME_SCHEMA = Schema(
    'OneTime', 1,
    sections={
        'Options': [
            Option('DestinationType', 'local'),
            Option('Destination', constants.USERHOME),
            Option('Recursive', 1, BOOLEAN),
            Option('PkgListsToFile', 1, BOOLEAN),
            Option('DiskInfoToFile', 0, BOOLEAN),
            Option('BackupHidden', 1, BOOLEAN),
            # Off unless asked for: tar on macOS does not support it
            Option('SingleFilesystem', 0, BOOLEAN),
            Option('Incremental', 0, BOOLEAN),
            Option('Engine', 'tar'),
            Option('Sparse', 0, BOOLEAN),
            Option('Nice', 0),
            Option('Excludes', ''),
            Option('FollowLinks', 0, BOOLEAN),
            Option('RemoteHost', ''),
            Option('RemotePort', ''),
            Option('RemoteUsername', ''),
            Option('RemotePassword', ''),
            Option('RemoteFolder', ''),
        ],
    },
    freeSections=['Paths'])


class OneTimeConf(Conf):
    """Easy way to read and write a one-time backup configuration file"""
    schema = ONETIME_SCHEMA
    resetIfEmpty = True

    def __init__(self, onetPath, create=False):
        """Opens the one-time configuration at onetPath and ensures that it is valid.
           If create is True, then a new configuration file will be created,
           overwriting the previous one-time backup configuration."""
        self.onetPath = onetPath
        Conf.__init__(self, onetPath, create, reset=create)

    def getPaths(self):
        """Return all the paths, sorted alphabetically, in the configuration"""
        return sorted(self._data['Paths'].values())

    def getOptions(self):
        """Returns a dictionary of all options and their values"""
        return dict(self._data['Options'])

    def save(self, paths, options, mergeDefaults=False):
        """Saves a one-time configuration file from the dictionary options as
           well as paths which is a list of paths to backup. Options that are
           not given get their default value. mergeDefaults is no longer
           needed, and is accepted for older callers."""
        self._replace({'Paths': _pathOptions(paths), 'Options': options})


#################
# Restores
#################

RESTORE_SCHEMA = Schema(
    'Restore', 1,
    sections={
        'Options': [
            Option('SourceType', 'local'),
            Option('Source', constants.USERHOME),
            Option('Destination', constants.USERHOME),
            Option('RemoteHost', ''),
            Option('RemotePort', ''),
            Option('RemoteUsername', ''),
            Option('RemotePassword', ''),
            Option('RemoteSource', ''),
        ],
    })


class RestoreConf(Conf):
    """Easy way to read and write a restore configuration file"""
    schema = RESTORE_SCHEMA
    resetIfEmpty = True

    def __init__(self, restorePath, create=False):
        """Opens the restore configuration at restorePath and ensures that it is
           valid. If create is True, then a new configuration file will be created,
           overwriting the previous restore configuration."""
        self.restorePath = restorePath
        Conf.__init__(self, restorePath, create, reset=create)

    def getOptions(self):
        """Returns a dictionary of all options and their values"""
        return dict(self._data['Options'])

    def save(self, options, mergeDefaults=False):
        """Saves a restore configuration file from the dictionary options.
           Options that are not given get their default value. mergeDefaults
           is no longer needed, and is accepted for older callers."""
        self._replace({'Options': options})


#################
# Preferences
#################

def _prefsVerbosity(data):
    """Log verbosity overrides, pycron support (win32) and the network warning
    were added in 1.43.2beta1"""
    data.setdefault('Preferences', {}).update(
        {'alwaysshowdebug': '0', 'pycronloc': 'C:\\Program Files\\pycron', 'dontshowme_netconnectunresponsive': '0'})


def _prefsCaseSensitive(data):
    """Option names became case-sensitive after 1.43.2beta3, which also
    forgot to add the tray options"""
    preferences = data.setdefault('Preferences', {})
    preferences.setdefault('minimizetrayclose', '0')
    preferences.setdefault('startminimized', '0')
    renameLowercase(data.setdefault('General', {}), ['Version', 'Type'])
    renameLowercase(preferences, ['ShowTrayIcon', 'MinimizeTrayClose', 'StartMinimized',
                                  'ShowNotifications', 'DontShowMe_OldVerWarn',
                                  'DontShowMe_ClearLog', 'DontShowMe_NetConnectUnresponsive',
                                  'pycronLoc', 'AlwaysShowDebug'])
    preferences.pop('DontShowMe_NetConnectUnresponsive', None)


def _prefsSignCrontab(data):
    """After 1.43.3rc5, the crontab entries that fwbackups generates are
    marked with an "# autogenerated" comment, to tell them from entries with
    "fwbackups-run" that we did not generate. The file itself does not
    change, but the crontab has to be written again with the comment."""
    return resignCrontabEntries


def _prefsTempDir(data):
    """The temporary folder became a preference in 1.43.5"""
    data.setdefault('Preferences', {})['TempDir'] = ''


def _prefsRemoveTray(data):
    """The tray icon and pycron support were removed in 1.43.8"""
    for option in ['ShowTrayIcon', 'MinimizeTrayClose', 'StartMinimized', 'pycronLoc']:
        data.setdefault('Preferences', {}).pop(option, None)


def _prefsLegacyVersion(data):
    """Returns the schema of a preferences file that was written before it
    recorded one, going by the fwbackups version that wrote it"""
    general = data.get('General', {})
    version = general.get('Version', general.get('version', ''))
    if version == '1.43.0':
        return 1
    if version == '1.43.1':
        return 2
    if version == '1.43.2beta1':
        return 3
    if version == '1.43.2beta3':
        return 4
    if version in ['1.43.2rc1', '1.43.2rc2', '1.43.2rc3', '1.43.2', '1.43.3rc1',
                   '1.43.3rc2', '1.43.3rc3', '1.43.3rc4']:
        return 5
    if version == '1.43.3rc5':
        return 6
    if version in ['1.43.3rc6', '1.43.3', '1.43.4']:
        return 7
    if version in ['1.43.5', '1.43.6', '1.43.7']:
        return 8
    # 1.43.8 release candidates and anything we do not know
    return 9


def resignCrontabEntries():
    """Removes every crontab entry that mentions fwbackups-run, then
    schedules the current sets again, as entries marked with our comment"""
    from fwbackups import cron
    # Read the existing crontab
    crontabLines = cron.read()
    # Parse each line and skip any fwbackup-related ones
    cleanedLines = []
    for line in crontabLines:
        # Never clean out comments or whitespace
        if line.is_comment_or_whitespace() or b'fwbackups-run' not in line.get_raw_entry_text():
            cleanedLines.append(line)
    # re-schedule current sets
    for file in sorted(os.listdir(constants.SETLOC)):
        if file.endswith('.conf') and file != 'temporary_config.conf':
            try:
                setConf = BackupSetConf(os.path.join(constants.SETLOC, file))
                crontabLine = cron.crontabLine(*setConf.getCronLineText())
                if not crontabLine.is_parsable():
                    continue
                cleanedLines.append(crontabLine)
            except Exception:
                # set or cron entry text is not parsable, just move on
                continue
    try:  # write cleaned lines
        cron.write(cleanedLines)
    except BaseException:  # write backup
        cron.write(crontabLines)
        raise


PREFS_SCHEMA = Schema(
    'Preferences', 10,
    sections={
        'Preferences': [
            Option('ShowNotifications', 1, BOOLEAN),
            Option('DontShowMe_OldVerWarn', 0, BOOLEAN),
            Option('DontShowMe_ClearLog', 0, BOOLEAN),
            Option('DontShowMe_CronMissing', 0, BOOLEAN),
            Option('TempDir', ''),
            Option('AlwaysShowDebug', 0, BOOLEAN),
        ],
    },
    migrations={
        2: _prefsVerbosity,
        4: _prefsCaseSensitive,
        6: _prefsSignCrontab,
        7: _prefsTempDir,
        8: _prefsRemoveTray,
        9: unescapePercent,
    },
    legacyVersion=_prefsLegacyVersion)


class PrefsConf(Conf):
    """Easy way to read and write a preference configuration file"""
    schema = PREFS_SCHEMA

    def __init__(self, create=False):
        """Opens the user preferences file (at PREFSLOC) and ensures that it is
           valid. If create is True, then a new configuration file will be created
           if none already exists."""
        Conf.__init__(self, constants.PREFSLOC, create)

    def getPreferences(self):
        """Returns a dictionary of all options and their values"""
        return dict(self._data['Preferences'])

    def save(self, options, mergeDefaults=False):
        """Saves a preferences configuration file from the dictionary options.
           Options that are not given get their default value. mergeDefaults
           is no longer needed, and is accepted for older callers."""
        self._replace({'Preferences': options})
