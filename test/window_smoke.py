"""
Drives the real window: makes a set, backs it up, runs a one-time backup and
restores the set. test_window.py runs this in a process of its own, with a
throwaway home folder and an X server.

Usage: window_smoke.py SOURCE_FOLDER DESTINATION_FOLDER RESTORE_FOLDER
"""
import contextlib
import dataclasses
import logging
import operator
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

from fwbackups import capabilities, config, sftp, ui, widgets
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


def widget(name):
    """Returns the widget with this name, such as main3Destination.browseButton"""
    return operator.attrgetter(name)(app.ui)


def click(name):
    button = widget(name)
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


def descendants(parent):
    child = parent.get_first_child()
    while child:
        yield child
        yield from descendants(child)
        child = child.get_next_sibling()


def checkPathRow(view):
    handleEvents()
    assert any(isinstance(cell, Gtk.Label) and cell.get_text() == source and cell.get_tooltip_text() == source
               for cell in descendants(view))
    theme = Gtk.IconTheme.get_for_display(view.get_display())
    icon = widgets.get_access_icon_for_path(source)
    expect(icon, 'object-select-symbolic')
    assert theme.has_icon(icon), icon
    assert any(isinstance(cell, Gtk.Image) and cell.get_icon_name() == icon for cell in descendants(view))


def makeSet():
    activate('new_set1')
    app.ui.backupset1NameEntry.set_text('docs')
    with choosePath(source):
        click('backupset1AddFolderButton')
    checkPathRow(app.ui.backupset1PathsTreeview)
    app.ui.backupset2Destination.localFolderEntry.set_text(destination)
    click('backupsetApplyButton')
    expect(app.ui.backupset.get_visible(), False)
    expect(app.ui.TotalSetsLabel.get_text(), '1')


def selectSet(name):
    selection = app.ui.main2Iconview.get_model()
    for index, item in enumerate(selection):
        if item.get_string() == name:
            selection.set_selected(index)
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
    names = [item.get_string() for item in app.ui.main2Iconview.get_model()]
    expect([row.get_string() for row in app.ui.restore1SetNameCombobox.get_model()], names)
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
    remote = {'destinationType': 'remote (ssh)', 'remoteHost': 'server', 'remotePort': 2222, 'remoteUsername': 'me',
              'remotePassword': 's\u00e9cret%', 'remoteFolder': '/backups'}
    advanced = {'nice': 5, 'commandBefore': 'echo "1%"; true', 'commandAfter': 'date', 'excludes': ['*.bak', '', '#*#', '/home/*/cache/**.log']}
    # Except incremental, which needs the engine rsync
    flipped = {field.name: not getattr(options, field.name) for field in dataclasses.fields(options)
               if field.type is bool and field.name != 'incremental'}
    for entry, custom, changes in (
            ('30 5 * 3 2', False, {'engine': 'tar', 'oldToKeep': 3}),
            ('* * * * *', False, {'engine': 'tar.gz', **flipped}),
            ('0 23 * 2-5 1-3', False, {'engine': 'rsync', 'incremental': True, 'oldToKeep': 0}),
            ('0 0 * 1-2,11-12 0-1,5-7', False, {'engine': 'rsync', 'oldToKeep': 2, **remote}),
            ('0 1 * 1 2', False, {'engine': 'tar.zst', 'oldToKeep': 1}),
            ('*/5 1,2 3 4 5', True, {'engine': 'tar.bz2', **advanced})):
        path = os.path.join(restored, 'case.conf')
        config.BackupSetConf(path, True).save([source, '/other'], dataclasses.replace(options, **changes),
                                              config.SetTimes(custom=custom, entry=entry))
        original = read(path)
        importSet(path)
        expect(read(setPath('case')), original)
        selectSet('case')
        activate('edit_set1')
        expect(app.ui.backupset1NameEntry.get_text(), 'case')
        expect(app.ui.backupset5AdvancedOptions.wildcardWarning.get_visible(), 'excludes' in changes)
        with expectDialogs("Overwrite settings for set 'case'?", answer=True):
            click('backupsetApplyButton')
        expect(app.ui.backupset.get_visible(), False)
        expect(read(setPath('case')), original)
        removeSet('case')
        os.remove(path)


