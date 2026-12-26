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


class ConfigError(Exception):
    """Errors in the configuration file."""

    def __init__(self, value):
        self.value = value

    def __str__(self):
        return repr(self.value)


class ValidationError(Exception):
    """Validation errors in the configuration file."""

    def __init__(self, value):
        self.value = value

    def __str__(self):
        return repr(self.value)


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
            configparser.ConfigParser.read_file(self, _withoutComments(fh))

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
        self._config.importDict(config)

    def _upgrade(self):
        """Changes a file from an older version to the current format"""

    def _errorMessage(self, problem, names=None):
        """Returns the message for a problem found by _validate(). This is
           `sections' if there are missing or unknown sections, `type' if it is
           another kind of file, or else the name of the section with a problem.
           names lists the options that are missing from OPTIONS_SECTION."""
        raise NotImplementedError

    def _validate(self):
        """Validates the configuration file. Ensures all required sections and
           options are present, but does not validate their values."""
        config = self._config.generateDict()
        # Ensure the configuration sections are present
        if set(config) != {'General', *self.SECTIONS}:
            raise ValidationError(self._errorMessage('sections'))
        # Ensure this is really the right kind of configuration file
        if self._config.get('General', 'Type') != self.TYPE:
            raise ValidationError(self._errorMessage('type'))
        if set(config['General']) != {'Type', 'Version'}:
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
            self._config.importDict({'General': general, **sections})
            self._validate()

    def get(self, section, option):
        """Returns value stored in option of section."""
        return self._config.get(section, option)

    def getOptions(self):
        """Returns a dictionary of all options and their values"""
        return self._config.generateDict(sections=[self.OPTIONS_SECTION])[self.OPTIONS_SECTION]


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

    def _upgrade(self):
        """
        Import old configurations. Only runs if not current version.
        """
        try:
            oldVersion = self._config.get('General', 'Version')
        except BaseException:  # old config which was non-case sensitive
            oldVersion = self._config.get('General', 'version')
        # Only if it's a version mismatch should we import...
        # Skip further checks if the configuration file matches the current version
        if fwbackups.__version__ == oldVersion:
            return True
        # The code below is an effective "else". The configuration file is not newer
        # than the current version and it is not equal to the current version, so
        # therefore it is older and an import needs to be done.

        # This lets us do what needs to be done for version X and _above_
        fromHereUp = False
        # --------------------------------------------------------
        # oldest first, newest last in for the order of IF clauses
        # --------------------------------------------------------
        # The cron format changed in beta2 or beta3?
        # sparse, excludes and niceness options added in 1.43.0rc3
        # followlinks option added in 1.43.1
        if oldVersion == '1.43' or oldVersion.startswith('1.43.0') or fromHereUp:
            fromHereUp = True
            cron = self._config.get('Times', 'entry').split(' ')
            tempCron = cron[:5]
            tempCron.append('fwbackups-run')
            self._config.set('Times', 'entry', ' '.join(tempCron))
            self._config.set('Options', 'excludes', '')
            self._config.set('Options', 'nice', 0)
            self._config.set('Options', 'sparse', 0)
            self._config.set('Options', 'followlinks', 0)
        # Excludes became newline-separated in 1.43.2
        # Support for remote destinations was added
        # Import in 1.43.1 for followlinks was messed up
        if oldVersion == '1.43.1' or fromHereUp:
            fromHereUp = True
            if not self._config.has_option('Options', 'followlinks'):
                self._config.set('Options', 'followlinks', 0)
            self._config.set('Options', 'destinationtype', 'local')
            self._config.set('Options', 'remotehost', '')
            self._config.set('Options', 'remoteport', 22)
            self._config.set('Options', 'remoteusername', '')
            self._config.set('Options', 'remotepassword', '')
            self._config.set('Options', 'remotefolder', '')
        # Configuration file option names became case-sensitive in 1.43.2rc1
        # Beta 1 accidentally had version as '1.43.2' and there was no 1.43.2beta2
        # So the '1.43.2' version check below is targeting beta1, not the final.
        # This is why has_option is used before each option rename
        if oldVersion in ['1.43.2beta3', '1.43.2'] or fromHereUp:
            fromHereUp = True
            # For each option in each section, the lowercase option is read, written
            # to the case-sensitive equivalent, then the lowercase option is removed
            for option in self._config.options('Paths'):
                if not self._config.has_option('Paths', option):
                    self._config.set('Paths', option.title(), self._config.get('Paths', option))
                    self._config.remove_option('Paths', option.lower())
            for option in ['Version', 'Type']:
                if not self._config.has_option('General', option):
                    self._config.set('General', option, self._config.get('General', option.lower()))
                    self._config.remove_option('General', option.lower())
            for option in ['Custom', 'Entry']:
                if not self._config.has_option('Times', option):
                    self._config.set('Times', option, self._config.get('Times', option.lower()))
                    self._config.remove_option('Times', option.lower())
            for option in ['Enabled', 'CommandBefore', 'CommandAfter', 'OldToKeep',
                           'DestinationType', 'Destination', 'Recursive',
                           'PkgListsToFile', 'DiskInfoToFile', 'BackupHidden',
                           'Engine', 'Sparse', 'Nice', 'Excludes', 'FollowLinks',
                           'RemoteHost', 'RemotePort', 'RemoteUsername',
                           'RemotePassword', 'RemoteFolder']:
                if not self._config.has_option('Options', option):
                    self._config.set('Options', option, self._config.get('Options', option.lower()))
                    self._config.remove_option('Options', option.lower())
        # Incremental backups was added in 1.43.2rc2
        if oldVersion == '1.43.2rc1' or fromHereUp:
            fromHereUp = True
            if not self._config.has_option('Options', 'Incremental'):
                self._config.set('Options', 'Incremental', 0)
        # Nothing for these versions, but keep doing the below
        if oldVersion in ['1.43.2rc2', '1.43.2rc3'] or fromHereUp:
            fromHereUp = True
            # Remote password was obuscated in 1.43.3rc1
        if oldVersion == '1.43.2' or fromHereUp:
            fromHereUp = True
            self._config.set('Options', 'RemotePassword', encodePassword(self._config.get('Options', 'RemotePassword')))
        # Nothing for these versions, but keep doing the below
        # However, there was a typo ("Sparce" vs "Sparse") in the upgrade procedures
        # of previous versions, leaving a lowercase "sparce" key in the config
        if oldVersion in ['1.43.3rc1', '1.43.3rc2'] or fromHereUp:
            fromHereUp = True
            if self._config.has_option("Options", "sparce"):
                self._config.remove_option("Options", "sparce")

        if oldVersion in ['1.43.3rc3', '1.43.3rc4', '1.43.3rc5', '1.43.3rc6'] \
          or oldVersion.startswith(('1.43.3', '1.43.4', '1.43.5', '1.43.6', '1.43.7')) \
          or oldVersion in ['1.43.8-rc1', '1.43.8-rc2'] \
          or fromHereUp:
            fromHereUp = True
            # default migrating to cross-filesystem to preserve original behavior
            self._config.set('Options', 'SingleFilesystem', 0)

        if oldVersion in ['1.43.8-rc3']:
            # No config changes to migrate, but apply future migrations
            fromHereUp = True

        # Now that the configuration file been imported, reset the version option
        self._config.set("General", "Version", fwbackups.__version__)
        return True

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


