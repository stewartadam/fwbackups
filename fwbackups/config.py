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
Configuration classes for fwbackups
"""
import base64
import configparser
import contextlib
import os
import re
import shutil
import sys
import tempfile
from typing import ClassVar

import fwbackups
from fwbackups.i18n import _

from . import const as constants


class ConfigError(fwbackups.fwbackupsError):
    """Errors in the configuration file."""


class ValidationError(fwbackups.fwbackupsError):
    """Validation errors in the configuration file."""


def encodePassword(password):
    """Returns the form in which a password is stored in configuration files"""
    return base64.b64encode(password.encode('utf-8')).decode('ascii')


def decodePassword(encoded):
    """Returns the password from the form that encodePassword() returned"""
    return base64.b64decode(encoded).decode('utf-8')


def _setupConf():
    """Setup the configuration directory"""
    for directory in [constants.LOC, constants.SETLOC]:
        if not os.path.exists(directory):
            try:
                os.mkdir(directory, 0o700)
            except OSError as error:
                raise ConfigError(_("Could not create configuration folder `%s':") % error)
                sys.exit(1)
        # Passwords that are base64-encoded are stored, so make sure they are secure
        if (constants.LINUX or constants.DARWIN) and os.stat(constants.LOC).st_mode != 16832:
            os.chmod(constants.LOC, 0o700)
        if not fwbackups.CheckPerms(directory):
            raise ConfigError(_("You do not have read and write permissions on folder `%s'.") % directory)
            sys.exit(1)
    # Can have a password in it. Versions before 1.45.0 left it behind after a restore.
    # The folder is writable, so if this fails it isn't worth refusing to start.
    with contextlib.suppress(OSError):
        os.remove(constants.RESTORELOC)


class _PercentInterpolation(configparser.BasicInterpolation):
    """Lets values contain any `%'. It is stored as `%%', which is how
       ConfigParser reads it back. Files from fwbackups 1.43.7 and older, or
       edited by hand, can have a single `%' that ConfigParser refuses to read;
       those values are returned as they are in the file."""

    def before_get(self, parser, section, option, value, defaults):
        try:
            return super().before_get(parser, section, option, value, defaults)
        except configparser.InterpolationError:
            return value

    def before_set(self, parser, section, option, value):
        return value.replace('%', '%%')


def _withoutComments(lines):
    """Yields the lines of a configuration file that are not comments. The
       ConfigParser class sees a comment in any line that starts with `#' or `;',
       even when it is an exclusion such as `#*#'. When writing a value with
       several lines, it puts a tab before each line after the first, so lines
       with a tab that belong to the exclusions are not comments."""
    inExcludes = False
    for line in lines:
        isComment = line.lstrip().startswith(('#', ';'))
        if isComment and not (inExcludes and line.startswith('\t')):
            continue
        # Indented and blank lines don't start a new option or section
        if not line[0].isspace():
            # The name was in lowercase until 1.43.2
            inExcludes = re.split('[=:]', line)[0].strip().lower() == 'excludes'
        yield line


class ConfigFile(configparser.ConfigParser):
    """A more sane implementation of the ConfigParser objects. It commits any
       changes to files immediately, except inside a transaction(), which
       commits them all at once.

       If create is True and the configuration file does not exist, an empty file
       will be created."""

    def __init__(self, conffile, create=False):
        # _withoutComments() takes care of the comments
        configparser.ConfigParser.__init__(self, comment_prefixes=(), interpolation=_PercentInterpolation())
        self.__inTransaction = False
        self.__writePending = False
        # Renders options case-sensitive
        configparser.ConfigParser.optionxform = self.optionxform
        # conffile is a unicode string - make sure to encode() when appropriate
        self.__conffile = conffile
        if create and not os.path.exists(self.__conffile):
            fh = open(self.__conffile, 'w', encoding='UTF-8')
            fh.close()
        self.read()

    def optionxform(self, option):
        """This function overrides ConfigParser.optionxorm so that options are case
           sensitive"""
        return str(option)

    def readfp(self, fp, filename=None):
        """Overrides the ConfigParser readfp function to call read()"""
        self.read()

    def read(self):
        """Read and parse the configuration file's data."""
        with open(self.__conffile, 'r', encoding="UTF-8") as fh:
            configparser.ConfigParser.read_file(self, _withoutComments(fh), str(self.__conffile))

    def generateDict(self, sections=None):
        """Dumps the configuration settings into a multi-level dictionary object.
           If sections are specified (as a list), only the dicts for those sections
           will be generated and returned."""
        config = {}
        if not sections:
            sections = self.sections()
        for section in sections:
            config[section] = {}
            for option in self.options(section):
                config[section][option] = self.get(section, option)
        return config

    def importDict(self, dictobject):
        """Imports configuration settings from a multi-level dictionary object"""
        # In the loops, the set() method from parent class ConfigParser should be
        # used to avoid doing many consecutive writes. A final write() operation
        # is performed at the end to commit the changes.
        for section in list(dictobject.keys()):
            if not isinstance(dictobject[section], dict):
                raise ValueError(_("Key %s of is not a dictionary of options") % section)
            elif not self.has_section(section):
                configparser.ConfigParser.add_section(self, section)
            for option, value in list(dictobject[section].items()):
                configparser.ConfigParser.set(self, section, option, str(value))
        # Write _once_ at the end once all changes are imported
        self.write()

    @contextlib.contextmanager
    def transaction(self):
        """Commits all changes made in a `with' block at once, when it ends. If
           anything in the block or the write itself fails, neither the file nor
           the values in this object change."""
        self.__inTransaction = True
        self.__writePending = False
        try:
            yield
            self.__inTransaction = False
            if self.__writePending:
                self.write()
        except BaseException:
            self.__clear()
            self.read()
            raise
        finally:
            self.__inTransaction = False

    def __clear(self):
        """Forget all sections, without writing the change"""
        for section in self.sections():
            configparser.ConfigParser.remove_section(self, section)

    def clear(self):
        """Remove all sections, then save."""
        self.__clear()
        self.write()

    def write(self):
        """Write the text representation to the configuration file. The file is
           replaced only once the new one is complete, so a failure (such as a
           full disk) leaves the previous file intact."""
        if self.__inTransaction:
            self.__writePending = True
            return
        # Keep a symlinked configuration file a symlink
        conffile = os.path.realpath(self.__conffile)
        # Must not end in .conf, or it could be mistaken for a set
        fd, tempPath = tempfile.mkstemp(prefix='.save-', suffix='.tmp', dir=os.path.dirname(conffile))
        try:
            with open(fd, 'w', encoding="UTF-8") as fh:
                configparser.ConfigParser.write(self, fh)
                fh.flush()
                os.fsync(fh.fileno())
            if os.path.exists(conffile):
                shutil.copymode(conffile, tempPath)
            os.replace(tempPath, conffile)
        except BaseException:
            os.remove(tempPath)
            raise

    def get(self, section, option, *, raw=False, vars=None, fallback=configparser._UNSET):
        """Returns a Unicode object of the value stored in option of section"""
        value = configparser.ConfigParser.get(self, section, option, raw=raw, vars=vars, fallback=fallback)
        return value

    def set(self, section, prop, value):
        """Set a value in a given section and save."""
        configparser.ConfigParser.set(self, section, prop, str(value))
        self.write()
        return True

    def remove_option(self, sectname, optionname):
        """Remove a property & it's value, then save."""
        configparser.ConfigParser.remove_option(self, sectname, optionname)
        self.write()
        return True

    def add_section(self, sectname):
        """Add a section and save."""
        configparser.ConfigParser.add_section(self, sectname)
        self.write()
        return True

    def remove_section(self, sectname):
        """Remove a section and save."""
        configparser.ConfigParser.remove_section(self, sectname)
        self.write()
        return True