def setWindow():
    """Uses what reacts to the user in the window of a set"""
    before = setNames()
    activate('new_set1')
    expect(setNames(), before)  # nothing is stored until it is saved
    expect(app.ui.main2Iconview.is_sensitive(), False)
    expect(app.lookup_action('import_sets1').get_enabled(), False)

    with choosePath('/chosen'):
        click('backupset2Destination.browseButton')
    expect(app.ui.backupset2Destination.localFolderEntry.get_text(), '/chosen')
    app.ui.backupset4Options.copyRadio.set_active(True)
    app.ui.backupset4Options.incrementalCheck.set_active(True)
    expect(app.ui.backupset4OldToKeepSpin.is_sensitive(), False)
    app.ui.backupset2Destination.typeCombobox.set_selected(1)
    expect(app.ui.backupset2Destination.notebook.get_current_page(), 1)
    expect(app.ui.backupset4Options.incrementalCheck.get_active(), True)  # it also works over SSH
    expect(app.ui.backupset4Options.incrementalCheck.is_sensitive(), True)
    with expectDialogs('Missing information', 'Missing information'):
        click('backupset2Destination.server.testButton')
        click('backupsetApplyButton')
    app.ui.backupset2Destination.server.hostEntry.set_text('server')
    app.ui.backupset2Destination.server.usernameEntry.set_text('me')
    app.ui.backupset2Destination.server.passwordEntry.set_text('secret')
    app.ui.backupset2Destination.server.folderEntry.set_text('/backups')
    app.ui.backupset2Destination.server.portSpin.set_text('2222')
    with mock.patch.object(sftp, 'testConnection', return_value=True) as test, expectDialogs('Success!'):
        click('backupset2Destination.server.testButton')
        waitForThread()
    expect(tuple(str(argument) for argument in test.call_args.args), ('server', 'me', 'secret', '2222', '/backups'))
    app.ui.backupset2Destination.server.hidePasswordCheck.set_active(False)
    expect(app.ui.backupset2Destination.server.passwordEntry.get_visibility(), True)

    editor = app.setConfigurationWindow
    for entry in ('0 0 * * 7', '0 0 * * 5-7', '0 0 * 1-2,11-12 0-1,5-7', '59 23 * 12 6', '0 0 * 1 0'):
        editor._showSchedule(entry, custom=False)
        expect(str(editor._enteredSchedule()), entry)
    editor._setDefaultTimes()
    expect(str(editor._enteredSchedule()), '0 0 * * *')
    app.ui.MonthOnlyBox.set_selected(4)
    app.ui.DaysWeekFromBox1.set_selected(1)
    app.ui.DaysWeekFromBox2.set_selected(5)
    app.ui.MinutesAll.set_active(True)
    app.ui.HoursAtBox.set_selected(7)
    app.ui.backupset4Options.archiveRadio.set_active(True)
    expect(app.ui.backupset4Options.incrementalCheck.get_active(), False)
    expect(app.ui.backupset4Options.incrementalCheck.is_sensitive(), False)
    app.ui.backupset4Options.compressCheck.set_active(True)
    expect(app.ui.backupset4Options.compressCombo.get_selected(), 0)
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
    expect(far.getTimes().entry, '* 7 * 5 1-5')
    expect(far.getOptions().engine, 'tar.gz')

    # The manual schedule replaces the easy one
    selectSet('far')
    click('main2EditSetButton')
    easy = app.ui.backupset3EasyConfigExpander
    manual = app.ui.backupset3ManualConfigExpander
    editor = app.setConfigurationWindow
    expect(easy.get_expanded(), True)
    entry = '*/5 0-6/2 1,15 * 1-5'
    editor._showSchedule(entry, custom=True)
    for expander in (easy, manual, manual, easy) * 3:
        custom = not manual.get_expanded()
        expander.emit('activate')
        expect(manual.get_expanded(), custom)
        expect(easy.get_expanded(), not custom)
        expect(app.ui.backupset3EasyConfigTable.get_sensitive(), not custom)
        expect(app.ui.backupset3ManualConfigTable.get_sensitive(), custom)
        expect(str(editor._enteredSchedule()), entry if custom else '* 7 * 5 1-5')
    expect(manual.get_expanded(), True)
    app.ui.backupset1NameEntry.set_text('away')
    click('backupsetApplyButton')
    expect(setNames(), ['away', 'docs'])
    expect(config.BackupSetConf(setPath('away')).getTimes().entry, entry)
    selectSet('away')
    click('main2EditSetButton')
    expect(manual.get_expanded(), True)
    expect(str(editor._enteredSchedule()), entry)
    click('backupsetCancelButton')
    removeSet('away')

    activate('new_set1')
    click('backupsetCancelButton')
    expect(app.ui.main2Iconview.is_sensitive(), True)
    expect(setNames(), ['docs'])


