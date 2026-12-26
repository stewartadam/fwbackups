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
import threading
import time
import traceback
from unittest import mock

import gi

gi.require_version('Gtk', '4.0')
from gi.repository import GLib, Gtk

from fwbackups import config, fwlogger, sftp, ui, widgets
from fwbackups import const as constants
from fwbackups.operations import Progress, Result, backup, restore

source, destination, restored = sys.argv[1:]


def unexpectedDialog(self, parent, primaryText, secondaryText, *args, **kwargs):
    """Stops the test instead of waiting for an answer"""
    raise AssertionError('unexpected dialog: %s: %s' % (primaryText, secondaryText))


realDialogs = {}
for name in ('displayInfo', 'displayError', 'displayWarning', 'displayConfirm'):
    realDialogs[name] = getattr(ui.fwbackupsApp, name)
    setattr(ui.fwbackupsApp, name, unexpectedDialog)


def click(name):
    button = getattr(app.ui, name)
    assert button.is_sensitive(), name + ' is not sensitive'
    button.emit('clicked')


def activate(name):
    action = app.lookup_action(name)
    assert action.get_enabled(), name + ' is not enabled'
    action.activate(None)


def handleEvents():
    while GLib.MainContext.default().iteration(False):
        pass


def waitForThread():
    """Handles events until nothing runs in the background"""
    while threading.active_count() > 1:
        handleEvents()
        time.sleep(0.01)
    handleEvents()


def status():
    return app.ui.main2StatusLabel.get_text()


def expect(actual, expected):
    assert actual == expected, '%r is not %r' % (actual, expected)


@contextlib.contextmanager
def expectDialogs(*titles, answer=False, dontShowMe=False):
    """Fails unless these dialogs are shown, and no others. answer: whether to answer the
    questions with yes. dontShowMe: whether to choose not to see the dialog again"""
    shown = []

    def show(self, parent, primaryText, secondaryText, onClosed=None):
        shown.append(primaryText)
        if onClosed is not None:
            onClosed()

    def ask(self, parent, primaryText, secondaryText, onYes, onNo=None, **kwargs):
        shown.append(primaryText)
        if answer:
            onYes(*([dontShowMe] if 'dontShowMe' in kwargs else []))
        elif onNo is not None:
            onNo()

    with mock.patch.multiple(ui.fwbackupsApp, displayInfo=show, displayError=show, displayWarning=show,
                             displayConfirm=ask):
        yield
    expect(shown, list(titles))


def makeSet():
    activate('new_set1')
    app.ui.backupset1NameEntry.set_text('docs')
    app.ui.backupset1PathsTreeview.get_model().append(['', source])
    app.ui.backupset2LocalFolderEntry.set_text(destination)
    click('backupsetApplyButton')
    expect(app.ui.backupset.get_visible(), False)
    expect(app.ui.TotalSetsLabel.get_text(), '1')


def selectSet(name):
    view = app.ui.main2Iconview
    view.unselect_all()
    for row in view.get_model():
        if row[0] == name:
            view.select_path(row.path)
            return
    raise AssertionError('no set %s' % name)


def backUpSet():
    selectSet('docs')
    click('main2BackupSetNowButton')
    expect(status(), 'Working')
    waitForThread()
    expect(status(), 'Operation complete')
    click('main2FinishBackupButton')
    expect(status(), 'Idle')


def setPath(name):
    return os.path.join(constants.SETLOC, name + '.conf')


def setNames():
    """Returns the names of the sets, after checking that all lists of sets agree"""
    names = [row[0] for row in app.ui.main2Iconview.get_model()]
    expect([row[0] for row in app.ui.restore1SetNameCombobox.get_model()], names)
    expect(app.ui.TotalSetsLabel.get_text(), str(len(names)))
    expect(sorted(os.listdir(constants.SETLOC)), sorted(name + '.conf' for name in names))
    return names


def read(path):
    with open(path) as fh:
        return fh.read()


@contextlib.contextmanager
def choosePath(path):
    """Chooses this path when the user is asked for a file or folder"""
    with mock.patch.object(widgets, 'choosePaths', lambda parent, title, action, onChosen, **kwargs: onChosen([path])):
        yield