class _SettingsFile:
    """What the configuration files have in common. Each kind of file is a
       subclass that declares what is in it; nothing else lists the options."""

    # The value of `Type' in the General section
    TYPE = None
    # The sections besides General, in the order in which they are written, with
    # the options that each must have and their values in a new file
    SECTIONS: ClassVar = {}
    # The section that getOptions() returns
    OPTIONS_SECTION = 'Options'
    # Options that a file may lack, as files from before the option was added do
    NOT_REQUIRED = ()
    # The steps that bring a file from an older version up to date, oldest first.
    # A file records how many of them it has had, so only add steps at the end.
    # Each is the method that makes the change, after a pattern for the versions
    # from before that was recorded whose files need this step and all the ones
    # after it. New steps have None instead of a pattern: every file that does not
    # record a number needs them.
    UPGRADES = ()
    # The option with that number. It would fit better in the General section, or in
    # a section of its own, but 1.44.0 and older refuse files with an unknown
    # section or with anything besides Type and Version in General: after going back
    # to one of them, every set would fail to open and no scheduled backup would run.
    # They ignore unknown options in OPTIONS_SECTION, so it is there, and
    # getOptions() leaves it out because it is not a setting.
    #
    # The Version in General can't replace it. Files from development builds, or
    # from before and after a change without a new version, have the same Version
    # but not the same options.
    SCHEMA_OPTION = 'SchemaVersion'

    def __init__(self, path, create=False):
        """Opens the configuration file at path and ensures that it is valid. If
           create is True, then a new configuration file will be created if there
           is none."""
        self.path = path
        self._config = ConfigFile(path, create)
        if not self._config.sections() and create:
            self._initialize()
        else:
            # If required, makes changes to the configuration files of previous
            # versions. A failed upgrade must not leave a half-upgraded file.
            with self._config.transaction():
                self._upgrade()
                # Validates the configuration according to the current specification
                self._validate()

    def _initialize(self):
        """Initializes a basic configuration file with default values"""
        config = {'General': {'Version': fwbackups.__version__, 'Type': self.TYPE}}
        config.update(self.SECTIONS)
        self._config.importDict(self._withSchemaVersion(config))

    def _upgrade(self):
        """Changes a file from an older version to the current format"""
        # Option names were in lowercase until 1.43.2beta3
        name = 'Version' if self._config.has_option('General', 'Version') else 'version'
        version = self._config.get('General', name)
        number = self._config.get(self.OPTIONS_SECTION, self.SCHEMA_OPTION, fallback='')
        done = int(number) if number.isdecimal() else self._firstUpgrade(version)
        for versions, step in self.UPGRADES[done:]:
            step(self)
        if version != fwbackups.__version__:
            self._config.set('General', 'Version', fwbackups.__version__)
        # A file from a newer version keeps its higher number. If the section is
        # missing, _validate() says so.
        if self.UPGRADES and (not number.isdecimal() or done < len(self.UPGRADES)) and self._config.has_section(self.OPTIONS_SECTION):
            self._config.set(self.OPTIONS_SECTION, self.SCHEMA_OPTION, len(self.UPGRADES))

    def _withSchemaVersion(self, sections):
        """Returns sections with the number of steps in UPGRADES, for a file that
           needs none of them. Kinds of files without steps have no number."""
        if not self.UPGRADES:
            return sections
        options = {**sections[self.OPTIONS_SECTION], self.SCHEMA_OPTION: len(self.UPGRADES)}
        return {**sections, self.OPTIONS_SECTION: options}

    @classmethod
    def _firstUpgrade(cls, version):
        """Returns the number of the first of the UPGRADES that a file from
           version needs, if the file does not record a number"""
        for number, (versions, step) in enumerate(cls.UPGRADES):
            if versions is None or re.fullmatch(versions, version):
                return number
        return len(cls.UPGRADES)

    def _renameLowercase(self, section, options):
        """Renames options that are still in lowercase"""
        for option in options:
            if self._config.has_option(section, option.lower()):
                # An earlier attempt that failed may have renamed some already
                if not self._config.has_option(section, option):
                    self._config.set(section, option, self._config.get(section, option.lower()))
                self._config.remove_option(section, option.lower())

    def _errorMessage(self, problem, names=None):
        """Returns the message for a problem found by _validate(). This is
           `sections' if there are missing sections, `type' if it is
           another kind of file, or else the name of the section with a problem.
           names lists the options that are missing from OPTIONS_SECTION."""
        raise NotImplementedError

    def _validate(self):
        """Validates the configuration file. Ensures all required sections and
           options are present, but does not validate their values."""
        config = self._config.generateDict()
        # Ensure the configuration sections are present. Anything unknown is accepted
        # here and in the General section, so that later versions can add to them.
        if not {'General', *self.SECTIONS} <= set(config):
            raise ValidationError(self._errorMessage('sections'))
        # Ensure this is really the right kind of configuration file
        if self._config.get('General', 'Type') != self.TYPE:
            raise ValidationError(self._errorMessage('type'))
        if not {'Type', 'Version'} <= set(config['General']):
            raise ValidationError(self._errorMessage('General'))
        for section, defaults in self.SECTIONS.items():
            if section == self.OPTIONS_SECTION:
                # Unknown options are accepted
                missing = sorted(set(defaults) - set(config[section]) - set(self.NOT_REQUIRED))
                if missing:
                    raise ValidationError(self._errorMessage(section, ', '.join(missing)))
            # A section without defaults can hold anything, such as the paths
            elif defaults and set(config[section]) != set(defaults):
                raise ValidationError(self._errorMessage(section))

    def _save(self, sections, mergeDefaults):
        """Replaces the configuration by the options in sections. If that fails or
           the result is not valid, the previous configuration is kept and an error
           is raised. If mergeDefaults is True, options that are not in sections
           get their default value."""
        with self._config.transaction():
            # Start from a blank configuration
            self._config.clear()
            if mergeDefaults:
                self._initialize()
            general = {'Type': self.TYPE, 'Version': fwbackups.__version__}
            self._config.importDict(self._withSchemaVersion({'General': general, **sections}))
            self._validate()

    def get(self, section, option):
        """Returns value stored in option of section."""
        return self._config.get(section, option)

    def getOptions(self):
        """Returns a dictionary of all options and their values"""
        options = self._config.generateDict(sections=[self.OPTIONS_SECTION])[self.OPTIONS_SECTION]
        # Not a setting
        options.pop(self.SCHEMA_OPTION, None)
        return options


