"""
Drives the real window: makes a set, backs it up, runs a one-time backup and
restores the set. test_window.py runs this in a process of its own, with a
throwaway home folder and an X server.

Usage: window_smoke.py SOURCE_FOLDER DESTINATION_FOLDER RESTORE_FOLDER
"""
import contextlib
import os
import socket
import sys
import traceback
from unittest import mock

import gi

gi.require_version('Gtk', '4.0')
from gi.repository import GLib, Gtk

from fwbackups import config, fwlogger, sftp, ui, widgets
from fwbackups import const as constants
from fwbackups.operations import Result, restore

source, destination, restored = sys.argv[1:]


def unexpectedDialog(self, parent, primaryText, secondaryText, *args, **kwargs):
    """Stops the test instead of waiting for an answer"""
    raise AssertionError('unexpected dialog: %s: %s' % (primaryText, secondaryText))


for name in ('displayInfo', 'displayError', 'displayWarning', 'displayConfirm'):
    setattr(ui.fwbackupsApp, name, unexpectedDialog)


def click(name):
    button = getattr(app.ui, name)
    assert button.is_sensitive(), name + ' is not sensitive'
    button.emit('clicked')


def activate(name):
    action = app.lookup_action(name)
    assert action.get_enabled(), name + ' is not enabled'
    action.activate(None)


def status():
    return app.ui.main2StatusLabel.get_text()


def expect(actual, expected):
    assert actual == expected, '%r is not %r' % (actual, expected)


def makeSet():
    activate('new_set1')
    app.ui.backupset1NameEntry.set_text('docs')
    app.backupset1PathView.add([source], [])
    app.ui.backupset2LocalFolderEntry.set_text(destination)
    click('backupsetApplyButton')
    expect(app.ui.backupset.get_visible(), False)
    expect(app.ui.TotalSetsLabel.get_text(), '1')


def backUpSet():
    view = app.ui.main2Iconview
    view.select_path(view.get_model().get_path(view.get_model().get_iter_first()))
    click('main2BackupSetNowButton')
    expect(status(), 'Operation complete')
    click('main2FinishBackupButton')
    expect(status(), 'Idle')


def backUpOnce():
    activate('one_time_backup1')
    app.ui.main3Treeview.get_model().append(['', source])
    click('main3NextButton')
    app.ui.main3DestinationTypeCombobox.set_active(1)
    app.ui.main3HostEntry.set_text('server')
    app.ui.main3UsernameEntry.set_text('me')
    app.ui.main3PasswordEntry.set_text('secret')
    app.ui.main3PortSpin.set_text('2222')
    app.ui.main3RemoteFolderEntry.set_text('/backups')
    app.ui.main3DestinationTypeCombobox.set_active(0)
    app.ui.main3LocalFolderEntry.set_text(destination)
    click('main3NextButton')
    expect(app.ui.main3NextButton.get_visible(), False)
    click('main3BackButton')
    expect(app.ui.main3StartBackupButton.get_visible(), False)
    click('main3NextButton')
    app.ui.main3CompressCheck.set_active(True)
    app.ui.main3CompressCombo.set_active(1)
    app.ui.main3SparseCheck.set_active(True)
    app.ui.main3PkgListsToFileCheck.set_active(False)
    app.ui.main3NiceScale.set_value(3)
    app.ui.main3ExcludesTextview.get_buffer().set_text('*.bak\n#*#')
    click('main3StartBackupButton')
    expect(status(), 'Operation complete')

    conf = config.OneTimeConf(constants.ONETIMELOC)
    expect(conf.getPaths(), [source])
    options = conf.getOptions()
    expected = {
        'DestinationType': 'local', 'Destination': destination, 'RemoteHost': 'server', 'RemoteUsername': 'me',
        'RemotePort': '2222', 'RemoteFolder': '/backups', 'Engine': 'tar.bz2', 'Sparse': '1',
        'PkgListsToFile': '0', 'Incremental': '0', 'Nice': '3', 'Excludes': '*.bak\n#*#'}
    expect({name: str(options[name]) for name in expected}, expected)
    expect(config.decodePassword(options['RemotePassword']), 'secret')

    click('main3FinishButton')
    expect(status(), 'Idle')
    expect(app.ui.main3ControlNotebook.get_current_page(), 0)
    expect(len(app.ui.main3Treeview.get_model()), 0)
    expect(app.ui.main3CompressCheck.get_active(), False)
    expect(app.ui.main3DestinationTypeCombobox.get_active(), 0)


