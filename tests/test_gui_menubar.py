"""The desktop menu bar: account state, Help entries, selection commands and the QML menus."""
from pathlib import Path

import pytest
import qt
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QAccessible
from qt import FakeLink, next_of, row, run_in, wait_event


class Relay:
    def __init__(self, browser, protocol=1):
        self.hello = dict(browser=browser, version='0.3.1', protocol=protocol)
        self.compatible = protocol == 1
        self.last_active = 0
        self.closed = False

    def close(self):
        self.closed = True


@pytest.fixture
def started(backend):
    """The backend after start, with the account state it sends on starting already taken."""
    worker, events = backend
    assert next_of(events, 'account')[1]['signedIn'] in (True, False)
    return worker, events


def account(worker, events):
    worker.submit('account', {})
    return next_of(events, 'account')[1]


def test_account_names_the_saved_login_and_the_connected_browser_never_the_token(started, monkeypatch):
    from dj_digger import auth
    worker, events = started
    monkeypatch.delenv('SOUNDCLOUD_OAUTH_TOKEN', raising=False)
    assert account(worker, events) == dict(signedIn=False, name='', browser='')
    auth.save_token('secret-token', 'digger', 7)
    link = FakeLink()
    link._connections = [Relay('firefox', protocol=0), Relay('chrome')]
    worker.services.browser_link = link
    state = account(worker, events)
    assert state == dict(signedIn=True, name='digger', browser='Chrome') and 'secret-token' not in str(state)
    # A token from the environment is signed in, but under no saved name.
    monkeypatch.setenv('SOUNDCLOUD_OAUTH_TOKEN', 'other')
    assert account(worker, events)['name'] == ''


def test_sign_out_and_disconnect_refresh_the_menu_state(started, monkeypatch):
    from dj_digger import auth
    from dj_digger.webext import register
    worker, events = started
    removed = []
    monkeypatch.delenv('SOUNDCLOUD_OAUTH_TOKEN', raising=False)
    monkeypatch.setattr(register, 'unregister', lambda: removed.append(True) or ['manifest.json'])
    auth.save_token('secret-token', 'digger', 7)
    relay = Relay('chrome')
    link = FakeLink()
    link._connections = [relay]
    worker.services.browser_link = link
    worker.submit('logout', {})
    worker.answer(wait_event(events, 'question')['id'], {})
    assert next_of(events, 'account')[1]['signedIn'] is False
    # Every browser goes with one press, so it asks first, and Cancel removes nothing.
    for answer in (None, {}):
        worker.submit('disconnect_browsers', {})
        question = wait_event(events, 'question')
        assert question['title'] == 'Disconnect browsers' and not removed and not relay.closed
        worker.answer(question['id'], answer)
        if answer is None:
            wait_event(events, 'dismiss')
            assert not removed and not relay.closed
    assert next_of(events, 'account')[1]['browser'] == 'Chrome', 'the fake link does not forget a closed relay'
    assert removed and relay.closed, 'a relay still running would keep the menu saying Connected'


def test_about_shows_version_licence_and_data_folder_and_manual_update_checks(backend, monkeypatch):
    from dj_digger import __version__
    from dj_digger.gui import updates
    from dj_digger.paths import data_dir
    worker, events = backend
    worker.submit('about', {})
    question = wait_event(events, 'question')
    fields = {f['name']: (f['kind'], f['value']) for f in question['fields']}
    assert question['ok'] == 'Close'
    assert fields == {'version': ('note', __version__), 'licence': ('note', 'Apache License 2.0'), 'data': ('path', str(data_dir()))}
    worker.answer(question['id'], {})
    monkeypatch.setattr(updates, 'latest', lambda installed: None)
    worker.submit('updates', {})
    assert wait_event(events, 'message')['text'] == 'You have the latest desktop version'


def test_reveal_opens_the_data_and_log_folders(app, monkeypatch, tmp_path):
    from PySide6.QtGui import QDesktopServices

    from dj_digger import logging_setup
    from dj_digger.gui.bridge import Bridge
    from dj_digger.paths import data_dir

    opened = []
    monkeypatch.setattr(QDesktopServices, 'openUrl', lambda url: opened.append(Path(url.toLocalFile())) or True)
    monkeypatch.setattr(logging_setup, 'current_log_path', lambda: tmp_path / 'logs' / 'dj-digger.log')
    bridge = Bridge(None, backend_factory=qt.PassiveBackend, home_path=tmp_path)
    bridge.revealFolder('data')
    bridge.revealFolder('logs')
    assert opened == [data_dir(), tmp_path / 'logs']


@pytest.fixture
def ui(app, tmp_path):
    qt.untranslated(app)
    with qt.desk(tmp_path) as ui:
        yield ui