def scrollExportList():
    """Force the column view to recycle cells and revisit a changed checkbox."""
    view = app.ui.ExportTreeview
    choices = app.setsPage.exportView
    names = [f'set-{i}' for i in range(500)]
    choices.refresh(names)
    adjustment = view.get_vadjustment()

    def visibleCheck(name):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            handleEvents()
            for cell in descendants(view):
                if isinstance(cell, Gtk.CheckButton) and cell.get_mapped() and cell.get_tooltip_text() == name:
                    return cell
            time.sleep(0.01)
        raise AssertionError('Export checkbox missing for ' + name)

    visibleCheck(names[0]).set_active(False)
    adjustment.set_value(adjustment.get_upper())
    visibleCheck(names[-1]).set_active(False)
    adjustment.set_value(0)
    expect(visibleCheck(names[0]).get_active(), False)
    expect(choices.selected_names(), names[1:-1])


def manageSets():
    original = read(setPath('docs'))
    selectSet('docs')
    app.setsPage.refresh()
    expect(app.ui.main2Iconview.get_model().get_selected_item(), None)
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
    selectSet('docs')
    app.ui.main2Iconview.emit('activate', 1)
    expect(app.ui.backupset1NameEntry.get_text(), 'docs_copy')
    commands = [app.lookup_action(name) for name in ('edit_set1', 'duplicate_set1', 'remove_set1')]
    assert not any(command.get_enabled() for command in commands)
    click('backupsetCancelButton')
    assert all(command.get_enabled() for command in commands)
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
    expect((conf.getOptions().oldToKeep, conf.getOptions().pkgListsToFile), (4, False))

    exported = os.path.join(restored, 'exported')
    os.mkdir(exported)
    dialog = app.ui.export_dia
    activate('export_sets1')
    handleEvents()
    choices = app.setsPage.exportView
    names = setNames()
    expect(choices.selected_names(), names)
    checks = [cell for cell in descendants(app.ui.ExportTreeview) if isinstance(cell, Gtk.CheckButton)]
    expect(len(checks), len(names))
    checks[0].activate()
    expect(choices.selected_names(), names[1:])
    for check in checks[1:]:
        check.set_active(False)
    expect(choices.selected_names(), [])
    scrollExportList()
    dialog.response(Gtk.ResponseType.CANCEL)
    expect(os.listdir(exported), [])
    with choosePath(exported):
        activate('export_sets1')
        expect(dialog.get_visible(), True)
        with expectDialogs('Sets exported'):
            dialog.response(Gtk.ResponseType.OK)
        expect(dialog.get_visible(), False)
        activate('export_sets1')
        with expectDialogs(*['File Exists'] * 4, 'Sets exported', answer=False):
            dialog.response(Gtk.ResponseType.OK)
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
    with mock.patch.object(app.restoreWindow, 'listDestination', wraps=app.restoreWindow.listDestination) as listing:
        click('main2RestoreSetButton')
        listing.assert_called_once()
    expect(app.ui.restore1SetNameCombobox.get_selected_item().get_string(), 'docs')
    click('restoreCloseButton')