def importSet(path):
    with choosePath(path):
        activate('import_sets1')


def removeSet(name):
    selectSet(name)
    with expectDialogs("Delete backup set '%s'?" % name, answer=True):
        activate('remove_set1')


def unchangedSets():
    """Opens and saves sets with all kinds of settings, which must not change them"""
    options = config.BackupSetConf(setPath('docs')).getOptions()
    remote = {'DestinationType': 'remote (ssh)', 'RemoteHost': 'server', 'RemotePort': '2222', 'RemoteUsername': 'me',
              'RemotePassword': config.encodePassword('s\u00e9cret%'), 'RemoteFolder': '/backups'}
    advanced = {'Nice': '5', 'CommandBefore': 'echo "1%"; true', 'CommandAfter': 'date', 'Excludes': '*.bak\n#*#'}
    flipped = {name: '1' if options[name] == '0' else '0' for name in (
        'Enabled', 'Recursive', 'PkgListsToFile', 'DiskInfoToFile', 'BackupHidden', 'SingleFilesystem', 'Sparse',
        'FollowLinks')}
    for entry, custom, changes in (
            ('30 5 * 3 2', False, {'Engine': 'tar', 'OldToKeep': '3.0'}),
            ('* * * * *', False, {'Engine': 'tar.gz', **flipped}),
            ('0 23 * 2-5 1-3', False, {'Engine': 'rsync', 'Incremental': '1', 'OldToKeep': '0.0'}),
            ('0 0 * 1-2,11-12 0-1,5-7', False, {'Engine': 'rsync', 'OldToKeep': '2.0', **remote}),
            ('*/5 1,2 3 4 5', True, {'Engine': 'tar.bz2', **advanced})):
        path = os.path.join(restored, 'case.conf')
        config.BackupSetConf(path, True).save([source, '/other'], {**options, **changes},
                                              {'Custom': custom, 'Entry': entry})
        original = read(path)
        importSet(path)
        expect(read(setPath('case')), original)
        selectSet('case')
        activate('edit_set1')
        expect(app.ui.backupset1NameEntry.get_text(), 'case')
        with expectDialogs("Overwrite settings for set 'case'?", answer=True):
            click('backupsetApplyButton')
        expect(app.ui.backupset.get_visible(), False)
        expect(read(setPath('case')), original)
        removeSet('case')
        os.remove(path)