def texts(ui, menu):
    return [text for i in range(int(ui.qml(f'{menu}.count'))) if (text := ui.qml(f'{menu}.itemAt({i}).text'))]


def test_qml_menus_list_every_command_with_its_keys_and_counts(ui):
    window, bridge, qml = ui.window, ui.bridge, ui.qml
    library, tracks, playback, view, settings = (f'menuBar.menuAt({i})' for i in range(5))
    assert [qml(f'menuBar.menuAt({i}).title') for i in range(int(qml('menuBar.count')))] == \
        ['Library', 'Tracks', 'Playback', 'View', 'Settings', 'Help']
    assert texts(ui, library) == ['Import playlist from link…', 'Import playlist from CSV file…', 'Add folder…', 'Import profile playlists…',
                                  'Import saved summary…', 'Connect YouTube…', 'YouTube privacy notice…', 'Open recent', 'Refresh',
                                  'Scan local library', 'Check found files (0)…', 'Resume interrupted export…', 'Quit']
    assert texts(ui, playback) == ['Play / pause', 'Stop', 'Previous track', 'Next track', 'Seek backward 10 s', 'Seek forward 10 s',
                                   'Seek backward 30 s', 'Seek forward 30 s', 'Volume down', 'Volume up', 'Mute']
    assert texts(ui, view) == ['Show sidebar', 'Full screen', 'Columns', 'Compact rows', 'Reset layout']
    assert texts(ui, settings) == ['Preferences…']
    # While something runs every playlist import still starts: it waits its turn.
    bridge.receive('busy', {'value': True, 'text': ''})
    assert all(qml(f'{library}.itemAt({index}).enabled') for index in (0, 1, 3)) and not qml(f'{library}.itemAt(4).enabled')
    bridge.receive('busy', {'value': False, 'text': ''})
    # Checked follows the state whichever side changes it.
    for change, visible in (('sidebarAction.trigger()', False), ('root.sidebarVisible = true', True)):
        qml(change)
        assert window.property('sidebarVisible') is visible and qml(f'{view}.itemAt(0).checked') is visible
    # The keyboard help lists menu entries once with every key, and those only the toolbar names.
    listed = qml('shortcutList()')
    for line in ('  F1, ?\tKeyboard shortcuts', '  Shift+S, Ctrl+,\tPreferences…', '  Space\tPlay / pause',
                 '  Ctrl+I\tInvert selection', '  F11\tFull screen', '  K\tSkip'):
        assert line in listed
    assert listed.count('\tPlay / pause') == 1
    bridge.table.replace([row('a', 'Night mix'), row('b', 'Night dub'), row('c', 'Day mix')])
    bridge.table.select(0)
    for search, selected, visible in (('Night', 1, 2), ('no match', 0, 0)):
        bridge.table.filter(search, {})
        assert {f'Open saved links for all visible tracks ({visible})', f'Download all visible ({visible})',
                f'Add all visible to store carts ({visible})…'} <= set(texts(ui, tracks))
        assert texts(ui, f'{tracks}.menuAt({tracks}.count - 1)') == [f'Selected tracks ({selected})…', f'All visible tracks ({visible})…']
    # Recently opened playlists and folders, newest first; playlists gone from the sidebar drop out.
    bridge.receive('sidebar', {'items': [{'source': 'sc:1', 'title': 'Peak time'}]})
    bridge.receive('view', dict(title='Peak time', source='sc:1', local=False, generation=1, rows=[]))
    bridge.receive('folder', dict(path='/music/House', offset=0, total=0, directories=[]))
    bridge.receive('view', dict(title='/music/House', local=True, generation=2, rows=[]))
    assert [(e['kind'], e['title']) for e in window.property('recentEntries').toVariant()] == [('folder', 'House'), ('playlist', 'Peak time')]
    assert texts(ui, 'recentMenu')[:2] == ['House', 'Peak time']
    bridge.receive('sidebar', {'items': []})
    assert [e['kind'] for e in window.property('recentEntries').toVariant()] == ['folder']