def restoreSet():
    activate('restore1')
    expect(widgets.get_active_text(app.ui.restore1SetNameCombobox), 'docs')
    app.ui.restore1DestinationEntry.set_text(restored)
    click('restoreStartButton')
    expect(status(), 'Operation complete')
    click('restoreFinishButton')
    expect(status(), 'Idle')
    expect(app.ui.restore.get_visible(), False)


@contextlib.contextmanager
def expectDialogs(*titles):
    """Fails unless these dialogs are shown, and no others"""
    shown = []

    def show(self, parent, primaryText, secondaryText, *args, **kwargs):
        shown.append(primaryText)

    with mock.patch.multiple(ui.fwbackupsApp, displayInfo=show, displayError=show):
        yield
    expect(shown, list(titles))


def savedRestore():
    """Starts a restore that does nothing, and returns the settings it was started with"""
    with mock.patch.object(restore, 'RestoreOperation') as operation:
        operation.return_value.start.return_value = Result.SUCCESS
        operation.return_value.getProgress.return_value = [0, 0, 0, '']
        click('restoreStartButton')
    expect(status(), 'Operation complete')
    click('restoreFinishButton')
    options = config.RestoreConf(constants.RESTORELOC).getOptions()
    options['RemotePassword'] = config.decodePassword(options['RemotePassword'])
    return {name: str(value) for name, value in options.items()}


def restoreSources():
    noServer = {'RemoteHost': '', 'RemotePort': '', 'RemoteUsername': '', 'RemotePassword': '', 'RemoteSource': ''}
    server = {'RemoteHost': 'server', 'RemotePort': '2222', 'RemoteUsername': 'me', 'RemotePassword': 'secret'}
    entries = {'Host': 'server', 'Username': 'me', 'Password': 'secret'}

    for sourceType, entry, value, name in ((1, 'restore1ArchiveEntry', '/backups/a.tar.gz', 'local archive'),
                                           (2, 'restore1FolderEntry', '/backups/folder', 'local folder')):
        activate('restore1')
        app.ui.restore1SourceTypeCombobox.set_active(sourceType)
        app.ui.restore1DestinationEntry.set_text(restored)
        with expectDialogs('Restore source'):
            click('restoreStartButton')
        if sourceType == 1:
            app.ui.restore1ArchiveEntry.set_text('/backups/a.zip')
            with expectDialogs('Wrong file type'):
                click('restoreStartButton')
        getattr(app.ui, entry).set_text(value)
        expect(savedRestore(), {'SourceType': name, 'Source': value, 'Destination': restored, **noServer})

    for sourceType, name in ((3, 'remote archive (SSH)'), (4, 'remote folder (SSH)')):
        activate('restore1')
        app.ui.restore1SourceTypeCombobox.set_active(sourceType)
        app.ui.restore1DestinationEntry.set_text(restored)
        with expectDialogs('Missing information', 'Missing information'):
            click('restoreStartButton')
            click('restore1TestSettingsButton')
        for field, value in entries.items():
            getattr(app.ui, 'restore1%sEntry' % field).set_text(value)
        app.ui.restore1PortSpin.set_text('2222')
        app.ui.restore1PathEntry.set_text('/backups/a.tar')
        expect(savedRestore(), {'SourceType': name, 'Source': os.path.join(restored, 'a.tar'), 'Destination': restored,
                                'RemoteSource': '/backups/a.tar', **server})

    # A set on a server
    local = config.BackupSetConf(os.path.join(constants.SETLOC, 'docs.conf'))
    options = local.getOptions()
    options.update({'DestinationType': 'remote (ssh)', 'RemoteFolder': '/backups', **server,
                    'RemotePassword': config.encodePassword('secret')})
    path = os.path.join(constants.SETLOC, 'far.conf')
    config.BackupSetConf(path, True).save([source], options, {'Entry': '0 0 * * *', 'Custom': False})
    app.ui.restore1SetNameCombobox.append_text('far')
    activate('restore1')
    names = ['Backup-far-2026-01-02_03-04.tar', 'Backup-far-2026-02-03_04-05.tar.gz', 'unrelated']
    connection = mock.Mock(), mock.Mock(**{'listdir.return_value': names})
    with mock.patch.object(sftp, 'connect', return_value=connection) as connect:
        app.ui.restore1SetNameCombobox.set_active(1)
    expect(tuple(str(argument) for argument in connect.call_args.args), ('server', 'me', 'secret', '2222'))
    app.ui.restore1SetDateCombobox.set_active(1)  # the newest is first
    app.ui.restore1DestinationEntry.set_text(restored)
    expect(savedRestore(), {'SourceType': 'set', 'Source': os.path.join(restored, names[0]), 'Destination': restored,
                            'RemoteSource': '/backups/' + names[0], **server})

    for error, title in ((FileNotFoundError('missing'), 'Previous backups could not be found'),
                         (socket.gaierror('no such host'), "A connection to 'server' could not be established"),
                         (ValueError('odd'), 'Unexpected error')):
        activate('restore1')
        with mock.patch.object(sftp, 'connect', side_effect=error), expectDialogs(title):
            app.ui.restore1SetNameCombobox.set_active(1)
        expect(app.ui.restore1SetDateCombobox.is_sensitive(), True)
        click('restoreCloseButton')
        expect(app.ui.restore.get_visible(), False)
    os.remove(path)