class _TemporarySettingsFile(_SettingsFile):
    """A configuration file that only hands settings to the next operation"""

    def __init__(self, path, create=False):
        """Opens the configuration file at path and ensures that it is valid. If
           create is True or the file is empty, it is replaced by a new one."""
        self.path = path
        self._config = ConfigFile(path, create)
        if not self._config.sections() or create:
            # Remove existing config if it exists
            if os.path.exists(path):
                os.remove(path)
                self._config = ConfigFile(path, True)
            # Initialize the defaults from our now-clean config
            self._initialize()
        # Validates the configuration according to the current specification
        self._validate()


class _PathsMixin:
    """For configuration files with a list of paths to backup"""

    def getPaths(self):
        """Return all the paths, sorted alphabetically, in the configuration"""
        return sorted(self._config.get('Paths', name) for name in self._config.options('Paths'))

    @staticmethod
    def _pathOptions(paths):
        """Returns the options of the Paths section for a list of paths"""
        return {f'Path{number}': path for number, path in enumerate(sorted(paths))}


# The options of a set that one-time backups have too
_BACKUP_OPTIONS = {
    'DestinationType': 'local',
    'Destination': constants.USERHOME,
    'Recursive': 1,
    'PkgListsToFile': 1,
    'DiskInfoToFile': 0,
    'BackupHidden': 1,
    'Incremental': 0,
    'Engine': 'tar',
    'Sparse': 0,
    'Nice': 0,
    'Excludes': '',
    'FollowLinks': 0,
    'RemoteHost': '',
    'RemotePort': '',
    'RemoteUsername': '',
    'RemotePassword': '',
    'RemoteFolder': '',
}