def browseButtons():
    """Chooses a folder or file with each button for that"""
    for button, entry in (('backupset2Destination.browseButton', 'backupset2Destination.localFolderEntry'),
                          ('main3Destination.browseButton', 'main3Destination.localFolderEntry'),
                          ('preferencesCustomizeTempDirBrowseButton', 'preferencesCustomizeTempDirEntry'),
                          ('restore1ArchiveBrowseButton', 'restore1ArchiveEntry'),
                          ('restore1BrowseButton', 'restore1DestinationEntry'),
                          ('restore1FolderBrowseButton', 'restore1FolderEntry')):
        previous = widget(entry).get_text()
        with choosePath('/chosen'):
            widget(button).emit('clicked')
        expect(widget(entry).get_text(), '/chosen')
        widget(entry).set_text(previous)
    for page, view, paths in (('backupset1', app.ui.backupset1PathsTreeview, app.setConfigurationWindow.pathView),
                              ('main3', app.ui.main3Treeview, app.oneTimePage.pathView)):
        paths.refresh([])
        with choosePath(source):
            for button in ('AddFolderButton', 'AddFileButton'):
                widget(page + button).emit('clicked')
                expect(paths.getPaths(), [source])
        selection = view.get_model()
        selection.select_item(0, True)
        view.emit('activate', 0)
        expect(paths.getPaths(), [source])
        missing = '/missing/文 件'
        with mock.patch.object(widgets, 'choosePaths') as choose:
            widget(page + 'AddFolderButton').emit('clicked')
            choose.call_args.args[3]([source, missing, missing, '/three', '/four', '/five'])
        expect(paths.getPaths(), [source, missing, '/three', '/four', '/five'])
        selection.select_range(1, 2, True)
        selection.select_item(4, False)
        widget(page + 'RemoveButton').emit('clicked')
        expect(paths.getPaths(), [source, '/four'])
        selection.unselect_all()
        widget(page + 'RemoveButton').emit('clicked')
        expect(paths.getPaths(), [source, '/four'])
        paths.refresh([missing])
        expect(paths.getPaths(), [missing])
        paths.refresh([])