def setWindow():
    """Uses what reacts to the user in the window of a set"""
    activate('new_set1')
    expect(app.ui.main2Iconview.is_sensitive(), False)
    expect(app.lookup_action('import_sets1').get_enabled(), False)

    with choosePath('/chosen'):
        click('backupset2FolderBrowseButton')
    expect(app.ui.backupset2LocalFolderEntry.get_text(), '/chosen')
    app.ui.backupset4EngineRadio2.set_active(True)
    app.ui.backupset4IncrementalCheck.set_active(True)
    expect(app.ui.backupset4OldToKeepSpin.is_sensitive(), False)
    app.ui.backupset2DestinationTypeCombobox.set_active(1)
    expect(app.ui.backupset2DestinationTypeNotebook.get_current_page(), 1)
    expect(app.ui.backupset4IncrementalCheck.get_active(), False)
    expect(app.ui.backupset4IncrementalCheck.is_sensitive(), False)
    with expectDialogs('Missing information', 'Missing information'):
        click('backupset2TestSettingsButton')
        click('backupsetApplyButton')
    app.ui.backupset2HostEntry.set_text('server')
    app.ui.backupset2UsernameEntry.set_text('me')
    app.ui.backupset2PasswordEntry.set_text('secret')
    app.ui.backupset2RemoteFolderEntry.set_text('/backups')
    app.ui.backupset2PortSpin.set_text('2222')
    with mock.patch.object(sftp, 'testConnection', return_value=True) as test, expectDialogs('Success!'):
        click('backupset2TestSettingsButton')
        waitForThread()
    expect(tuple(str(argument) for argument in test.call_args.args), ('server', 'me', 'secret', '2222', '/backups'))
    app.ui.backupset2HidePasswordCheck.set_active(False)
    expect(app.ui.backupset2PasswordEntry.get_visibility(), True)

    app.ui.MonthOnlyBox.set_active(4)
    app.ui.DaysWeekFromBox1.set_active(1)
    app.ui.DaysWeekFromBox2.set_active(5)
    app.ui.MinutesAll.set_active(True)
    app.ui.HoursAtBox.set_active(7)
    app.ui.backupset4EngineRadio1.set_active(True)
    app.ui.backupset4CompressCheck.set_active(True)
    expect(app.ui.backupset4CompressCombo.get_active(), 0)
    with expectDialogs('Invalid set name', 'Invalid set name'):
        click('backupsetApplyButton')
        app.ui.backupset1NameEntry.set_text('temporary_config')
        click('backupsetApplyButton')
    app.ui.backupset1NameEntry.set_text('docs')
    before = read(setPath('docs'))
    with expectDialogs("Overwrite settings for set 'docs'?", answer=False):
        click('backupsetApplyButton')
    expect(read(setPath('docs')), before)
    app.ui.backupset1NameEntry.set_text('far')
    click('backupsetApplyButton')
    expect(setNames(), ['docs', 'far'])
    far = config.BackupSetConf(setPath('far'))
    expect(far.get('Times', 'Entry'), '* 7 * 5 1-5')
    expect(far.getOptions()['Engine'], 'tar.gz')

    # The manual schedule replaces the easy one
    selectSet('far')
    click('main2EditSetButton')
    app.ui.backupset3ManualConfigExpander.emit('activate')
    expect(app.ui.backupset3EasyConfigTable.get_sensitive(), False)
    expect(app.ui.backupset3ManualConfigTable.get_sensitive(), True)
    app.ui.backupset3EasyConfigExpander.emit('activate')
    expect(app.ui.backupset3EasyConfigTable.get_sensitive(), True)
    app.ui.backupset1NameEntry.set_text('away')
    click('backupsetApplyButton')
    expect(setNames(), ['away', 'docs'])
    removeSet('away')

    activate('new_set1')
    click('backupsetCancelButton')
    expect(app.ui.main2Iconview.is_sensitive(), True)
    expect(setNames(), ['docs'])


def manageSets():
    original = read(setPath('docs'))
    app.ui.main2Iconview.unselect_all()
    for name in ('edit_set1', 'remove_set1', 'duplicate_set1'):
        expect(app.lookup_action(name).get_enabled(), False)
    for name in ('Edit', 'Remove', 'Restore'):
        with expectDialogs('No set has been selected'):
            click('main2%sSetButton' % name)
    with expectDialogs('No set has been selected'):
        click('main2BackupSetNowButton')

    selectSet('docs')
    activate('duplicate_set1')
    expect(setNames(), ['docs', 'docs_copy'])
    expect(read(setPath('docs_copy')), original)
    importSet(setPath('docs'))
    expect(setNames(), ['docs', 'docs1', 'docs_copy'])
    assert "'docs1'" in read(os.path.expanduser('~/crontab'))

    # A set from before version 1.43
    old = os.path.join(restored, 'old.conf')
    with open(old, 'w') as fh:
        fh.write('[paths]\npath1 = /home\n[prefs]\nautotar = 1\nautorpm = 0\ntokeep = 4\nautodiskinfo = 1\n')
    importSet(old)
    conf = config.BackupSetConf(setPath('old'))
    expect(conf.getPaths(), ['/etc', '/home'])
    expect((conf.get('Options', 'OldToKeep'), conf.get('Options', 'PkgListsToFile')), ('4', '0'))

    exported = os.path.join(restored, 'exported')
    os.mkdir(exported)
    dialog = app.ui.export_dia
    with choosePath(exported):
        activate('export_sets1')
        expect(dialog.get_visible(), True)
        with expectDialogs('Sets exported'):
            dialog.response(Gtk.ResponseType.OK)
        expect(dialog.get_visible(), False)
        activate('export_sets1')
        with expectDialogs(*['File Exists'] * 4, 'Sets exported', answer=True):
            dialog.response(Gtk.ResponseType.OK)
    activate('export_sets1')
    dialog.response(Gtk.ResponseType.CANCEL)
    expect(dialog.get_visible(), False)
    expect(sorted(os.listdir(exported)), ['docs.conf', 'docs1.conf', 'docs_copy.conf', 'old.conf'])
    expect(read(os.path.join(exported, 'docs.conf')), original)

    selectSet('old')
    with expectDialogs("Delete backup set 'old'?", answer=False):
        click('main2RemoveSetButton')
    for name in ('old', 'docs1', 'docs_copy'):
        assert name in setNames()
        removeSet(name)
    expect(setNames(), ['docs'])
    selectSet('docs')
    click('main2RestoreSetButton')
    expect(widgets.get_active_text(app.ui.restore1SetNameCombobox), 'docs')
    click('restoreCloseButton')


