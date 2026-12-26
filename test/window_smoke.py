"""
Drives the real window: makes a set, backs it up, runs a one-time backup and
restores the set. test_window.py runs this in a process of its own, with a
throwaway home folder and an X server.

Usage: window_smoke.py SOURCE_FOLDER DESTINATION_FOLDER RESTORE_FOLDER
"""
import sys
import traceback

from gi.repository import GLib

from fwbackups import ui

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
    app.main3PathView.add([source], [])
    app.ui.main3LocalFolderEntry.set_text(destination)
    while app.ui.main3NextButton.get_visible():
        click('main3NextButton')
    click('main3StartBackupButton')
    expect(status(), 'Operation complete')
    click('main3FinishButton')
    expect(app.ui.main3ControlNotebook.get_current_page(), 0)


def restoreSet():
    activate('restore1')
    app.ui.restore1DestinationEntry.set_text(restored)
    click('restoreStartButton')
    expect(status(), 'Operation complete')
    click('restoreFinishButton')
    expect(app.ui.restore.get_visible(), False)


def otherPages():
    activate('preferences1')
    app.ui.preferencesAlwaysShowDebugCheck.set_active(True)
    click('preferencesCloseButton')
    expect(app.ui.preferences.get_visible(), False)
    activate('log1')
    click('LogViewerRefreshButton')
    activate('overview1')
    expect(app.ui.mainControlNotebook.get_current_page(), 0)


def run():
    try:
        for step in (makeSet, backUpSet, backUpOnce, restoreSet, otherPages):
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
