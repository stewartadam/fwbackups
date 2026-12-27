"""Black-box test of the installed Flatpak, including its native GTK file chooser.

Runs from flatpak-gui.sh in a disposable Linux desktop. This script intentionally
does not import fwbackups or emit GTK signals inside the application.
"""

import hashlib
import pathlib
import re
import subprocess
import sys
import time

import pyatspi
from dogtail.config import config
from gi.repository import GLib

# We use a real accessibility bus; a missing/unreachable bus still fails the test.
config.checkForA11y = False

from dogtail import rawinput
from dogtail.tree import root

APP_ID = 'com.diffingo.fwbackups'
BUTTON_ROLES = ('push button', 'toggle button', 'radio button', 'page tab', 'button')
WINDOW_ROLES = ('frame', 'dialog', 'file chooser', 'window', 'alert')


def nodes(parent):
    """Traverse the current AT-SPI tree; dead remote nodes can disappear at any time."""
    pending = [parent]
    while pending:
        node = pending.pop(0)
        try:
            yield node
            pending.extend(node.children)
        except (LookupError, RuntimeError, GLib.Error):
            # An asynchronous dialog closed while its tree was being read.
            continue


def name_of(node):
    return (node.name or '').replace('_', '').strip()


def control_name(node):
    """GTK 4 may expose a labelled button with an empty accessible name."""
    name = name_of(node)
    if name or node.roleName not in BUTTON_ROLES:
        return name
    labels = [name_of(child) for child in nodes(node)
              if child.roleName == 'label' and name_of(child)]
    return labels[0] if len(labels) == 1 else name


def visible(node):
    return node.showing and node.visible


def find(parent, name=None, roles=None, contains=None, interactive=False):
    for node in nodes(parent):
        try:
            if not visible(node):
                continue
            if name is not None and control_name(node) != name:
                continue
            if contains is not None and contains not in name_of(node):
                continue
            if roles is not None and node.roleName not in roles:
                continue
            if interactive and not node.sensitive:
                continue
            return node
        except (LookupError, RuntimeError, GLib.Error):
            continue
    return None