def preferences():
    activate('preferences1')
    expect(app.ui.preferencesShowNotificationsCheck.get_active(), True)
    app.ui.preferencesShowNotificationsCheck.set_active(False)
    app.ui.preferencesAlwaysShowDebugCheck.set_active(True)
    expect(app.logger.getEffectiveLevel(), fwlogger.L_DEBUG)
    app.ui.preferencesCustomizeTempDirCheck.set_active(True)
    app.ui.preferencesCustomizeTempDirEntry.set_text(restored)
    config.PrefsConf().set('Preferences', 'DontShowMe_ClearLog', 1)
    click('preferencesResetDontShowMeButton')
    click('preferencesCloseButton')
    expect(app.ui.preferences.get_visible(), False)

    prefs = config.PrefsConf().getPreferences()
    expected = {'ShowNotifications': '0', 'AlwaysShowDebug': '1', 'TempDir': restored, 'DontShowMe_ClearLog': '0'}
    expect({name: str(prefs[name]) for name in expected}, expected)

    # Opening and closing the window again changes nothing
    activate('preferences1')
    expect(app.ui.preferencesShowNotificationsCheck.get_active(), False)
    expect(app.ui.preferencesCustomizeTempDirEntry.get_text(), restored)
    click('preferencesCloseButton')
    expect(config.PrefsConf().getPreferences(), prefs)

    activate('preferences1')
    app.ui.preferencesAlwaysShowDebugCheck.set_active(False)
    expect(app.logger.getEffectiveLevel(), fwlogger.L_INFO)
    app.ui.preferencesCustomizeTempDirCheck.set_active(False)
    expect(app.ui.preferencesCustomizeTempDirEntry.is_sensitive(), False)
    click('preferencesCloseButton')
    expect(config.PrefsConf().get('Preferences', 'TempDir'), '')


def handleEvents():
    while GLib.MainContext.default().iteration(False):
        pass


def logText():
    handleEvents()
    buffer = app.ui.LogViewerTextview.get_buffer()
    return buffer.get_text(*buffer.get_bounds(), False)


def log():
    activate('log1')
    app.logger.logmsg('INFO', 'a new message')
    assert 'a new message' in logText(), logText()
    click('LogViewerRefreshButton')
    assert 'a new message' in logText(), logText()

    saved = os.path.join(restored, 'saved.log')
    with mock.patch.object(widgets, 'saveFilename', return_value=saved):
        click('LogViewerSaveToFileButton')
    with open(saved) as fh:
        assert 'a new message' in fh.read()

    for answer, cleared in ((Gtk.ResponseType.NO, False), (Gtk.ResponseType.YES, True)):
        with mock.patch.object(ui.fwbackupsApp, 'displayConfirm', return_value=(answer, True)):
            click('LogViewerClearButton')
        expect('a new message' not in logText(), cleared)
    click('LogViewerClearButton')  # "don't show me again" was chosen, so without asking
    assert 'Log cleared' in logText(), logText()


def overview():
    activate('overview1')
    expect(app.ui.mainControlNotebook.get_current_page(), 0)


def run():
    try:
        for step in (makeSet, backUpSet, backUpOnce, restoreSet, restoreSources, preferences, log, overview):
            print('step', step.__name__, flush=True)
            step()
        print('finished', flush=True)
        activate('quit1')
    except BaseException:
        traceback.print_exc()
        app.quit()
    return GLib.SOURCE_REMOVE


app = ui.fwbackupsApp()
GLib.timeout_add(200, run)
sys.exit(app.run(['fwbackups']))
