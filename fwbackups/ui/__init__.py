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
import os
import re
import socket
import sys

import gi

import fwbackups
from fwbackups import (
    config,
    cron,
    diagnostics,
    filecopy,
    fwlogger,
    sftp,
    sshclient,
    widgets,
)
from fwbackups.i18n import _

from .. import const as constants
from ..operations import backup
from . import loader

gi.require_version('Gtk', '4.0')
from gi.repository import Gdk, Gio, GLib, Gtk

gi.require_version('Adw', '1')
from gi.repository import Adw

from .log import LogPage
from .onetime import OneTimePage
from .preferences import PreferencesWindow
from .restore import RestoreWindow
from .set_configuration import SetConfigurationWindow
from .sets import SetsPage

# fwbackups 1.42.x scheduled its backups here
SYSTEM_CRONTAB = '/etc/crontab'


def busyCursor(mainwin, insensitive=False):
    """Set busy cursor in mainwin and make it insensitive if selected"""
    mainwin.window.set_cursor(Gtk.gdk.Cursor(Gtk.gdk.WATCH))
    if insensitive:
        mainwin.set_sensitive(False)
    widgets.doGtkEvents()


def normalCursor(mainwin):
    """Set Normal cursor in mainwin and make it sensitive"""
    mainwin.window.set_cursor(None)
    mainwin.set_sensitive(True)
    widgets.doGtkEvents()


def set_text_markup(widget, text):
    """Sets text of a Gtk.Label and sets use_markup=True"""
    widget.set_text(text)
    widget.set_use_markup(True)