class BackupSetConf(_PathsMixin, _SettingsFile):
    """Easy way to read and write a backup set configuration file"""
    TYPE = 'Set'
    SECTIONS: ClassVar = {
        'Paths': {},
        # 12AM daily
        'Times': {
            'Custom': False,
            'Entry': '0 0 * * *',
        },
        'Options': {
            'Enabled': 1,
            'CommandBefore': '',
            'CommandAfter': '',
            'OldToKeep': 1,
            **_BACKUP_OPTIONS,
            'SingleFilesystem': 1,
        },
    }
    NOT_REQUIRED = ('SingleFilesystem',)

    def _errorMessage(self, problem, names=None):
        return {
            'sections': _("Set '%s' failed to pass section validation") % self.getSetName(),
            'type': _("'%(a)s' is not a set configuration file.") % {'a': self.path},
            'General': _("Configuration section 'General' in the set configuration '%s' failed to validate") % self.getSetName(),
            'Times': _("Configuration section 'Times' in the set configuration '%s' failed to validate") % self.getSetName(),
            'Options': _("Configuration section 'Options' in set configuration '%(a)s' failed to validate: Missing options '%(b)s'") % {'a': self.getSetName(), 'b': names},
        }[problem]

    def getSetName(self):
        """Returns the set name being used"""
        return os.path.basename(os.path.splitext(self.path)[0])

    def _addNiceAndExcludes(self):
        """The cron format changed in 1.43.0beta2 or beta3. The sparse, excludes
           and niceness options were added in 1.43.0rc3, followlinks in 1.43.1."""
        entry = self._config.get('Times', 'entry').split(' ')[:5] + ['fwbackups-run']
        self._config.set('Times', 'entry', ' '.join(entry))
        self._config.set('Options', 'excludes', '')
        self._config.set('Options', 'nice', 0)
        self._config.set('Options', 'sparse', 0)
        self._config.set('Options', 'followlinks', 0)

    def _addRemoteDestinations(self):
        """Remote destinations were added in 1.43.2. The upgrade to 1.43.1 could
           leave out followlinks."""
        if not self._config.has_option('Options', 'followlinks'):
            self._config.set('Options', 'followlinks', 0)
        self._config.set('Options', 'destinationtype', 'local')
        self._config.set('Options', 'remotehost', '')
        self._config.set('Options', 'remoteport', 22)
        self._config.set('Options', 'remoteusername', '')
        self._config.set('Options', 'remotepassword', '')
        self._config.set('Options', 'remotefolder', '')

    def _makeCaseSensitive(self):
        """Option names became case-sensitive in 1.43.2rc1"""
        self._renameLowercase('General', ['Version', 'Type'])
        self._renameLowercase('Times', ['Custom', 'Entry'])
        self._renameLowercase('Options', ['Enabled', 'CommandBefore', 'CommandAfter', 'OldToKeep',
                                          'DestinationType', 'Destination', 'Recursive',
                                          'PkgListsToFile', 'DiskInfoToFile', 'BackupHidden',
                                          'Engine', 'Sparse', 'Nice', 'Excludes', 'FollowLinks',
                                          'RemoteHost', 'RemotePort', 'RemoteUsername',
                                          'RemotePassword', 'RemoteFolder'])

    def _addIncremental(self):
        """Incremental backups were added in 1.43.2rc2"""
        if not self._config.has_option('Options', 'Incremental'):
            self._config.set('Options', 'Incremental', 0)

    def _encodeRemotePassword(self):
        """The remote password was obscured in 1.43.3rc1"""
        self._config.set('Options', 'RemotePassword', encodePassword(self._config.get('Options', 'RemotePassword')))

    def _removeSparce(self):
        """A typo in earlier upgrades left an option `sparce' in the file"""
        self._config.remove_option('Options', 'sparce')

    def _addSingleFilesystem(self):
        """SingleFilesystem was added in 1.43.8-rc3. Older sets keep crossing
           filesystems, as they always did."""
        self._config.set('Options', 'SingleFilesystem', 0)

    UPGRADES = (
        (r'1\.43|1\.43\.0.*', _addNiceAndExcludes),
        (r'1\.43\.1', _addRemoteDestinations),
        # 1.43.2beta1 called itself 1.43.2, and there was no 1.43.2beta2. The
        # final 1.43.2 has nothing left to rename.
        (r'1\.43\.2beta3|1\.43\.2', _makeCaseSensitive),
        (r'1\.43\.2rc1', _addIncremental),
        (r'1\.43\.2rc[23]', _encodeRemotePassword),
        (r'1\.43\.3rc[12]', _removeSparce),
        (r'1\.43\.[3-7].*|1\.43\.8-rc[12]', _addSingleFilesystem),
    )

    def getCronLineText(self):
        """Returns the cron line in text form"""
        try:
            entry = self._config.get('Times', 'Entry').split(' ')[:5]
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
        """Saves a set configuration file from the dictionaries options and times,
           as well as paths which is a list of paths to backup. See _save() for
           what happens to missing options and errors."""
        self._save({'Paths': self._pathOptions(paths), 'Options': options, 'Times': times}, mergeDefaults)