def backUpOnce():
    activate('one_time_backup1')
    with choosePath(source):
        click('main3AddFolderButton')
    checkPathRow(app.ui.main3Treeview)
    click('main3NextButton')
    app.ui.main3Destination.typeCombobox.set_selected(1)
    app.ui.main3Destination.server.hostEntry.set_text('server')
    app.ui.main3Destination.server.usernameEntry.set_text('me')
    app.ui.main3Destination.server.passwordEntry.set_text('secret')
    app.ui.main3Destination.server.portSpin.set_text('2222')
    app.ui.main3Destination.server.folderEntry.set_text('/backups')
    app.ui.main3Destination.typeCombobox.set_selected(0)
    app.ui.main3Destination.localFolderEntry.set_text(destination)
    click('main3NextButton')
    expect(app.ui.main3NextButton.get_visible(), False)
    click('main3BackButton')
    expect(app.ui.main3StartBackupButton.get_visible(), False)
    click('main3NextButton')
    advanced = app.ui.main3AdvancedOptions
    buffer = advanced.excludesTextview.get_buffer()
    for text, warning in [('*.bak\n**.log', False), ('/home/*/cache/**.log', True), ('**/file?.txt', True),
                          ('**/file[?]', False), (r'**/file\*', False), ('cache/***', False)]:
        buffer.set_text(text)
        expect(advanced.wildcardWarning.get_visible(), warning)
    buffer.set_text('*.bak\n/home/*/cache/**.log')
    expect(advanced.wildcardWarning.get_visible(), True)
    app.ui.main3Options.copyRadio.set_active(True)
    expect(advanced.wildcardWarning.get_visible(), False)
    app.ui.main3Options.archiveRadio.set_active(True)
    expect(advanced.wildcardWarning.get_visible(), True)
    buffer.set_text('')
    expect(advanced.wildcardWarning.get_visible(), False)
    expect(app.ui.main3Options.compressCombo.get_selected(), Gtk.INVALID_LIST_POSITION)
    expect(app.ui.main3Options.compressCombo.get_sensitive(), False)
    app.ui.main3Options.compressCheck.set_active(True)
    expect(app.ui.main3Options.compressCombo.get_selected(), 0)
    app.ui.main3Options.compressCheck.set_active(False)
    expect(app.ui.main3Options.compressCombo.get_selected(), Gtk.INVALID_LIST_POSITION)
    app.ui.main3Options.compressCheck.set_active(True)
    for available, warns in ((set(), True), (set(capabilities.Capability), False)):
        with mock.patch.object(capabilities, 'detect', return_value=available):
            app.ui.main3Options.compressCombo.set_selected(2)
        expect(app.ui.main3Options.zstdMissingLabel.get_visible(), warns)
        app.ui.main3Options.compressCombo.set_selected(0)
        expect(app.ui.main3Options.zstdMissingLabel.get_visible(), False)
    app.ui.main3Options.compressCombo.set_selected(1)
    app.ui.main3Options.sparseCheck.set_active(True)
    app.ui.main3Options.pkgListsToFileCheck.set_active(False)
    app.ui.main3AdvancedOptions.niceScale.set_value(3)
    app.ui.main3AdvancedOptions.excludesTextview.get_buffer().set_text('*.bak\n#*#')
    with mock.patch.object(backup, 'OneTimeBackupOperation', side_effect=backup.OneTimeBackupOperation) as operation:
        click('main3StartBackupButton')
        waitForThread()
    expect(status(), 'Operation complete')

    expect(os.path.exists(constants.ONETIMELOC), False)
    settings = operation.call_args.args[0]
    expect(settings.paths, [source])
    expected = {
        'destinationType': 'local', 'destination': destination, 'remoteHost': 'server', 'remoteUsername': 'me',
        'remotePort': 2222, 'remotePassword': 'secret', 'remoteFolder': '/backups', 'engine': 'tar.bz2', 'sparse': True,
        'pkgListsToFile': False, 'diskInfoToFile': True, 'singleFilesystem': False, 'incremental': False, 'nice': 3, 'excludes': ['*.bak', '#*#']}
    expect({name: getattr(settings.options, name) for name in expected}, expected)

    click('main3FinishButton')
    expect(status(), 'Idle')
    expect(app.ui.main3ControlNotebook.get_current_page(), 0)
    expect(app.oneTimePage.pathView.getPaths(), [])
    expect(app.ui.main3Options.compressCheck.get_active(), False)
    expect(app.ui.main3Options.pkgListsToFileCheck.is_sensitive(), True)
    expect(app.ui.main3Destination.typeCombobox.get_selected(), 0)


def invalidRestoreSelection():
    activate('restore1')
    picker = app.ui.restore1SetNameCombobox
    dates = app.ui.restore1SetDateCombobox
    expect(dates.get_selected(), 0)
    with mock.patch.object(app.restoreWindow, 'makeSettings') as settings:
        catalog = picker.get_model()
        picker.set_model(Gtk.StringList.new([]))
        expect(dates.get_selected_item(), None)
        expect(app.ui.restoreStartButton.is_sensitive(), False)
        with expectDialogs('Missing information'):
            app.ui.restoreStartButton.emit('clicked')
        with mock.patch.object(app.restoreWindow, 'listDestination', return_value=[]):
            picker.set_model(catalog)
        expect(app.ui.restoreDateStatus.get_text(), 'No backups found')
        expect(dates.get_selected_item(), None)
        expect(app.ui.restoreStartButton.is_sensitive(), False)
        app.ui.restore1SourceTypeCombobox.set_selected(1)
        expect(dates.get_selected_item(), None)
        expect(app.ui.restoreStartButton.is_sensitive(), True)
        app.ui.restore1SourceTypeCombobox.set_selected(0)
        expect(dates.get_selected(), 0)
        settings.assert_not_called()
    click('restoreCloseButton')