def browseButtons():
    """Chooses a folder or file with each button for that"""
    for button, entry in (('backupset2FolderBrowseButton', 'backupset2LocalFolderEntry'),
                          ('main3FolderBrowseButton', 'main3LocalFolderEntry'),
                          ('preferencesCustomizeTempDirBrowseButton', 'preferencesCustomizeTempDirEntry'),
                          ('restore1ArchiveBrowseButton', 'restore1ArchiveEntry'),
                          ('restore1BrowseButton', 'restore1DestinationEntry'),
                          ('restore1FolderBrowseButton', 'restore1FolderEntry')):
        previous = getattr(app.ui, entry).get_text()
        with choosePath('/chosen'):
            getattr(app.ui, button).emit('clicked')
        expect(getattr(app.ui, entry).get_text(), '/chosen')
        getattr(app.ui, entry).set_text(previous)
    for page, tree in (('backupset1', 'backupset1PathsTreeview'), ('main3', 'main3Treeview')):
        rows = getattr(app.ui, tree).get_model()
        rows.clear()
        with choosePath('/chosen'):
            for button in ('AddFolderButton', 'AddFileButton'):  # the same path is only added once
                getattr(app.ui, page + button).emit('clicked')
                expect([row[1] for row in rows], ['/chosen'])
        rows.clear()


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
    with mock.patch.object(backup, 'OneTimeBackupOperation', side_effect=backup.OneTimeBackupOperation) as operation:
        click('main3StartBackupButton')
        waitForThread()
    expect(status(), 'Operation complete')

    expect(os.path.exists(constants.ONETIMELOC), False)
    settings = operation.call_args.args[0]
    expect(settings.getPaths(), [source])
    options = settings.getOptions()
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
    waitForThread()
    expect(status(), 'Operation complete')
    click('restoreFinishButton')
    expect(status(), 'Idle')
    expect(app.ui.restore.get_visible(), False)


def savedRestore():
    """Starts a restore that does nothing, and returns the settings it was started with"""
    with mock.patch.object(restore, 'RestoreOperation') as operation:
        operation.return_value.start.return_value = Result.SUCCESS
        operation.return_value.progress = Progress()
        click('restoreStartButton')
        waitForThread()
    expect(status(), 'Operation complete')
    click('restoreFinishButton')
    options = operation.call_args.args[0].getOptions()
    expect(os.path.exists(constants.RESTORELOC), False)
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
        expect(app.ui.restoreStartButton.is_sensitive(), False)
        waitForThread()
    expect(app.ui.restoreStartButton.is_sensitive(), True)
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
            waitForThread()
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
    with choosePath(saved):
        click('LogViewerSaveToFileButton')
    with open(saved) as fh:
        assert 'a new message' in fh.read()

    for answer, cleared in ((False, False), (True, True)):
        with expectDialogs('Clear the old log entries?', answer=answer, dontShowMe=True):
            click('LogViewerClearButton')
        expect('a new message' not in logText(), cleared)
    click('LogViewerClearButton')  # "don't show me again" was chosen, so without asking
    assert 'Log cleared' in logText(), logText()