class OneTimeConf(_PathsMixin, _TemporarySettingsFile):
    """Easy way to read and write a one-time backup configuration file"""
    TYPE = 'OneTime'
    SECTIONS: ClassVar = {
        'Paths': {},
        'Options': _BACKUP_OPTIONS,
    }

    def _errorMessage(self, problem, names=None):
        return {
            'sections': _("One-time configuration failed to pass section validation"),
            'type': _("'%(a)s' is not a one-time configuration file.") % {'a': self.path},
            'General': _("Configuration section 'General' in the one-time configuration file failed to validate"),
            'Options': _("Configuration section 'Options' in the one-time backup configuration file failed to validate: Missing options '%s'") % names,
        }[problem]

    def save(self, paths, options, mergeDefaults=False):
        """Saves a one-time configuration file from the dictionary options as well
           as paths which is a list of paths to backup. See _save() for what
           happens to missing options and errors."""
        self._save({'Paths': self._pathOptions(paths), 'Options': options}, mergeDefaults)


class RestoreSettings:
    """What to restore, from where and to which folder. This is only kept in
       memory, so that the password of a server isn't left on the disk."""
    OPTIONS = ('SourceType', 'Source', 'Destination', 'RemoteHost', 'RemotePort',
               'RemoteUsername', 'RemotePassword', 'RemoteSource')

    def __init__(self, options):
        """options is a dictionary with a value for each of the OPTIONS. As in a
           set, RemotePassword is what encodePassword() returned, and spaces around
           a value don't count: they are easily copied along with a server's name."""
        missing = [option for option in self.OPTIONS if option not in options]
        if missing:
            raise ValidationError(_("These settings are missing: %s") % ', '.join(missing))
        self._options = {option: value.strip() if isinstance(value, str) else value for option, value in options.items()}

    def getOptions(self):
        """Returns a dictionary of all options and their values"""
        return dict(self._options)