def restoreSet():
    activate('restore1')
    expect(app.ui.restore1SetNameCombobox.get_selected_item().get_string(), 'docs')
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
    expect(os.path.exists(constants.RESTORELOC), False)
    return operation.call_args.args[0]


def restoreSources():
    server = {'remoteHost': 'server', 'remotePort': 2222, 'remoteUsername': 'me', 'remotePassword': 'secret'}
    entries = {'host': 'server', 'username': 'me', 'password': 'secret'}

    for sourceType, entry, value, name in ((1, 'restore1ArchiveEntry', '/backups/a.tar.gz', config.SourceType.LOCAL_ARCHIVE),
                                           (2, 'restore1FolderEntry', '/backups/folder', config.SourceType.LOCAL_FOLDER)):
        activate('restore1')
        app.ui.restore1SourceTypeCombobox.set_selected(sourceType)
        app.ui.restore1DestinationEntry.set_text(restored)
        with expectDialogs('Restore source'):
            click('restoreStartButton')
        if sourceType == 1:
            app.ui.restore1ArchiveEntry.set_text('/backups/a.zip')
            with expectDialogs('Wrong file type'):
                click('restoreStartButton')
        getattr(app.ui, entry).set_text(value)
        expect(savedRestore(), config.RestoreSettings(sourceType=name, source=value, destination=restored))

    for sourceType, name in ((3, config.SourceType.REMOTE_ARCHIVE), (4, config.SourceType.REMOTE_FOLDER)):
        activate('restore1')
        app.ui.restore1SourceTypeCombobox.set_selected(sourceType)
        app.ui.restore1DestinationEntry.set_text(restored)
        with expectDialogs('Missing information', 'Missing information'):
            click('restoreStartButton')
            click('restore1Server.testButton')
        for field, value in entries.items():
            getattr(app.ui.restore1Server, field + 'Entry').set_text(value)
        app.ui.restore1Server.portSpin.set_text('2222')
        app.ui.restore1Server.folderEntry.set_text('/backups/a.tar')
        expect(savedRestore(), config.RestoreSettings(
            sourceType=name, source=os.path.join(restored, 'a.tar'), destination=restored, remoteSource='/backups/a.tar', **server))

    # A set on a server
    local = config.BackupSetConf(os.path.join(constants.SETLOC, 'docs.conf'))
    options = dataclasses.replace(local.getOptions(), destinationType='remote (ssh)', remoteFolder='/backups', **server)
    path = os.path.join(constants.SETLOC, 'far.conf')
    config.BackupSetConf(path, True).save([source], options, config.SetTimes())
    app.setsPage.refresh()
    activate('restore1')
    names = ['Backup-far-2026-01-02_03-04.tar', 'Backup-far-2026-02-03_04-05.tar.gz', 'unrelated']
    with mock.patch('fwbackups.ui.restore.runInBackground') as pending:
        app.ui.restore1SetNameCombobox.set_selected(1)
        click('restoreCloseButton')
        activate('restore1')
        pending.call_args.kwargs['onEnd'](mock.Mock(retval=names))
        expect(app.ui.restore1SetNameCombobox.get_selected_item().get_string(), 'docs')
        expect(len(app.ui.restore1SetDateCombobox.get_model()), 1)
    connection = mock.Mock(), mock.Mock(**{'listdir.return_value': names})
    with mock.patch.object(sftp, 'connect', return_value=connection) as connect:
        app.ui.restore1SetNameCombobox.set_selected(1)
        expect(app.ui.restoreStartButton.is_sensitive(), False)
        waitForThread()
    expect(app.ui.restoreStartButton.is_sensitive(), True)
    expect(tuple(str(argument) for argument in connect.call_args.args), ('server', 'me', 'secret', '2222'))
    dates = app.ui.restore1SetDateCombobox
    expect(dates.get_selected_item().name, names[1])
    dates.set_selected(1)  # the newest is first
    expect(dates.get_selected_item().name, names[0])
    app.ui.restore1DestinationEntry.set_text(restored)
    expect(savedRestore(), config.RestoreSettings(
        sourceType=config.SourceType.SET, source=os.path.join(restored, names[0]), destination=restored, remoteSource='/backups/' + names[0], **server))

    for error, title in ((FileNotFoundError('missing'), 'Previous backups could not be found'),
                         (socket.gaierror('no such host'), "A connection to 'server' could not be established"),
                         (ValueError('odd'), 'Unexpected error')):
        activate('restore1')
        with mock.patch.object(sftp, 'connect', side_effect=error), expectDialogs(title):
            app.ui.restore1SetNameCombobox.set_selected(1)
            waitForThread()
        expect(app.ui.restore1SetDateCombobox.get_selected_item(), None)
        expect(app.ui.restoreStartButton.is_sensitive(), False)
        expect(app.ui.restoreDateStatus.get_visible(), True)
        click('restoreCloseButton')
        expect(app.ui.restore.get_visible(), False)
    os.remove(path)