class fwbackupsApp(Adw.Application):
    """
    Initialize a new instance.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(
            *args,
            application_id='com.diffingo.fwbackups',
            flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE,
            **kwargs
        )
        GLib.set_application_name(_("fwbackups"))
        GLib.set_prgname("fwbackups")
        self.verbose = False
        self.isSetUp = False
        # The ID of the running operation's notifications, set when it starts. One is
        # enough because the window runs one backup or restore at a time.
        self.notificationID = None
        self.runner = None  # the latest OperationRunner
        self.setup_cli()

    def setup_cli(self):
        NO_SHORT_FORM = 0

        self.add_main_option(
            "version",
            NO_SHORT_FORM,
            GLib.OptionFlags.NONE,
            GLib.OptionArg.NONE,
            "Display application version.",
            None,
        )

        self.add_main_option(
            "verbose",
            ord("v"),
            GLib.OptionFlags.NONE,
            GLib.OptionArg.NONE,
            "Print log messages to console in addition to log file.",
            None,
        )

        self.add_main_option(
            "debug",
            NO_SHORT_FORM,
            GLib.OptionFlags.NONE,
            GLib.OptionArg.NONE,
            "Show debug messages. Implies -v.",
            None,
        )

        self.add_main_option(
            "start-minimized",
            NO_SHORT_FORM,
            GLib.OptionFlags.HIDDEN,
            GLib.OptionArg.NONE,
            "Deprecated flag; exists for backwards compatibility only",
            None,
        )

    def do_command_line(self, command_line):
        options = command_line.get_options_dict().end().unpack()
        if 'verbose' in options:
            self.verbose = 1

        if 'debug' in options:
            self.verbose = 2

        self.do_activate()
        return 0

    def do_startup(self):
        Adw.Application.do_startup(self)
        ui_files = [
            "BugReport.ui",
            "backupset.ui",
            "confirm_dia.ui",
            "error_dia.ui",
            "export_dia.ui",
            "info_dia.ui",
            "main.ui",
            "preferences.ui",
            "restore.ui",
            "warning_dia.ui",
        ]
        self.logPage = LogPage(self)
        self.oneTimePage = OneTimePage(self)
        self.preferencesWindow = PreferencesWindow(self)
        self.restoreWindow = RestoreWindow(self)
        self.setsPage = SetsPage(self)
        self.setConfigurationWindow = SetConfigurationWindow(self)
        # What has the methods for the widgets' signals and the menus' actions
        handlers = [self, self.logPage, self.oneTimePage, self.preferencesWindow, self.restoreWindow, self.setsPage,
                    self.setConfigurationWindow]
        self.ui = loader.UILoader([os.path.join(constants.INSTALL_DIR, "ui/gtk", file) for file in ui_files],
                                  *handlers)

        builder = Gtk.Builder()
        builder.add_from_file(os.path.join(constants.INSTALL_DIR, "ui/gtk", "menus.ui"))
    
        menubar = Gtk.PopoverMenuBar.new_from_model(builder.get_object("menubar"))
        self.ui.menubar_placeholder.append(menubar)

        css_provider = Gtk.CssProvider()
        css_provider.load_from_file(Gio.File.new_for_path(os.path.join(constants.INSTALL_DIR, "ui/gtk", "style.css")))
        display = Gdk.Display.get_default()
        priority = Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        Gtk.StyleContext.add_provider_for_display(display, css_provider, priority)

        menu_map = {
            "new_set1": "<Primary>n",
            "import_sets1": None,
            "export_sets1": None,
            "quit1": "<Control>q",
            "edit_set1": "<Control>e",
            "remove_set1": "<Control>d",
            "duplicate_set1": "<Control><Shift>d",
            "preferences1": "<Control>comma",
            "overview1": "<Control>1",
            "backup_sets1": "<Control>2",
            "one_time_backup1": "<Control>3",
            "log1": "<Control>4",
            "restore1": "<Control>5",
            "about1": None,
            "help1": None,
        }

        scope = "app"
        for action_name, accel in menu_map.items():
            action = Gio.SimpleAction.new(name=action_name)
            handler_name = f"on_{action_name}_activate"
            handler = next((getattr(page, handler_name) for page in handlers if hasattr(page, handler_name)), None)
            if accel is not None:
                self.set_accels_for_action(f"{scope}.{action_name}", [accel])
            if handler is not None:
                action.connect("activate", handler)
            else:
                print(f"skipping connect for signal with missing handler {handler_name}")
            self.add_action(action)

    def do_activate(self):
        """Open the window, or bring it to the front if fwbackups is already running:
        opening the app again or clicking one of its notifications ends up here too."""
        if self.isSetUp:
            # It isn't shown yet if the setup is still asking something
            if self.ui.main.get_visible():
                self.ui.main.present()
            return
        self.isSetUp = True
        win = self.props.active_window
        if not win:
            win = self.ui.main
            win.set_application(self)
        self.runSetup()

    def do_shutdown(self):
        Gtk.Application.do_shutdown(self)

    def _setDefaults(self):
        """Setup default values"""
        if constants.USER != 'root':
            adjustment = self.ui.backupset5NiceScale.get_adjustment()
            adjustment.set_value(0)
            adjustment.set_lower(0)
            adjustment.set_upper(19)
            adjustment.set_step_increment(1)
            adjustment.set_page_increment(5)
            adjustment.set_page_size(0)

            adjustment = self.ui.main3NiceScale.get_adjustment()
            adjustment.set_value(0)
            adjustment.set_lower(0)
            adjustment.set_upper(19)
            adjustment.set_step_increment(1)
            adjustment.set_page_increment(5)
            adjustment.set_page_size(0)

        # Default to page 0..
        self.ui.mainControlNotebook.set_current_page(0)
        self.ui.backupsetControlNotebook.set_current_page(0)
        self.ui.main3ControlNotebook.set_current_page(0)
        self.ui.restoreControlNotebook.set_current_page(0)
        self.ui.main3DestinationTypeNotebook.set_current_page(0)
        self.ui.restore1SourceTypeNotebook.set_current_page(0)
        # Don't show tabs...
        self.ui.mainControlNotebook.set_show_tabs(False)
        self.ui.mainControlNotebook.set_show_tabs(False)
        self.ui.main3ControlNotebook.set_show_tabs(False)
        self.ui.restoreControlNotebook.set_show_tabs(False)
        self.ui.backupset2DestinationTypeNotebook.set_show_tabs(False)
        self.ui.main3DestinationTypeNotebook.set_show_tabs(False)
        self.ui.restore1SourceTypeNotebook.set_show_tabs(False)
        # Default fields...
        self.ui.backupset4IncrementalCheck.set_active(False)
        self.ui.restore1SourceTypeCombobox.set_active(0)
        self.ui.backupset2DestinationTypeCombobox.set_active(0)
        self.ui.backupset2HidePasswordCheck.set_active(True)
        self.ui.main3HidePasswordCheck.set_active(True)
        self.ui.WelcomeLabel.set_markup(_('<b>Welcome</b>, %s') % constants.USER)
        # done in oneTimePage.refresh() #self.ui.main3DestinationTypeCombobox.set_active(0)
        # Default Labels...
        self.setStatus(_('Idle'))
        self.setConfigurationWindow.setup()
        self.setsPage.setup()
        self.oneTimePage.setup()
        self.restoreWindow.setup()
        # Default progressbars...
        self.setsPage.backupProgress.progressbar.set_text(_('Click \'Backup Set Now\' to begin'))
        self.oneTimePage.backupProgress.progressbar.set_text(_('Click \'Start Backup\' to begin'))
        self.ui.restore2RestorationProgress.set_text(_('Click \'Start Restore\' to begin'))
        self.oneTimePage.refresh()

    def setStatus(self, status):
        """Set all status labels and tray icon"""
        set_text_markup(self.ui.main2StatusLabel, status)
        set_text_markup(self.ui.main3StatusLabel, status)
        set_text_markup(self.ui.restore2StatusLabel, status)

    def runSetup(self, widget=None, event=None, minimized=False):
        """Runs when main window is to be shown"""
        # let's pretend we're doing something so we can't quit as we start
        self.operationInProgress = True
        # transient windows
        self.ui.preferences.set_transient_for(self.ui.main)
        self.ui.backupset.set_transient_for(self.ui.main)
        self.ui.restore.set_transient_for(self.ui.main)

        # Step 1: Setup the configuration directory
        try:
            config._setupConf()
        except config.ConfigError as error:
            self.displayInfo(None,
                             _("Could not setup the fwbackups configuration folder"),
                             _("The following error occured: %s") % error)
            sys.exit(1)

        # Step 2: Setup the logger
        try:
            prefs = config.PrefsConf(create=True)
        except config.ValidationError as error:
            print(_("Validation error: %s") % error)
            response = self.displayConfirm(None, _("Preferences could not be read"), _("The preferences file may be corrupted and could not be read by fwbackups. Would you like to initialize a new one from the default values? If not, fwbackups will exit."))
            if response == Gtk.ResponseType.YES:
                # check if file already exists
                prefsBack = '%s.bak' % constants.PREFSLOC
                if os.path.isfile(prefsBack):
                    os.remove(prefsBack)
                # save a backup copy
                os.rename(constants.PREFSLOC, prefsBack)
                # initialize a fresh config
                prefs = config.PrefsConf(create=True)
            else:
                sys.exit(0)
        try:
            self.logger = fwlogger.getLogger()
            # default to info log level
            level = fwlogger.L_INFO
            if self.verbose >= 1:
                # one -v used: print to console
                self.logger.setPrintToo(True)
            if self.verbose >= 2 or int(prefs.get('Preferences', 'AlwaysShowDebug')) == 1:
                # two -v used: use debug log level instead
                level = fwlogger.L_DEBUG
            self.logger.setLevel(level)
            self.logPage.setup()
        except Exception as error:
            self.displayInfo(None,
                             _("Could not setup the logger"),
                             _("The following error occured: %s") % error)
            sys.exit(1)
        # Step 3: See what's available and what's not
        # render icons: about dialog
        appIcon = os.path.join(constants.INSTALL_DIR, 'fwbackups.png')
        if os.path.exists(appIcon):
            Gtk.window_set_default_icon_from_file(appIcon)
        self.statusbar = widgets.StatusBar(self.ui.statusbar1)

        self._setDefaults()
        # Clean up, clean up, everybody do your share...
        if os.path.exists(SYSTEM_CRONTAB) and fwbackups.CheckPermsRead(SYSTEM_CRONTAB):
            with open(SYSTEM_CRONTAB, 'r') as fh:
                crontab = fh.read()
            if re.search('.*fwbackups.*', crontab):
                if int(prefs.get('Preferences', 'DontShowMe_OldVerWarn')) == 0:
                    dontShowMe = self.displayInfo(self.ui.main, _("Previous installation of fwbackups 1.42.x or older detected"), _("Because of certain major changes in fwbackups, your configuration must be imported manually. To do this, run fwbackups as the root user and select <i>File > Import</i> from the menu to import your old configuration.\nIf this action is not completed, the backups from version 1.42.x <b>will not run automatically</b>.\n<i>Tip: The 1.42.x configuration was stored in /etc/fwbackups</i>."), dontShowMe=True)
                    if dontShowMe:
                        prefs.set('Preferences', 'DontShowMe_OldVerWarn', 1)
                if constants.UID == 0:
                    self._cleanSystemCrontab(crontab)

        # Welcome...
        self.operationInProgress = False
        self.logger.logmsg('INFO', _('fwbackups administrator started'))
        self.logger.logmsg('INFO', diagnostics.runtime_summary())
        self.ui.main.show()
        backup.removeLeftoverArchives(self.logger)
        self._checkCronAvailable(prefs)

    def _checkCronAvailable(self, prefs):
        """Warn if cron is not installed, as scheduled backups will not run"""
        if cron.is_available():
            return
        self.logger.logmsg('WARNING', _('cron was not found on this system; scheduled backups will not run'))
        if prefs.getboolean('Preferences', 'DontShowMe_CronMissing'):
            return
        dontShowMe = self.displayWarning(self.ui.main, _("Scheduled backups will not run"), _("A cron daemon was not found on your system. To use scheduled backups, install a cron service (such as cronie) from your package manager and enable it at boot.\n\nYou can still run backups manually."), dontShowMe=True)
        if dontShowMe:
            prefs.set('Preferences', 'DontShowMe_CronMissing', 1)

    def displayInfo(self, parent, primaryText, secondaryText, dontShowMe=False):
        """Wrapper for displaying the confirm dialog"""
        if dontShowMe:
            dontShowMe = self.ui.infoDiaDontShowMeCheck
        dialog = widgets.InfoDia(self.ui.info_dia, parent, self.ui.infoDiaLabel, primaryText, secondaryText, dontShowMe)
        dialog.run()
        if dontShowMe:
            showMe = dontShowMe.get_active()
            dialog.destroy()
            return showMe
        else:
            dialog.destroy()
            return

    def displayError(self, parent, primaryText, secondaryText, details=None):
        """Wrapper for displaying the error dialog. Optional details are shown
        in a collapsed expander."""
        dialog = widgets.ErrorDia(self.ui.error_dia, parent, self.ui.errorDiaLabel, primaryText, secondaryText,
                                  details, self.ui.errorDiaDetailsExpander, self.ui.errorDiaDetailsTextView)
        dialog.run()
        dialog.destroy()

    def displayWarning(self, parent, primaryText, secondaryText, dontShowMe=False):
        """Wrapper for displaying the confirm dialog"""
        if dontShowMe:
            dontShowMe = self.ui.warningDiaDontShowMeCheck
        dialog = widgets.WarningDia(self.ui.warning_dia, parent, self.ui.warningDiaLabel, primaryText, secondaryText, dontShowMe)
        dialog.run()
        if dontShowMe:
            showMe = dontShowMe.get_active()
            dialog.destroy()
            return showMe
        else:
            dialog.destroy()
            return

    def displayConfirm(self, parent, primaryText, secondaryText, dontShowMe=False):
        """Wrapper for displaying the confirm dialog"""
        if dontShowMe:
            dontShowMe = self.ui.confirmDiaDontShowMeCheck
        dialog = widgets.ConfirmDia(self.ui.confirm_dia, parent, self.ui.confirmDiaLabel, primaryText, secondaryText, dontShowMe)
        response = dialog.run()
        if dontShowMe:
            showMe = dontShowMe.get_active()
            dialog.destroy()
            return response, showMe
        else:
            dialog.destroy()
            return response

    ###
    ### WRAPPERS ###
    ###

    def sendNotification(self, event_type, title, body, category='transfer'):
        """
        Trigger an OS notification
        """
        prefs = config.PrefsConf()
        if not prefs.getboolean('Preferences', 'ShowNotifications'):
            return
        notification = Gio.Notification()
        notification.set_title(title)
        notification.set_body(body)
        notification.set_category(category)
        # The notifications of one backup or restore share an ID, so that the one
        # about its end replaces the one about its start. Otherwise GNOME queues it,
        # and when animations are off (such as in a virtual machine), it stays
        # hidden until another notification arrives.
        if event_type in (constants.EventType.BACKUP_STARTED.name, constants.EventType.RESTORE_STARTED.name):
            self.notificationID = GLib.uuid_string_random()
        self.send_notification(self.notificationID, notification)

    def _toggleLocked(self, bool, keepSensitive=()):
        """Toggle locking in the UI"""
        widgets_to_toggle = [
            self.ui.BackupSetsRadioTool,
            self.ui.OneTimeRadioTool,
            self.ui.RestoreToolButton,
            self.ui.backupset, self.ui.restore,
            self.ui.main2VButtonBox, self.ui.main3VButtonBox,
            self.ui.main2Iconview
        ]
        for widget in widgets_to_toggle:
            widget.set_sensitive(not bool)

        actions_to_toggle = [
            "new_set1",
            "import_sets1",
            "export_sets1",
            "backup_sets1",
            "one_time_backup1",
            "restore1",
        ]
        for action_name in actions_to_toggle:
            action = self.lookup_action(action_name)
            action.set_enabled(not bool)

        for widget in keepSensitive:
            widget.set_sensitive(True)

        # these get unlocked on change of selection
        for action_name in ["edit_set1",
                            "duplicate_set1",
                            "remove_set1"]:
            action = self.lookup_action(action_name)
            action.set_enabled(False)

    def help(self):
        """Open the online user manual"""
        import webbrowser
        webbrowser.open_new('http://downloads.diffingo.com/fwbackups/docs/%s-html/' % fwbackups.__version__)

    def hide(self, widget, event=None):
        """Wrapper for closing a window non-destructively"""
        widget.hide()
        return True  # don't kill the window after we call hide()

    def _cleanSystemCrontab(self, crontab):
        """Removes the entries of fwbackups 1.42.x from the system crontab, which
        contains the text crontab. Changes nothing if it can't be backed up."""
        backupPath = SYSTEM_CRONTAB + '.fwbk'
        try:
            filecopy.copy(SYSTEM_CRONTAB, backupPath)
        except Exception as error:  # else the window would not open
            self.displayInfo(self.ui.main, _("A backup of /etc/crontab could not be created"), _("You may wish to edit /etc/crontab manually and remove any fwbackups-related lines."))
            self.logger.logmsg('ERROR', _("Could not create a backup of /etc/crontab; refusing to clean up.") + ' (%s)' % error)
            return
        self.logger.logmsg('INFO', _('Cleaning up /etc/crontab from previous installation of fwbackups'))
        try:
            with open(SYSTEM_CRONTAB, 'w') as fh:
                fh.write(re.sub('.*fwbackups.*', '', crontab))
        except Exception as error:  # whatever it is, don't leave the file cut off
            filecopy.copy(backupPath, SYSTEM_CRONTAB)
            os.remove(backupPath)
            message = _("fwbackups was unable to clean up the system crontab: %s. You may wish to edit /etc/crontab manually and remove any fwbackups-related lines.") % error
            self.displayInfo(self.ui.main, _("Cleanup of the system crontab failed"), message)
            self.logger.logmsg('ERROR', message)

    def regenerateCrontab(self):
        """Regenerates the crontab"""
        self.logger.logmsg('DEBUG', _('Regenerating crontab'))
        self.statusbar.newmessage(_('Please wait... Regenerating crontab'), 10)
        widgets.doGtkEvents()
        # Purge existing fwbackups entries from the crontab
        try:
            originalCronLines = cron.read()
            fwbackupCronLines = cron.clean_fwbackups_entries()
        except FileNotFoundError:
            self.displayWarning(self.ui.main, _("Failed to schedule backups"), _("A cron service was not found on your system, and fwbackups will be unable to schedule backups as a result.\nPlease install a cron service from your package manager and try again."))
            return False
        except cron.CronError as error:
            # Writing without knowing the current entries would discard them
            self.logger.logmsg('ERROR', _("Unable to read the crontab: {error}").format(error=error.value))
            self.displayError(self.ui.main, _("Error reading the crontab"),
                              _("The backup schedule was not updated, because the current crontab could not be read. Your existing crontab entries were not changed.\n\n") + error.value)
            return False
        # Generate the new fwbackups entries
        files = sorted(os.listdir(constants.SETLOC))
        for file in files:
            if file.endswith('.conf') and file != 'temporary_config.conf':
                try:
                    setConf = config.BackupSetConf(os.path.join(constants.SETLOC, file))
                except Exception as error:
                    # Whatever is wrong with this set, still schedule the others. Only
                    # the kind of error is logged: its text can quote the settings.
                    self.logger.logmsg('WARNING', _("Could not parse the configuration for set '%s'") % os.path.splitext(file)[0] + ' (%s)' % type(error).__name__)
                    self.displayError(self.ui.main, _("Could not parse the configuration for set '%s'") % os.path.splitext(file)[0],
                                      _("The set configuration file '%s' failed to validate, so it may not be properly scheduled. Other sets are unaffected by this error.") % file)
                    continue
                setName = setConf.getSetName()
                entry = setConf.getCronLineText()
                try:
                    crontabLine = cron.crontabLine(*entry)
                    if not crontabLine.is_parsable():
                        raise cron.CronError(_("Internal error: generated entry for set '%s' was not parsable. Please submit a bug report.") % setName)
                    fwbackupCronLines.append(crontabLine)
                except Exception as error:
                    self.displayError(self.ui.main, _("Could not schedule automated backups for set '%s'") % setName,
                                      _("fwbackups could not regenerate a crontab entry because an error occured:\n") +
                                      _("%(a)s\n\nThe crontab entry associated with the error was:\n%(b)s") % {'a': error, 'b': entry})
                    continue
                # After all is done, log an message
                self.logger.logmsg('DEBUG', _("Saving set `%s' to the crontab") % setName)
        try:
            # Write the new crontab
            success = cron.write(fwbackupCronLines)
            if not success:
                raise OSError(_("The temporary crontab file could not be written."))
        except Exception as error:
            import traceback
            (etype, evalue, tb) = sys.exc_info()
            tracebackText = ''.join(traceback.format_exception(etype, evalue, tb))
            self.logger.logmsg('WARNING', _("Unable to write new crontab: %s") % tracebackText)
            # Restore backup first, so the crontab is not left empty while the dialog is open
            try:
                cron.write(originalCronLines)
                self.logger.logmsg('INFO', _("A backup of the crontab was restored; the latest changes to the backup schedule not have been saved."))
            except Exception as restoreError:
                self.logger.logmsg('ERROR', _("A backup of the crontab could not be restored: {error}").format(error=restoreError))
            failedCrontab = getattr(error, 'crontab', None)
            self.displayError(self.ui.main, _("Error saving backup schedule to crontab"),
                              _("Changes made to the backup schedule may not have been correctly saved. If you are using custom cron entry for a backup set, verify the values are valid.\n\n") + str(error.args[0] if error.args else error),
                              failedCrontab)

    def main_close(self, widget=None, event=None):
        """Wrapper for quitting"""
        if self.operationInProgress:
            response = self.displayConfirm(self.ui.main,
                                           _("fwbackups is working"),
                                           _("An operation is currently in progress. Would you like to cancel it and quit anyways?"))
            if response == Gtk.ResponseType.YES:
                self.statusbar.newmessage(_('Please wait... Canceling operations'), 10)
                if self.runner is not None and self.runner.operation is not None:
                    self.runner.operation.cancelOperation()
            else:
                return
        sshclient.shutdown()
        import threading
        if len(threading.enumerate()) > 1:
            self.logger.logmsg('INFO', _('fwbackups detected more than one alive threads!'))
        for thread in threading.enumerate()[1:]:
            # FIXME: Figure out how to kill other thread types. For now, just log.
            self.logger.logmsg('CRITICAL', _('Could not close thread %s!') % str(thread))
            self.logger.logmsg('CRITICAL', _('Please submit a bug report and include this message.'))
        # Save set configurations schedule
        self.regenerateCrontab()
        # Shutdown logging & quit the GTK mainloop
        self.logger.logmsg('INFO', _('fwbackups administrator closed'))
        fwlogger.shutdown()
        self.ui.main.destroy()

    # FIXME: When this is run for restore, we should check for write permissions.

    def testConnection(self, parent, progress, host, username, password, port, path):
        """Test connection settings"""
        progress.set_pulse_step(0.02)
        progress.startPulse()
        progress.set_text(_('Creating thread'))
        self.logger.logmsg('DEBUG', _('testConnection(): Creating thread'))
        thread = fwbackups.runFuncAsThread(sftp.testConnection, host, username, password, port, path)
        while thread.retval is None:
            progress.set_text(_('Attempting to connect'))
            widgets.doGtkEvents()
            thread.join(0.01)  # without this, the loop keeps a CPU core busy
        progress.stopPulse()
        progress.set_text('')
        self.logger.logmsg('DEBUG', _('testConnection(): Thread returning with retval %s') % str(thread.retval))
        if thread.retval is True:
            self.displayInfo(parent, _("Success!"), _("fwbackups was able to connect and authenticate on '%s'.") % host)
        elif thread.retval is False:
            self.displayInfo(parent, _("Remote destination is not usable"), _("The folder '%(a)s' on '%(b)s' either does not exist or it is not a folder. Please verify your settings and try again.") % {'a': path, 'b': host})
        elif isinstance(thread.exception, sftp.AuthenticationError):
            self.displayInfo(parent, _("Authentication failed"), _("A connection to '%s' was established, but authentication failed. Please verify the username and password and try again.") % host)
        elif isinstance(thread.exception, socket.timeout):
            self.displayInfo(parent, _("The server '%s' is not responding") % host, _("Please verify your settings and try again."))
        elif isinstance(thread.exception, (socket.gaierror, socket.error)):
            self.displayInfo(parent, _("A connection to '%s' could not be established") % host, _("Error %(a)s: %(b)s") % {'a': type(thread.exception), 'b': str(thread.exception)})
        elif isinstance(thread.exception, sftp.SSHError):
            self.displayInfo(parent, _("A connection to '%s' could not be established") % host, _("Error: %s. Please verify your settings and try again.") % str(thread.exception))
        else:
            self.displayInfo(parent, _("Unexpected error"), thread.traceback or _("An unknown error occurred while testing for connectivity."))

    ###
    ### MENUS ###
    ###

    # FILE MENU
    def on_quit1_activate(self, widget, user_data):
        """Quit entry in menu"""
        return self.main_close(widget)

    # VIEW MENU

    # Switch tabs...  # Switch tabs...  # Switch tabs...
    """It's the same thing over and over so I'll explain here.
    There are the menu callbacks under the View menu to switch to the
    various tabs. Each function is essentially  doing 'When I'm toggled,
    check if I'm sensitive.
     > If yes, switch me to the correct tab.
     > If no, do nothing as I shouldn't be switching!
 """

    def on_overview1_activate(self, widget, user_data):
        if self.ui.OverviewRadioTool.get_property('sensitive') == 1:
            self.ui.mainControlNotebook.set_current_page(0)
            self.ui.OverviewRadioTool.set_active(True)
            return True
        else:
            return False

    def on_backup_sets1_activate(self, widget, user_data):
        if self.ui.BackupSetsRadioTool.get_property('sensitive') == 1:
            self.ui.mainControlNotebook.set_current_page(1)
            self.ui.BackupSetsRadioTool.set_active(True)
            return True
        else:
            return False

    def on_one_time_backup1_activate(self, widget, user_data):
        if self.ui.OneTimeRadioTool.get_property('sensitive') == 1:
            self.ui.mainControlNotebook.set_current_page(2)
            self.ui.OneTimeRadioTool.set_active(True)
            return True
        else:
            return False

    def on_log1_activate(self, widget, user_data):
        if self.ui.LogViewRadioTool.get_property('sensitive') == 1:
            self.ui.mainControlNotebook.set_current_page(3)
            self.ui.LogViewRadioTool.set_active(True)
            return True
        else:
            return False

    def on_RestoreToolButton_clicked(self, widget):
        """Show restore window"""
        self.restoreWindow.open()

    def on_restore1_activate(self, widget, user_data):
        """Show restore window"""
        self.restoreWindow.open()

    def on_OverviewRadioTool_clicked(self, widget):
        self.ui.mainControlNotebook.set_current_page(0)

    def on_BackupSetsRadioTool_clicked(self, widget):
        self.ui.mainControlNotebook.set_current_page(1)

    def on_OneTimeRadioTool_clicked(self, widget):
        self.ui.mainControlNotebook.set_current_page(2)

    def on_LogViewRadioTool_clicked(self, widget):
        self.ui.mainControlNotebook.set_current_page(3)
    # /Switch tabs...  # /Switch tabs...  # /Switch tabs...

    def on_preferences1_activate(self, widget, event=None):
        """Shows preferences"""
        self.preferencesWindow.show()

    # HELP MENU
    def on_about1_activate(self, widget, user_data):
        """Help > About"""
        about = Adw.AboutWindow(transient_for=self.props.active_window,
                                application_name='fwbackups',
                                application_icon='com.diffingo.fwbackups',
                                developer_name='Stewart Adam',
                                comments=_('A feature-rich user backup program'),
                                version=fwbackups.__version__,
                                developers=['Stewart Adam'],
                                documenters=['Stewart Adam'],
                                copyright='© 2005-2026 Stewart Adam',
                                license_type=Gtk.License.GPL_2_0,
                                website="https://github.com/stewartadam/fwbackups",
                                issue_url="https://github.com/stewartadam/fwbackups/issues")
        about.set_transient_for(self.ui.main)
        about.present()

    def on_help1_activate(self, widget, user_data):
        """Help > Help"""
        self.help()


def main(argv):
    app = fwbackupsApp()
    return app.run(argv)