class RestoreConf(_TemporarySettingsFile):
    """Easy way to read and write a restore configuration file"""
    TYPE = 'Restore'
    SECTIONS: ClassVar = {
        'Options': {
            'SourceType': 'local',
            'Source': constants.USERHOME,
            'Destination': constants.USERHOME,
            'RemoteHost': '',
            'RemotePort': '',
            'RemoteUsername': '',
            'RemotePassword': '',
            'RemoteSource': '',
        },
    }

    def _errorMessage(self, problem, names=None):
        return {
            'sections': _("Restore configuration failed to pass section validation"),
            'type': _("'%(a)s' is not a restore configuration file.") % {'a': self.path},
            'General': _("Configuration section 'General' in the restore configuration file failed to validate"),
            'Options': _("Configuration section 'Options' in the restore configuration file failed to validate: Missing options '%s'") % names,
        }[problem]

    def save(self, options, mergeDefaults=False):
        """Saves a restore configuration file from the dictionary options. See
           _save() for what happens to missing options and errors."""
        self._save({'Options': options}, mergeDefaults)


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
           if none already exists."""
        super().__init__(constants.PREFSLOC, create)

    def _errorMessage(self, problem, names=None):
        return {
            'sections': _("Preferences failed to pass section validation"),
            'type': _("'{path}' is not a fwbackups preferences file.").format(path=self.path),
            'General': _("Configuration section 'General' in the preferences file failed to validate"),
            'Preferences': _("Configuration section 'Options' in the preferences file failed to validate: Missing options '%s'") % names,
        }[problem]

    def _upgrade(self):
        """Changes a file from an older version to the current format"""
        self.__import()
        # Not done in __import() because it skips files that are already marked
        # with the current version, and those may not have this option yet
        if self._config.has_section('Preferences') and not self._config.has_option('Preferences', 'DontShowMe_CronMissing'):
            self._config.set('Preferences', 'DontShowMe_CronMissing', 0)

    def __import(self):
        """Import old configurations. Only runs if not current version"""
        try:
            oldVersion = self._config.get('General', 'Version')
        except BaseException:  # old config from beta3
            oldVersion = self._config.get('General', 'version')
        # only if it's a version mismatch should we import
        if oldVersion == fwbackups.__version__:
            return True
        # This lets us do what needs to be done for version X and _above_
        fromHereUp = False
        # just make it add stuff from next
        # remember, preferences first started in 1.43.0 final
        if oldVersion == '1.43.0' or fromHereUp:
            fromHereUp = True
        # I added log verbosity overrides, pycron support (win32), network warning
        # (don't show me) in 1.43.2beta1
        if oldVersion == '1.43.1' or fromHereUp:
            fromHereUp = True
            self._config.set('Preferences', 'alwaysshowdebug', 0)
            self._config.set('Preferences', 'pycronloc', 'C:\\Program Files\\pycron')
            self._config.set('Preferences', 'dontshowme_netconnectunresponsive', 0)
        # just do the other stuff
        if oldVersion == '1.43.2beta1' or fromHereUp:
            fromHereUp = True
        # There was no 1.43.2beta2
        if oldVersion == '1.43.2beta3' or fromHereUp:
            fromHereUp = True
            # we forgot to add the 1.43.2beta2 if clause in 1.43.2beta3
            if not self._config.has_option('Preferences', 'minimizetrayclose'):
                self._config.set('Preferences', 'minimizetrayclose', 0)
            if not self._config.has_option('Preferences', 'startminimized'):
                self._config.set('Preferences', 'startminimized', 0)
            # An earlier attempt that failed further down has already renamed some
            for option in ['Version', 'Type']:
                if self._config.has_option('General', option.lower()):
                    self._config.set('General', option, self._config.get('General', option.lower()))
                    self._config.remove_option('General', option.lower())
            for option in ['ShowTrayIcon', 'MinimizeTrayClose', 'StartMinimized',
                           'ShowNotifications', 'DontShowMe_OldVerWarn',
                           'DontShowMe_ClearLog', 'DontShowMe_NetConnectUnresponsive',
                           'pycronLoc', 'AlwaysShowDebug']:
                if self._config.has_option('Preferences', option.lower()):
                    self._config.set('Preferences', option, self._config.get('Preferences', option.lower()))
                    self._config.remove_option('Preferences', option.lower())
            # --
            self._config.remove_option('Preferences', 'DontShowMe_NetConnectUnresponsive')
        # just do stuff below
        if oldVersion in ['1.43.2rc1', '1.43.2rc2', '1.43.2rc3', '1.43.2', '1.43.3rc1',
                          '1.43.3rc2', '1.43.3rc3', '1.43.3rc4'] or fromHereUp:
            fromHereUp = True
        if oldVersion == '1.43.3rc5' or fromHereUp:
            fromHereUp = True
            # In 1.43.3rc5 we added an "# autogenerated" comment to any of the crontab
            # entries fwbackups generates to distinguish them. This removes any
            # fwbackups-related entries for the last time so that new entries can be
            # generated with the comment.
            #
            # This allows us to remove only entries specificially generated by
            # fwbackups, and keep entries with "fwbackups-run" that we did not
            # generate.
            from fwbackups import cron
            # Without cron there are no entries to clean, and none can be added
            if cron.is_available():
                self.__rescheduleSets(cron)
        if oldVersion in ['1.43.3rc6', '1.43.3', '1.43.4'] or fromHereUp:
            fromHereUp = True
            self._config.set("Preferences", "TempDir", "")
        if oldVersion in ['1.43.5', '1.43.6', '1.43.7'] or fromHereUp:
            fromHereUp = True
            for option in ['ShowTrayIcon', 'MinimizeTrayClose', 'StartMinimized', 'pycronLoc']:
                self._config.remove_option('Preferences', option)

        self._config.set("General", "Version", fwbackups.__version__)
        return True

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