def test_qml_preferences_apply_appearance_and_act_on_the_account(ui):
    from dj_digger.gui.backend import field, section

    bridge, qml = ui.bridge, ui.qml
    qml('preferencesAction.trigger()')
    operation, sent = bridge.backend.calls[-1]
    appearance = {f['name']: f for f in sent['appearance']}
    assert operation == 'settings' and sent['previewThirty'] is False
    assert set(appearance) == {'language', 'theme', 'colors', 'keyNotation', 'vinyl', 'animations'}
    bridge.receive('question', dict(id='prefs', title='Preferences', ok='Save', fields=[
        section('section_appearance', 'Appearance', collapsed=True), *appearance.values(),
        section('section_browser', 'Accounts and browser', collapsed=True), field('connections', '', kind='connections')]))
    assert qml('dialog.visible && dialog.collapsed.section_appearance && dialog.collapsed.section_browser')
    qml('dialog.collapsed = {}')
    bridge.receive('account', dict(signedIn=True, name='digger', browser='Chrome'))
    account, status = ui.item('soundCloudConnection'), ui.item('statusMessage')
    for busy in ('Signing in', ''):
        bridge.receive('busy', {'value': bool(busy), 'text': busy})
        ui.settle()
        assert account.isEnabled() == (not busy) and status.property('text') == busy
    assert account.property('text') == 'Sign out…' and ui.item('soundCloudStatus').property('text') == 'Signed in as digger'
    qml('dialog.connectionAction("logout")')
    ident, values = bridge.backend.answers[-1]
    assert ident == 'prefs' and values['_connectionAction'] == 'logout'
    bridge.receive('presentation', dict(previewThirty=True, animations=False, colors='green-yellow'))
    assert qml('previewStart') == '30' and not ui.window.property('animations') and qml('colorPair') == 'green-yellow'
    # A field that needs another one shows once that is ticked.
    bridge.receive('question', dict(id='playlist', title='New Playlist', ok='Create', fields=[
        field('soundcloud', 'Also create on SoundCloud', False, 'bool'),
        dict(field('sharing', 'SoundCloud visibility', 'private', 'choice', [['private', 'Private'], ['public', 'Public']]), requires='soundcloud')]))
    ui.settle()
    assert not ui.item('field-sharing').isVisible()
    qml('dialog.setValue("soundcloud", true)')
    assert ui.item('field-sharing').isVisible()


def test_qml_footer_opens_the_update_and_the_profile_and_fits_a_narrow_window(ui, monkeypatch):
    import queue
    from types import SimpleNamespace

    from dj_digger import __version__, browser

    window, bridge = ui.window, ui.bridge
    version, update, message, signature = (ui.item(name) for name in ('statusVersion', 'statusUpdate', 'statusMessage', 'signature'))

    def named(item):
        return QAccessible.queryAccessibleInterface(item).text(QAccessible.Text.Name)

    def span(item):
        return item.mapToScene(QPointF(0, 0)).x(), item.mapToScene(QPointF(item.width(), 0)).x()

    def twice(item):
        """A click on ``item``, then Return on it, as Tab reaches it."""
        assert item.focusPolicy() == Qt.StrongFocus
        ui.click(item)
        item.forceActiveFocus(Qt.TabFocusReason)
        ui.key(Qt.Key_Return)

    assert version.property('text') == __version__ and not update.isVisible()
    bridge.receive('updateAvailable', {'version': '2.0.0'})
    assert update.isVisible() and named(update) == 'Desktop update available · 2.0.0'
    bridge.receive('importProgress', {'stage': 'Collecting' * 30, 'done': 1, 'total': 2})
    # The version sits just left of the signature at the far right; a narrow window keeps its icon only,
    # and none while an operation needs the room.
    narrow = window.minimumWidth()
    for width, busy, shown in ((1200, True, True), (narrow, True, False), (narrow, False, True), (1200, False, True)):
        bridge.receive('busy', {'value': busy, 'text': ''})
        window.setWidth(width)
        ui.settle()
        assert signature.isVisible() == shown and span(message)[1] < span(update)[0]
        assert 0 < width - span(signature if shown else version)[1] <= 12
        assert not shown or span(version)[1] < span(signature)[0] and (signature.width() < 40) == (width == narrow)
    # Hidden while it has the focus, it hands that to the table.
    window.setWidth(narrow)
    ui.settle()
    signature.forceActiveFocus(Qt.TabFocusReason)
    bridge.receive('busy', {'value': True, 'text': ''})
    assert not signature.isVisible() and window.activeFocusItem() is ui.item('trackTable')
    bridge.receive('busy', {'value': False, 'text': ''})
    window.setWidth(1200)
    ui.settle()
    # The profile opens off the UI thread, in the system browser before the library loads and then in the
    # one chosen for links.
    opened, profile = queue.Queue(), 'https://www.instagram.com/peregrin.bonheur/'
    monkeypatch.setattr(browser, 'open_url', lambda url, choice: opened.put((url, choice)))
    twice(signature)
    assert [opened.get(timeout=5) for _ in range(2)] == [(profile, browser.SYSTEM_DEFAULT)] * 2
    bridge.backend.services = SimpleNamespace(config=SimpleNamespace(browser='firefox'))
    ui.key(Qt.Key_Return)
    assert opened.get(timeout=5) == (profile, 'firefox') and named(signature) == 'Peregrin on Instagram'
    del bridge.backend.services
    before = len(bridge.backend.calls)
    twice(update)
    assert bridge.backend.calls[before:] == [('updates',)] * 2
    bridge.receive('updateAvailable', {'version': ''})
    assert not update.isVisible()