def wait_for(description, lookup, timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = lookup()
        if result is not None:
            return result
        time.sleep(0.15)
    raise AssertionError('Timed out waiting for ' + description)


def window(name):
    return wait_for(name + ' window', lambda: find(root, name, WINDOW_ROLES))


def control(parent, name, roles=BUTTON_ROLES):
    return wait_for(name + ' control', lambda: find(parent, name, roles, interactive=True))


def click_node(node):
    """Activate real accessibility actions, otherwise click the actual widget.

    GTK 4 reports window-local positions even for screen-coordinate queries.
    Translate those with the real X11 window origin on this private desktop.
    GTK 3's native file chooser reports screen positions normally.
    """
    for action in ('click', 'toggle', 'activate'):
        if action in node.actions:
            node.doActionNamed(action)
            return

    window_node = node
    while window_node.parent is not None and window_node.parent.roleName != 'application':
        window_node = window_node.parent
    if window_node.parent is not None and window_node.parent.name == 'fwbackups':
        info = subprocess.check_output(['xwininfo', '-name', window_node.name], text=True, timeout=5)
        x = int(re.search(r'Absolute upper-left X:\s*(-?\d+)', info).group(1))
        y = int(re.search(r'Absolute upper-left Y:\s*(-?\d+)', info).group(1))
        px, py = node.queryComponent().getPosition(pyatspi.WINDOW_COORDS)
        width, height = node.size
        rawinput.click(int(x + px + width / 2), int(y + py + height / 2))
    else:
        node.click()


def click(parent, name, roles=BUTTON_ROLES):
    click_node(control(parent, name, roles))


def text_entry(parent):
    return wait_for('visible text entry', lambda: find(parent, roles=('text', 'entry'), interactive=True))


def enter_name(editor, name):
    entry = text_entry(editor)
    # Set text via the real AT-SPI EditableText interface. GtkText's
    # activate action submits the field rather than focusing it.
    entry.text = name
    wait_for('name ' + name, lambda: entry if entry.text == name else None)


def choose_folder(work, folder):
    """Use the out-of-process GTK portal, navigating like a real user."""
    chooser = wait_for('native GTK folder chooser', lambda: (
        find(root, 'Choose folder(s)', WINDOW_ROLES) or
        find(root, 'Select a Folder', WINDOW_ROLES)))
    # A new portal session starts in Recent or Home. The disposable work
    # directory is in the host user's Home, not the Flatpak's overridden HOME.
    home = wait_for('Home in file chooser', lambda: find(chooser, 'Home', interactive=True))
    home.click()
    directory = wait_for(work.name, lambda: find(chooser, work.name, interactive=True))
    directory.doubleClick()
    selected = wait_for(folder, lambda: find(chooser, folder, interactive=True))
    selected.click()
    wait_for('selected folder ' + folder, lambda: selected if selected.getState().contains(pyatspi.STATE_SELECTED) else None)
    click(chooser, 'Open')
    wait_for('file chooser closed', lambda: True if not (
        find(root, 'Choose folder(s)', WINDOW_ROLES) or find(root, 'Select a Folder', WINDOW_ROLES)) else None)


def wait_complete(parent):
    wait_for('Operation complete', lambda: find(parent, 'Operation complete'), timeout=60)


def nearby_restore(main):
    """The backup-set Restore button is next to Backup now, not the toolbar."""
    ancestor = control(main, 'Backup now').parent
    while ancestor is not None:
        restore = find(ancestor, 'Restore', BUTTON_ROLES, interactive=True)
        if restore is not None:
            click_node(restore)
            return
        ancestor = ancestor.parent
    raise AssertionError('Could not find restore button near Backup now')


def select_test_set(main, work, setname):
    """Select the single test set through the UI, including legacy IconView.

    GTK 4 no longer exposes IconView's items through AT-SPI. Focus the
    container and use keyboard navigation instead of hard-coded item bounds.
    The disposable profile must contain exactly the expected named set.
    """
    saved = work / 'gui-home/.fwbackups/Sets'
    wait_for('saved configuration', lambda: True if (saved / f'{setname}.conf').is_file() else None)
    assert [path.name for path in saved.glob('*.conf')] == [f'{setname}.conf']
    named = find(main, setname, interactive=True)
    if named is not None:
        click_node(named)
        return
    scroll = wait_for('backup set grid', lambda: find(main, roles=('scroll pane',)))
    grid = next(child for child in scroll.children if child.roleName == 'panel')
    # GtkIconView may advertise a component but reject GrabFocus. A
    # click on the actual container focuses it without guessing item bounds.
    try:
        focused = grid.queryComponent().grabFocus()
    except GLib.Error:
        focused = False
    if not focused:
        click_node(grid)
    # Home selects the first (and only) item in GtkIconView. Space is
    # intentionally not sent; a misplaced focus could activate a button.
    rawinput.pressKey('Home')
    assert not find(root, 'Configure Set', WINDOW_ROLES), 'Selection unexpectedly reopened the set editor'


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run_test(work, setname):
    source, backups, restored = (work / name for name in ('gui-source', 'gui-backups', 'gui-restored'))
    for directory in source, backups, restored:
        directory.mkdir()
    (source / 'nested').mkdir()
    (source / 'notes.txt').write_text('fwbackups GUI smoke\n')
    (source / 'nested/sample.txt').write_text('nested content\n')

    main = window('fwbackups')
    click(main, 'Backup Sets')
    click(main, 'New set')
    editor = window('Configure Set')
    enter_name(editor, setname)
    click(editor, 'Add folder')
    choose_folder(work, source.name)
    path_label = wait_for('chosen source path', lambda: find(editor, str(source), ('label',)))
    click_node(path_label)
    rawinput.pressKey('Return')
    wait_for('source after activation', lambda: find(editor, str(source), ('label',)))

    click(editor, 'Destination', ('page tab', 'push button', 'toggle button', 'button'))
    click(editor, 'Browse...')
    choose_folder(work, backups.name)
    # The folder entry is accessible as text; verify its value without
    # modifying the internal configuration.
    wait_for('chosen destination', lambda: next(
        (n for n in nodes(editor) if visible(n) and n.roleName in ('text', 'entry') and n.text == str(backups)), None))
    click(editor, 'Apply')
    wait_for('set editor hidden', lambda: True if not find(root, 'Configure Set', WINDOW_ROLES) else None)
    select_test_set(main, work, setname)
    click(main, 'Backup now')
    wait_complete(main)
    assert len(list(backups.glob(f'Backup-{setname}-*.tar'))) == 1, list(backups.iterdir())
    click(main, 'Finish')

    select_test_set(main, work, setname)
    nearby_restore(main)
    restore = window('Restore Files')
    click(restore, 'Browse...')
    choose_folder(work, restored.name)
    wait_for('chosen restore destination', lambda: next(
        (n for n in nodes(restore) if visible(n) and n.roleName in ('text', 'entry') and n.text == str(restored)), None))
    click(restore, 'Start Restore')
    wait_complete(restore)
    for relative in ('notes.txt', 'nested/sample.txt'):
        original = source / relative
        result = restored / str(original).lstrip('/')
        assert result.is_file(), f'Missing restored file: {result}'
        assert digest(original) == digest(result), f'Restored file differs: {relative}'
    click(restore, 'Finish')
    print('PASS: GUI backup and restore (both SHA-256 hashes match)', flush=True)

    cron = subprocess.check_output(['crontab', '-l'], text=True)
    assert any(line.startswith('0 0 * * * ') and setname in line for line in cron.splitlines()), cron
    print('PASS: GUI save generated a real cron entry', flush=True)

    click(main, 'New set')
    editor = window('Configure Set')
    enter_name(editor, 'oNeTiMe')
    click(editor, 'Apply')
    wait_for('reserved OneTime name error', lambda: find(root, contains='reserved for one-time backups'))
    click(root, 'OK')
    click(editor, 'Cancel')
    assert not (work / 'gui-home/.fwbackups/Sets/oNeTiMe.conf').exists()
    assert 'oNeTiMe' not in subprocess.check_output(['crontab', '-l'], text=True)
    print('PASS: mixed-case OneTime name rejected by GUI', flush=True)


def main():
    work, setname = pathlib.Path(sys.argv[1]), sys.argv[2]
    with (work / 'app.log').open('w') as log:
        app = subprocess.Popen([
            'flatpak', 'run', f'--env=HOME={work / "gui-home"}',
            '--env=GTK_A11Y=atspi', '--env=GDK_BACKEND=x11',
            APP_ID, '-v',
        ], stdout=log, stderr=subprocess.STDOUT)
        try:
            run_test(work, setname)
        except BaseException:
            print('Accessible desktop at failure:', flush=True)
            try:
                root.dump()
            except (LookupError, RuntimeError, GLib.Error) as error:
                print(f'Could not dump accessibility tree: {error}')
            raise
        finally:
            subprocess.run(['gapplication', 'action', APP_ID, 'quit1'], check=False, timeout=10)
            try:
                app.wait(timeout=10)
            except subprocess.TimeoutExpired:
                app.terminate()
                app.wait(timeout=10)
    assert app.returncode == 0, f'Flatpak exit code: {app.returncode}'
    assert 'Traceback' not in (work / 'app.log').read_text(), (work / 'app.log').read_text()


if __name__ == '__main__':
    main()