def preferences():
    activate('preferences1')
    expect(app.ui.preferencesShowNotificationsCheck.get_active(), True)
    app.ui.preferencesShowNotificationsCheck.set_active(False)
    app.ui.preferencesAlwaysShowDebugCheck.set_active(True)
    expect(app.logger.getEffectiveLevel(), logging.DEBUG)
    app.ui.preferencesCustomizeTempDirCheck.set_active(True)
    app.ui.preferencesCustomizeTempDirEntry.set_text(restored)
    config.PrefsConf().update(dontShowMe_ClearLog=True)
    click('preferencesResetDontShowMeButton')
    click('preferencesCloseButton')
    expect(app.ui.preferences.get_visible(), False)

    prefs = config.PrefsConf().getOptions()
    expect(prefs, config.Preferences(showNotifications=False, alwaysShowDebug=True, tempDir=restored))

    # Opening and closing the window again changes nothing
    activate('preferences1')
    expect(app.ui.preferencesShowNotificationsCheck.get_active(), False)
    expect(app.ui.preferencesCustomizeTempDirEntry.get_text(), restored)
    click('preferencesCloseButton')
    expect(config.PrefsConf().getOptions(), prefs)

    activate('preferences1')
    app.ui.preferencesAlwaysShowDebugCheck.set_active(False)
    expect(app.logger.getEffectiveLevel(), logging.INFO)
    app.ui.preferencesCustomizeTempDirCheck.set_active(False)
    expect(app.ui.preferencesCustomizeTempDirEntry.is_sensitive(), False)
    click('preferencesCloseButton')
    expect(config.PrefsConf().getOptions().tempDir, '')


def logText():
    handleEvents()
    buffer = app.ui.LogViewerTextview.get_buffer()
    return buffer.get_text(*buffer.get_bounds(), False)


def log():
    activate('log1')
    app.logger.info('a new message')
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
        for step in (makeSet, backUpSet, unchangedSets, setWindow, manageSets, browseButtons, backUpOnce, invalidRestoreSelection, restoreSet, restoreSources, preferences, log, messages, overview):
            print('step', step.__name__, flush=True)
            step()
        print('finished', flush=True)
        config.PrefsConf().update(showNotifications=True)
        quitDuringBackup()
    except BaseException:  # noqa: BLE001 - printed, and the window must close
        traceback.print_exc()
        app.quit()
    return GLib.SOURCE_REMOVE


# Simulate an older installation with a leftover icon.
install = os.path.expanduser('~/install')
os.mkdir(install)
os.symlink(os.path.join(constants.INSTALL_DIR, 'ui'), os.path.join(install, 'ui'))
with open(os.path.join(install, 'fwbackups.png'), 'wb'):
    pass
constants.INSTALL_DIR = install
app = ui.fwbackupsApp()
GLib.timeout_add(200, run)
sys.exit(app.run(['fwbackups']))