def test_update_needs_confirmation_and_idle_desktop(backend, monkeypatch):
    from dj_digger.gui import updates
    worker, events = backend
    monkeypatch.setattr(updates, 'latest', lambda installed: ('2.0.0', []))
    monkeypatch.setattr(updates, 'target', lambda version: ('uv', ['uv-fixture']))
    monkeypatch.setattr(updates, 'check_pypi', lambda version: None)
    worker.submit('updates')
    worker.answer(wait_event(events, 'question')['id'], None)
    wait_event(events, 'dismiss')
    assert worker.pending_update is None
    handle = worker.services.operations.start('Exporting')
    worker.submit('updates')
    worker.answer(wait_event(events, 'question')['id'], {})
    assert 'Finish active operations' in next_of(events, 'error')[1]['text']
    worker.services.operations.finish(handle)
    worker.submit('updates')
    worker.answer(wait_event(events, 'question')['id'], {})
    wait_event(events, 'closeForUpdate')
    assert worker.pending_update == ('uv', ['uv-fixture'])
    assert updates.update_result('2.0.0') == ('message', {'text': 'Updated to version {0}', 'args': ['2.0.0']})


def test_daily_checks_respect_opt_out_and_timestamp(backend, monkeypatch):

    from dj_digger.gui import updates

    worker, events = backend
    worker.schedule_updates = True
    config = worker.services.config
    calls = []
    monkeypatch.setattr(updates, 'latest', lambda version: calls.append(version))
    def scheduled():
        run_in(worker, worker.action_scheduled_updates({})).result(5)
    config.check_updates = False
    scheduled()
    assert not calls
    config.check_updates = True
    scheduled()
    scheduled()
    assert len(calls) == 1 and config.last_update_check > 0
    config.last_update_check -= 86401
    scheduled()
    assert len(calls) == 2


@pytest.mark.parametrize(('saved', 'visible'), [('2.0.0', '2.0.0'), ('1.2.3', ''), ('2.0.0-rc.1', '')])
def test_footer_restores_only_newer_stable_version(monkeypatch, tmp_path, request, saved, visible):
    import dj_digger
    from dj_digger.config import AppConfig

    monkeypatch.setattr(dj_digger, '__version__', '1.2.3')
    config = AppConfig(tmp_path / 'config.json')
    config.available_update_version = saved
    config.save()
    _, events = request.getfixturevalue('backend')
    assert wait_event(events, 'updateAvailable') == {'version': visible}


def test_footer_rechecks_latest_and_preserves_advertised_version_offline(backend, monkeypatch, tmp_path):
    from dj_digger.config import AppConfig
    from dj_digger.gui import updates

    worker, events = backend
    assert wait_event(events, 'updateAvailable') == {'version': ''}
    calls = []
    def latest(installed):
        calls.append(installed)
        return ('2.0.0', [])
    monkeypatch.setattr(updates, 'latest', latest)
    monkeypatch.setattr(updates, 'target', lambda version: ('manual', 'fixture'))
    # The daily check only lights the status bar's icon; the dialog comes with a click on it.
    worker.submit('updates', {'automatic': True})
    assert wait_event(events, 'updateAvailable') == {'version': '2.0.0'}
    assert qt.wait(lambda: not worker.checking_update) and not worker.questions
    assert AppConfig(tmp_path / 'config.json').available_update_version == '2.0.0'
    worker.submit('updates')
    assert wait_event(events, 'updateAvailable') == {'version': '2.0.0'}
    question = wait_event(events, 'question')
    assert question['title'] == 'Desktop update available'
    assert len(calls) == 2
    worker.answer(question['id'], None)
    wait_event(events, 'dismiss')

    def offline(installed):
        raise OSError('Release service offline')
    monkeypatch.setattr(updates, 'latest', offline)
    worker.submit('updates')
    assert next_of(events, 'error')[1]['text'] == 'Release service offline'
    assert AppConfig(tmp_path / 'config.json').available_update_version == '2.0.0'
    monkeypatch.setattr(updates, 'latest', lambda installed: None)
    worker.submit('updates')
    assert wait_event(events, 'updateAvailable') == {'version': ''}
    assert wait_event(events, 'message')['text'] == 'You have the latest desktop version'
    assert AppConfig(tmp_path / 'config.json').available_update_version == ''
