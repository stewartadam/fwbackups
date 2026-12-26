"""
Drives the real window: makes a set, backs it up, runs a one-time backup and
restores the set. test_window.py runs this in a process of its own, with a
throwaway home folder and an X server.

Usage: window_smoke.py SOURCE_FOLDER DESTINATION_FOLDER RESTORE_FOLDER
"""
import os
import sys
import traceback
from unittest import mock

import gi

gi.require_version('Gtk', '4.0')
from gi.repository import GLib, Gtk

from fwbackups import config, ui, widgets
from fwbackups import const as constants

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
    app.ui.restore1DestinationEntry.set_text(restored)
    click('restoreStartButton')
    expect(status(), 'Operation complete')
    click('restoreFinishButton')
    expect(app.ui.restore.get_visible(), False)


def preferences():
    activate('preferences1')
    app.ui.preferencesAlwaysShowDebugCheck.set_active(True)
    click('preferencesCloseButton')
    expect(app.ui.preferences.get_visible(), False)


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
        for step in (makeSet, backUpSet, backUpOnce, restoreSet, preferences, log, overview):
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