def messages():
    """The real dialogs: a message waits for the one before, and closing one is an answer"""
    dialog, question, check = app.ui.info_dia, app.ui.confirm_dia, app.ui.infoDiaDontShowMeCheck
    answers = []
    realMethods = {name: realDialogs[name] for name in ('displayInfo', 'displayConfirm')}
    with mock.patch.multiple(ui.fwbackupsApp, **realMethods):
        app.displayInfo(app.ui.main, 'First <title>', 'Text', onClosed=lambda: answers.append('first'))
        app.displayInfo(app.ui.main, 'Second', 'Text', onClosed=answers.append, dontShowMe=True)
        app.displayConfirm(app.ui.main, 'Third', 'Text', onYes=lambda: answers.append('yes'),
                           onNo=lambda: answers.append('no'))
        expect(answers, [])
        expect(app.ui.infoDiaLabel.get_text(), 'First <title>\n\nText')
        expect((dialog.get_visible(), check.get_visible()), (True, False))
        dialog.close()
        expect(answers, ['first'])
        expect(app.ui.infoDiaLabel.get_text(), 'Second\n\nText')
        expect((dialog.get_visible(), check.get_visible(), question.get_visible()), (True, True, False))
        check.set_active(True)
        dialog.response(Gtk.ResponseType.CLOSE)
        expect(answers, ['first', True])
        expect((dialog.get_visible(), question.get_visible()), (False, True))
        question.close()  # without an answer
        expect(answers, ['first', True, 'no'])
        expect(question.get_visible(), False)
        app.displayConfirm(app.ui.main, 'Again', 'Text', onYes=lambda: answers.append('yes'))
        question.response(Gtk.ResponseType.YES)
        expect(answers[3:], ['yes'])

        # Quitting waits for an error about the schedule, but not for older messages
        app.displayInfo(app.ui.main, 'Old', 'Text', onClosed=lambda: answers.append('old'))
        app.messages.closeAll()
        expect(dialog.get_visible(), False)
        app.displayInfo(app.ui.main, 'New', 'Text')
        app.messages.whenClosed(lambda: answers.append('all closed'))
        expect(answers[4:], [])
        dialog.close()
        expect(answers[4:], ['all closed'])

        # Quitting asks once during an operation, and "no" leaves the window open
        app.operationInProgress = True
        for attempt in range(2):
            app.ui.main.close()
        expect(question.get_visible(), True)
        question.response(Gtk.ResponseType.NO)
        expect((question.get_visible(), app.ui.main.get_visible()), (False, True))
        app.operationInProgress = False


def overview():
    activate('overview1')
    expect(app.ui.mainControlNotebook.get_current_page(), 0)


def quitDuringBackup():
    """Leaves only once the backup was cancelled"""
    operation = mock.Mock(progress=Progress())
    mayEnd = threading.Event()
    operation.start.side_effect = lambda: Result.CANCELLED if mayEnd.wait(30) else Result.FAILED
    operation.cancelOperation.side_effect = mayEnd.set
    selectSet('docs')
    with mock.patch.object(backup, 'SetBackupOperation', return_value=operation):
        click('main2BackupSetNowButton')
    with expectDialogs('fwbackups is working', answer=False):
        activate('quit1')
    operation.cancelOperation.assert_not_called()
    app.sendNotification = lambda event, *args, **kwargs: print('last notification:', event, flush=True)
    with expectDialogs('fwbackups is working', answer=True):
        activate('quit1')


def run():
    try:
        for step in (makeSet, backUpSet, unchangedSets, setWindow, manageSets, browseButtons, backUpOnce, restoreSet, restoreSources, preferences, log, messages, overview):
            print('step', step.__name__, flush=True)
            step()
        print('finished', flush=True)
        config.PrefsConf().set('Preferences', 'ShowNotifications', 1)
        quitDuringBackup()
    except BaseException:
        traceback.print_exc()
        app.quit()
    return GLib.SOURCE_REMOVE


app = ui.fwbackupsApp()
GLib.timeout_add(200, run)
sys.exit(app.run(['fwbackups']))