class PrefsConf(_SettingsFile):
    """Easy way to read and write a preference configuration file"""
    TYPE = 'Preferences'
    SECTIONS: ClassVar = {
        'Preferences': {
            'ShowNotifications': 1,
            'DontShowMe_OldVerWarn': 0,
            'DontShowMe_ClearLog': 0,
            'DontShowMe_CronMissing': 0,
            'TempDir': '',
            'AlwaysShowDebug': 0,
        },
    }
    OPTIONS_SECTION = 'Preferences'
    NOT_REQUIRED = ('TempDir',)

    def __init__(self, create=False):
        """Opens the user preferences file (at PREFSLOC) and ensures that it is
           valid. If create is True, then a new configuration file will be created
           if none already exists. Raises ValidationError if it is damaged."""
        try:
            super().__init__(constants.PREFSLOC, create)
        except (configparser.Error, UnicodeDecodeError) as error:
            raise ValidationError(str(error)) from error

    def _errorMessage(self, problem, names=None):
        return {
            'sections': _("Preferences failed to pass section validation"),
            'type': _("'{path}' is not a fwbackups preferences file.").format(path=self.path),
            'General': _("Configuration section 'General' in the preferences file failed to validate"),
            'Preferences': _("Configuration section 'Options' in the preferences file failed to validate: Missing options '%s'") % names,
        }[problem]

    def _addLogOptions(self):
        """Log verbosity overrides, pycron support (win32) and the network warning
           (don't show me) were added in 1.43.2beta1"""
        self._config.set('Preferences', 'alwaysshowdebug', 0)
        self._config.set('Preferences', 'pycronloc', 'C:\\Program Files\\pycron')
        self._config.set('Preferences', 'dontshowme_netconnectunresponsive', 0)

    def _makeCaseSensitive(self):
        """Option names became case-sensitive after 1.43.2beta3, which also forgot
           to add the tray options"""
        for option in ['minimizetrayclose', 'startminimized']:
            if not self._config.has_option('Preferences', option):
                self._config.set('Preferences', option, 0)
        self._renameLowercase('General', ['Version', 'Type'])
        self._renameLowercase('Preferences', ['ShowTrayIcon', 'MinimizeTrayClose', 'StartMinimized',
                                              'ShowNotifications', 'DontShowMe_OldVerWarn',
                                              'DontShowMe_ClearLog', 'DontShowMe_NetConnectUnresponsive',
                                              'pycronLoc', 'AlwaysShowDebug'])
        self._config.remove_option('Preferences', 'DontShowMe_NetConnectUnresponsive')

    def _signCrontabEntries(self):
        """In 1.43.3rc5 we added an "# autogenerated" comment to any of the crontab
           entries fwbackups generates to distinguish them. This removes any
           fwbackups-related entries for the last time so that new entries can be
           generated with the comment.

           This allows us to remove only entries specificially generated by
           fwbackups, and keep entries with "fwbackups-run" that we did not
           generate."""
        from fwbackups import cron
        # Without cron there are no entries to clean, and none can be added
        if cron.is_available():
            self.__rescheduleSets(cron)

    def _addTempDir(self):
        """The temporary folder became a preference in 1.43.5"""
        self._config.set('Preferences', 'TempDir', '')

    def _removeTrayOptions(self):
        """The tray icon and pycron support were removed in 1.43.8"""
        for option in ['ShowTrayIcon', 'MinimizeTrayClose', 'StartMinimized', 'pycronLoc']:
            self._config.remove_option('Preferences', option)

    def _addCronMissing(self):
        """The warning that cron is missing was added after 1.43.8-rc4 without a
           new version number, so files from that version can have it or not"""
        if self._config.has_section('Preferences') and not self._config.has_option('Preferences', 'DontShowMe_CronMissing'):
            self._config.set('Preferences', 'DontShowMe_CronMissing', 0)

    # Preferences first started in 1.43.0 final
    UPGRADES = (
        (r'1\.43\.[01]', _addLogOptions),
        (r'1\.43\.2beta[13]', _makeCaseSensitive),
        (r'1\.43\.2(rc[123])?|1\.43\.3rc[1-5]', _signCrontabEntries),
        (r'1\.43\.3(rc6)?|1\.43\.4', _addTempDir),
        (r'1\.43\.[567]', _removeTrayOptions),
        (None, _addCronMissing),
    )

    def __rescheduleSets(self, cron):
        """Replaces all crontab entries that run fwbackups-run, even unmarked
        ones, with newly generated entries. Other entries are kept as they are."""
        # Read the existing crontab
        crontabLines = cron.read()
        # Parse each line and skip any fwbackup-related ones
        cleanedLines = []
        for line in crontabLines:
            # Never clean out comments or whitespace. The text is bytes, as the
            # crontab may use any encoding
            if line.is_comment_or_whitespace() or b'fwbackups-run' not in line.get_raw_entry_text():
                cleanedLines.append(line)
        # re-schedule current sets
        files = sorted(os.listdir(constants.SETLOC))
        for file in files:
            if file.endswith('.conf') and file != 'temporary_config.conf':
                try:
                    setPath = os.path.join(constants.SETLOC, file)
                    setConf = BackupSetConf(setPath)
                    entry = setConf.getCronLineText()
                    crontabLine = cron.crontabLine(*entry)
                    if not crontabLine.is_parsable():
                        continue
                    cleanedLines.append(crontabLine)
                except Exception:
                    # set or cron entry text is not parsable, just move on
                    continue
        try:  # write cleaned lines
            if not cron.write(cleanedLines):
                raise ConfigError(_("The temporary crontab file could not be written."))
        except BaseException:  # write backup
            cron.write(crontabLines)
            raise

    def getboolean(self, section, option):
        """Returns the value of option in section as True or False."""
        return self._config.getboolean(section, option)

    def getPreferences(self):
        """Returns a dictionary of all options and their values"""
        return self.getOptions()

    def set(self, section, option, value):
        """Sets the value of option in section."""
        return self._config.set(section, option, str(value))

    def save(self, options, mergeDefaults=False):
        """Saves a preferences configuration file from the dictionary options. See
           _save() for what happens to missing options and errors."""
        self._save({'Preferences': options}, mergeDefaults)


def readPreferences():
    """For backups that must run even if the preferences can't be read: returns a
       dictionary of all preferences and None, or if the file is damaged, the default
       preferences and the error. The damaged file is left alone."""
    defaults = PrefsConf.SECTIONS[PrefsConf.OPTIONS_SECTION]
    try:
        return {**defaults, **PrefsConf(create=True).getPreferences()}, None
    except (ValidationError, OSError) as error:
        return dict(defaults), error
