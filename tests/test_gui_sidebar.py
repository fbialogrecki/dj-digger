"""The desktop sidebar: playlist and folder menus, counts, filter, sections and drag and drop."""
import os
from pathlib import Path

import pytest
import qt
from PySide6.QtCore import QMimeData, QPoint, QPointF, Qt, QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest
from qt import next_of, row, run_in, wait_event


def test_headers_count_active_tracks_and_a_renamed_title_survives_refresh(tmp_path):
    from dj_digger.db import Database

    db = Database(tmp_path / 'library.db')
    db.save_crate(dict(source='crate', title='SoundCloud', tracks=[dict(id=1), dict(id=2), dict(id=3)], partial=False))
    db.set_removed_tracks('crate', db.crate_generation('crate'), ['2'], True)
    [header] = db.list_crate_headers()
    assert header['count'] == 2
    assert db.rename_crate('crate', 'Mine') and not db.rename_crate('missing', 'x')
    updated = db.remember_collection(dict(source='crate', title='SoundCloud again', tracks=[dict(id=1)], partial=False),
                                     db.snapshot_generations())
    assert updated['title'] == 'Mine' and db.list_crate_headers()[0]['title'] == 'Mine'


def test_local_playlists_take_dropped_tracks_rename_and_duplicate(backend, tmp_path):
    worker, events = backend
    folder = tmp_path / 'music'
    folder.mkdir()
    for name in ('One - A.wav', 'Two - B.wav'):
        (folder / name).write_bytes(b'fixture')
    worker.submit('folder', {'path': str(folder)})
    view = wait_event(events, 'view')
    first, second = (row['key'] for row in view['rows'])
    target = dict(generation=view['generation'])

    def answer(values):
        question = wait_event(events, 'question')
        worker.answer(question['id'], values)
        return question

    worker.submit('save_playlist', dict(target, keys=[first]))
    answer({'title': 'Mine'})
    [mine] = wait_event(events, 'sidebar')['items']
    assert (mine['title'], mine['count']) == ('Mine', 1)
    worker.submit('add_to_playlist', dict(target, source=mine['source'], keys=[second]))
    assert wait_event(events, 'sidebar')['items'][0]['count'] == 2
    worker.submit('rename_playlist', {'source': mine['source']})
    assert answer({'title': 'Ours'})['fields'][0]['value'] == 'Mine'
    assert [item['title'] for item in wait_event(events, 'sidebar')['items']] == ['Ours']
    worker.submit('duplicate_playlist', {'source': mine['source']})
    answer({'title': 'Copy'})
    items = wait_event(events, 'sidebar')['items']
    assert sorted((item['title'], item['count']) for item in items) == [('Copy', 2), ('Ours', 2)]
    assert len({item['source'] for item in items}) == 2
    worker.submit('add_to_playlist', dict(target, source='https://soundcloud.com/a/sets/b', keys=[first]))
    kind, value = events.get(timeout=10)
    while kind != 'error':
        kind, value = events.get(timeout=10)
    assert value['text'] == 'This playlist is no longer in your library'


def test_a_local_playlist_exports_exactly_its_files_from_the_sidebar(backend, tmp_path):
    worker, events = backend
    folder = tmp_path / 'music'
    folder.mkdir()
    for name in ('One - A.wav', 'Two - B.wav', 'Three - C.wav'):
        (folder / name).write_bytes(b'fixture')
    worker.submit('folder', {'path': str(folder)})
    view = wait_event(events, 'view')
    keys = {Path(row['path']).name: row['key'] for row in view['rows']}
    worker.submit('save_playlist', dict(generation=view['generation'], keys=[keys['One - A.wav'], keys['Three - C.wav']]))
    question = wait_event(events, 'question')
    worker.answer(question['id'], {'title': 'Set'})
    [mine] = wait_event(events, 'sidebar')['items']
    # Not opened, nothing selected: the playlist's own files are what gets exported.
    worker.submit('export', {'source': mine['source']})
    form = wait_event(events, 'question')
    worker.answer(form['id'], dict({f['name']: f['value'] for f in form['fields']}, folder=str(tmp_path / 'out'), mode='copy'))
    review = wait_event(events, 'question')
    assert review['title'] == 'Review export'
    plan = next(f for f in review['fields'] if f['name'] == 'operations')['value']
    assert 'One - A.wav' in plan and 'Three - C.wav' in plan and 'Two - B.wav' not in plan
    worker.answer(review['id'], None)
    assert wait_event(events, 'message')['text'] == 'Cancelled'
    worker.submit('export', {'source': 'https://soundcloud.com/a/sets/b'})
    event = next_of(events, 'error')
    assert event[1]['text'] == 'Only local playlists can be exported'


def test_soundcloud_and_local_tracks_share_an_ordered_playlist(backend, tmp_path):
    from dj_digger.crate_models import CrateRecord
    from dj_digger.models import Track

    worker, events = backend
    state = worker.services.state
    snapshot = 'sc-snapshot:test'
    remotes = [Track(title, f'https://soundcloud.com/owner/{title.lower()}', id=i)
               for i, title in enumerate(('First', 'Second'), start=1)]
    state.db.save_crate(CrateRecord(snapshot, 'Snapshot', remotes, preserve_order=True).to_json())
    state.set('2', 'skip')
    worker.submit('refresh', {'source': snapshot})
    view = wait_event(events, 'view')
    assert [r['key'] for r in view['rows']] == ['1', '2']
    worker.submit('save_playlist', dict(generation=view['generation'], keys=['1', '2'], order=['2', '1']))
    question = wait_event(events, 'question')
    assert [(f['name'], f['value']) for f in question['fields']] == [
        ('title', ''), ('count', 'Selected tracks: {0}'), ('soundcloud', False), ('sharing', 'private')]
    worker.answer(question['id'], {'title': 'Set'})
    mine = next(i for i in wait_event(events, 'sidebar')['items'] if i['title'] == 'Set')

    folder = tmp_path / 'music'
    folder.mkdir()
    (folder / 'File.wav').write_bytes(b'audio')
    worker.submit('folder', {'path': str(folder)})
    folder_view = wait_event(events, 'view')
    [local] = folder_view['rows']
    worker.submit('add_to_playlist', dict(source=mine['source'], keys=[local['key']], generation=folder_view['generation']))
    wait_event(events, 'sidebar')
    worker.submit('load', {'source': mine['source']})
    mixed = wait_event(events, 'view')
    assert mixed['localPlaylist'] and mixed['mixedPlaylist'] and not mixed['local']
    assert [(r['key'], r['media']) for r in mixed['rows']] == [('2', False), ('1', False), (local['key'], True)]
    worker.submit('delete_files', dict(keys=[local['key']], generation=mixed['generation']))
    assert next_of(events, 'error')[1]['text'] == 'Open the folder to delete files'
    worker.submit('remove', dict(keys=['2', local['key']], generation=mixed['generation']))
    worker.answer(wait_event(events, 'question')['id'], {})
    remaining = next(i for i in wait_event(events, 'sidebar')['items'] if i['source'] == mine['source'])
    assert (remaining['count'], remaining['mediaCount']) == (1, 0)
    assert [r['key'] for r in wait_event(events, 'view')['rows']] == ['1']
    worker.submit('delete_playlist', {'source': snapshot})
    worker.answer(wait_event(events, 'question')['id'], {})
    assert [i['source'] for i in wait_event(events, 'sidebar')['items']] == [mine['source']]
    assert state.get('2') == 'skip' and (folder / 'File.wav').read_bytes() == b'audio'


def test_remote_playlist_creation_failure_keeps_the_new_local_playlist(backend):
    from dj_digger.crate_models import CrateRecord
    from dj_digger.models import Track

    worker, events = backend
    source = 'sc-snapshot:failure'
    track = Track('Track', 'https://soundcloud.com/owner/track', id=1)
    worker.services.state.db.save_crate(CrateRecord(source, 'Snapshot', [track]).to_json())

    async def fail(tracks, *, title, sharing):
        assert (title, sharing, [t.key for t in tracks]) == ('Local', 'public', ['1'])
        raise ValueError('Provider refused the request')

    worker.write_soundcloud_tracks = fail
    worker.submit('load', {'source': source})
    view = wait_event(events, 'view')
    worker.submit('save_playlist', dict(generation=view['generation'], keys=['1']))
    question = wait_event(events, 'question')
    worker.answer(question['id'], {'title': 'Local', 'soundcloud': True, 'sharing': 'public'})
    mine = next(i for i in wait_event(events, 'sidebar')['items'] if i['title'] == 'Local')
    assert mine['source'].startswith('local-playlist:') and mine['count'] == 1
    assert next_of(events, 'error')[1]['args'] == ['Local', 'Provider refused the request']


def test_soundcloud_write_stays_in_chosen_browser_when_accounts_differ(backend, monkeypatch):
    from concurrent.futures import Future
    from unittest.mock import Mock

    from dj_digger.models import Track

    worker, events = backend
    owner = 'https://soundcloud.com/owner'
    track = Track('First', owner + '/first', id=1)
    client = worker.services.client
    monkeypatch.setattr(client, '_get', lambda path: {'id': 11, 'permalink_url': owner})
    monkeypatch.setattr(client, 'hydrate_tracks', lambda ids, cancel: [track])
    browsers = [Mock(compatible=True, last_active=index, hello=dict(browser=name, permissions=True, playlistWrite=True))
                for index, name in enumerate(('chrome', 'firefox'))]
    link = Mock()
    link.connections.return_value = browsers
    monkeypatch.setattr(worker.services, 'browser_link', link)
    session = browsers[1].session.return_value
    session.error = None
    reply = Future()
    reply.set_exception(ValueError('Different browser account'))
    session.submit.return_value = (1, reply)
    result = run_in(worker, worker.write_soundcloud_tracks([track], title='Set'))
    choose = wait_event(events, 'question')
    assert choose['title'] == 'Choose the SoundCloud browser'
    worker.answer(choose['id'], {'browser': '1'})
    confirm = wait_event(events, 'question')
    assert {f['name']: f['value'] for f in confirm['fields']} == dict(account=owner, browser='firefox', playlist='Set', sharing='Private')
    worker.answer(confirm['id'], {})
    review = wait_event(events, 'question')
    assert review['fields'][0]['args'] == [0, 0]
    worker.answer(review['id'], {})
    with pytest.raises(ValueError, match='Different browser account'):
        result.result(timeout=5)
    browsers[0].session.assert_not_called()
    session.submit.assert_called_once()
    session.request.assert_called_once_with('playlist.review', {})
    session.close.assert_called_once()


@pytest.mark.parametrize('mode', ['auto', 'ask', 'off', None])
def test_imported_playlist_local_first_sync_choice(backend, mode, monkeypatch, tmp_path):
    from unittest.mock import AsyncMock

    from dj_digger.config import AppConfig
    from dj_digger.crate_models import CrateRecord
    from dj_digger.models import Track

    worker, events = backend
    source = 'https://soundcloud.com/test/sets/set'
    track = Track('New', 'https://soundcloud.com/test/new', id=12)
    db = worker.services.state.db
    db.save_crate(CrateRecord(source, 'Set', [], provider_id=7).to_json())  # legacy, owner unknown
    db.save_crate(CrateRecord('sc-snapshot:from', 'From', [track]).to_json())
    monkeypatch.setattr(worker, 'soundcloud_account', lambda: (True, 'test', 1))
    remote = AsyncMock(side_effect=ValueError('offline'))
    monkeypatch.setattr(worker, 'add_to_soundcloud_playlist', remote)
    worker.submit('load', {'source': 'sc-snapshot:from'})
    view = wait_event(events, 'view')
    def add():
        return run_in(worker, worker.dispatch('add_to_playlist', dict(
            source=source, keys=['12'], generation=view['generation'])))

    result = add()
    question = wait_event(events, 'question')
    assert question['title'] == 'SoundCloud playlist sync'
    assert [t.key for t in worker.services.library.load(source).active_tracks] == ['12']
    remote.assert_not_awaited()
    worker.answer(question['id'], {'playlist_sync': mode} if mode else None)
    result.result(5)
    assert AppConfig(tmp_path / 'config.json').playlist_sync == (mode or '')
    if mode:
        add().result(5)  # Idempotent locally; a repeated send can retry a failed remote addition.
    if mode in ('auto', 'ask'):
        assert remote.await_count == 2
        assert remote.await_args.kwargs == {'confirm': mode == 'ask'}
        assert next_of(events, 'error')[1]['text'] == 'Saved in DJ Digger. SoundCloud sync failed: {0}'
    else:
        remote.assert_not_awaited()
    assert [t.key for t in worker.services.library.load(source).active_tracks] == ['12']


def test_only_current_account_playlists_are_remote_destinations(backend, monkeypatch):
    from dj_digger import auth
    from dj_digger.crate_models import CrateRecord
    from dj_digger.models import Track

    worker, events = backend
    owned = 'https://soundcloud.com/owner/sets/owned'
    other = 'https://soundcloud.com/other/sets/owned'
    snapshot = 'sc-snapshot:owned'
    track = Track('Track', 'https://soundcloud.com/owner/track', id=1)
    for source, owner in ((owned, 1), (other, 2), (snapshot, 1)):
        record = CrateRecord(source, source, [track], provider_id=5, owner_id=owner)
        worker.services.state.db.save_crate(record.to_json())
    auth.save_token('fixture-account', 'owner', 1)
    worker.submit('account')
    items = wait_event(events, 'sidebar')['items']
    assert {item['source'] for item in items if item['owned']} == {owned}

    worker.services.config.playlist_sync = 'auto'

    async def add(source, tracks, *, confirm):
        assert not confirm
        assert source == owned and [t.key for t in tracks] == ['1']
        worker.send('message', {'text': 'Called remote adapter'})

    worker.add_to_soundcloud_playlist = add
    worker.submit('load', {'source': snapshot})
    view = wait_event(events, 'view')
    selected = dict(generation=view['generation'], keys=['1'])
    worker.submit('add_to_playlist', dict(selected, source=owned))
    assert wait_event(events, 'message')['text'] == 'Added {0}, already present {1}.'
    assert wait_event(events, 'message')['text'] == 'Called remote adapter'
    worker.submit('add_to_playlist', dict(selected, source=snapshot))
    assert next_of(events, 'error')[1]['text'] == 'Recommendation snapshots are read-only'

    monkeypatch.setenv('SOUNDCLOUD_OAUTH_TOKEN', 'another-account')
    worker.submit('account')
    assert not any(item['owned'] for item in wait_event(events, 'sidebar')['items'])


@pytest.mark.parametrize(('stored_id', 'actual_owner', 'slug', 'confirm'), [
    (5, 1, 'mine', True), (None, 1, 'mine', False), (5, 2, 'mine', True),
    (5, 1, 'unrelated', True), (5, 1, 'unrelated', False),
])
def test_legacy_remote_destination_verified_before_confirmation(backend, monkeypatch, caplog, stored_id, actual_owner, slug, confirm):
    import logging
    import re
    from unittest.mock import Mock

    from dj_digger import auth
    from dj_digger.crate_models import CrateRecord
    from dj_digger.models import Track

    worker, events = backend
    profile = 'https://soundcloud.com/owner'
    source = profile + '/sets/mine'
    track = Track('Track', profile + '/track', id=3)
    db = worker.services.state.db
    db.save_crate(CrateRecord(source, 'Saved title', [track], provider_id=stored_id).to_json())
    db.save_crate(CrateRecord(profile, 'Non-set', [track], provider_id=5, owner_id=1).to_json())
    auth.save_token('fixture-account', 'owner', 1)
    client = worker.services.client
    detail = dict(kind='playlist', id=5, user_id=actual_owner, permalink_url=profile + '/sets/' + slug,
                  title='Current title', tracks=[{'id': 3}], track_count=1)
    get = Mock(side_effect=lambda path: {'id': 1, 'permalink_url': profile} if path == '/me' else detail)
    resolve = Mock(return_value=detail)
    monkeypatch.setattr(client, '_get', get)
    monkeypatch.setattr(client, 'resolve', resolve)
    monkeypatch.setattr(client, 'hydrate_tracks', lambda ids, cancel: [track])
    browser = Mock(compatible=True, last_active=2, hello=dict(browser='chrome', permissions=True, playlistWrite=True))
    older = Mock(compatible=True, last_active=1, hello=browser.hello)
    session = browser.session.return_value
    session.error = None
    link = Mock()
    link.connections.return_value = [browser] if confirm else [older, browser]
    monkeypatch.setattr(worker.services, 'browser_link', link)
    worker.submit('account')
    items = {p['source']: p for p in wait_event(events, 'sidebar')['items']}
    assert items[source]['verifyOwner'] and not items[source]['owned']
    assert not items[profile]['verifyOwner'] and not items[profile]['owned']
    get.assert_not_called()
    resolve.assert_not_called()

    caplog.set_level(logging.INFO, logger='dj_digger')
    result = run_in(worker, worker.add_to_soundcloud_playlist(source, [track], confirm=confirm))
    if actual_owner != 1 or slug != 'mine':
        with pytest.raises(ValueError, match='confirm the playlist and its owner'):
            result.result(timeout=5)
    else:
        if confirm:
            question = wait_event(events, 'question')
            assert {f['name']: f['value'] for f in question['fields']}['playlist'] == 'Current title'
            worker.answer(question['id'], {})
        result.result(timeout=5)
        assert db.load_crate(source)['owner_id'] == 1
        if stored_id is None:
            resolve.assert_called_once_with(source)
    older.session.assert_not_called()
    session.submit.assert_not_called()  # A confirmed duplicate or rejected ownership never writes.
    browser.session.assert_not_called()  # an existing playlist goes through the API; the browser only if refused
    boundaries = [r.getMessage() for r in caplog.records if 'name=SoundCloud playlist sync' in r.getMessage()]
    assert len(boundaries) == 2
    op = re.search(r'op=([0-9a-f]{8})', boundaries[0])[1]
    assert boundaries[1].startswith(f'Operation ended: op={op} name=SoundCloud playlist sync')
    assert 'elapsed=' in boundaries[1] and 'soundcloud.com' not in '\n'.join(boundaries)


@pytest.mark.parametrize('status', [200, 403])
def test_adding_to_an_owned_playlist_uses_the_api_and_the_browser_only_when_refused(backend, monkeypatch, status):
    """Send to an owned set writes through SoundCloud's API; only a refusal starts the closed browser."""
    from concurrent.futures import Future
    from unittest.mock import Mock

    from dj_digger import auth
    from dj_digger.crate_models import CrateRecord
    from dj_digger.models import Track

    worker, events = backend
    profile = 'https://soundcloud.com/owner'
    source = profile + '/sets/mine'
    known = {3: Track('Old', profile + '/old', id=3), 4: Track('New', profile + '/new', id=4)}
    db = worker.services.state.db
    db.save_crate(CrateRecord(source, 'Saved title', [known[3]], provider_id=5, owner_id=1).to_json())
    auth.save_token('fixture-account', 'owner', 1)
    client = worker.services.client
    members, puts, opened = [3], [], []

    def detail():
        return dict(kind='playlist', id=5, user_id=1, permalink_url=source, title='Current title',
                    tracks=[{'id': i} for i in members], track_count=len(members))

    def put(identifier, tracks):
        assert identifier == 5
        puts.append(list(tracks))
        if status == 200:
            members[:] = tracks
        return status

    monkeypatch.setattr(client, '_get', lambda path, **params: {'id': 1, 'permalink_url': profile} if path == '/me' else detail())
    monkeypatch.setattr(client, 'resolve', lambda url: detail())
    monkeypatch.setattr(client, 'hydrate_tracks', lambda ids, cancel=None: [known[i] for i in ids])
    monkeypatch.setattr(client, 'put_playlist_tracks', put)
    browser = Mock(compatible=True, last_active=1, hello=dict(browser='chrome', permissions=True, playlistWrite=True))
    session = browser.session.return_value
    session.error = None

    def submit(command, args):
        assert command == 'playlist.writeTrack' and args['destination'] == source
        members.append(4)  # what the extension's click did
        reply = Future()
        reply.set_result({'destination': source})
        return 1, reply

    session.submit.side_effect = submit
    link = Mock()
    link.connections.side_effect = lambda: [browser] if opened else []

    def open_url(url, choice):
        opened.append(url)
        return True

    monkeypatch.setattr('dj_digger.browser.open_url', open_url)
    monkeypatch.setattr(worker.services, 'browser_link', link)
    worker.submit('account')
    wait_event(events, 'sidebar')
    run_in(worker, worker.add_to_soundcloud_playlist(source, [known[4]], confirm=False)).result(timeout=5)
    assert puts == [[3, 4]] and members == [3, 4]
    assert [t['id'] for t in db.load_crate(source)['tracks']] == [3, 4]
    if status == 200:
        assert opened == [] and not browser.session.called
    else:
        assert opened == ['https://soundcloud.com'] and session.submit.call_count == 1


def test_folder_menu_pins_unpins_and_unhides_the_folder_it_names(backend, tmp_path):
    worker, events = backend
    folder = tmp_path / 'Sets'
    folder.mkdir()
    worker.submit('pin', {'path': str(folder)})
    assert wait_event(events, 'sidebar')['pinned'] == [str(folder)]
    worker.submit('unpin', {'path': str(folder) + os.sep})
    assert wait_event(events, 'sidebar')['pinned'] == []
    worker.submit('hide_folder', {'path': str(folder)})
    assert wait_event(events, 'sidebar')['hidden'] == [str(folder)]
    worker.submit('unhide_folder', {'path': str(folder)})
    assert wait_event(events, 'sidebar')['hidden'] == []


def test_music_folders_rescan_and_match_names_below(app, tmp_path):

    from dj_digger.gui.directories import NESTED, OWN, DirectoryModel, MusicFolders

    (tmp_path / 'House' / 'Deep').mkdir(parents=True)
    (tmp_path / 'House' / 'Deep' / 'set.mp3').write_bytes(b'')
    source = DirectoryModel()
    folders = MusicFolders(source)
    try:
        source.setRootPath(str(tmp_path))
        folders.set_roots([str(tmp_path / 'House')])
        assert qt.wait(lambda: folders.music(str(tmp_path / 'House')) == NESTED)
        (tmp_path / 'House' / 'loose.wav').write_bytes(b'')
        folders.rescan(str(tmp_path / 'House'))
        assert qt.wait(lambda: folders.music(str(tmp_path / 'House')) == OWN)
        def house():  # Proxy indexes do not outlive a refilter.
            return folders.mapFromSource(source.index(str(tmp_path / 'House')))
        source.fetchMore(source.index(str(tmp_path / 'House')))
        assert qt.wait(lambda: folders.rowCount(house()))
        assert folders.matches(house(), 'DEEP') and folders.matches(house(), 'hou') and folders.matches(house(), '')
        assert not folders.matches(house(), 'techno')
    finally:
        folders.stop()


LOCAL, REMOTE = 'local-playlist:1', 'https://soundcloud.com/a/sets/x'


@pytest.fixture
def sidebar(app, tmp_path):
    """The window with a local and a remote playlist, the pinned folder Sets and the hidden one Music/Secret."""
    for name in ('Downloads', 'Music', 'Sets'):
        (tmp_path / 'home' / name).mkdir(parents=True)
    with qt.desk(tmp_path / 'home') as ui:
        ui.home, ui.calls = tmp_path / 'home', ui.bridge.backend.calls
        fill(ui)
        yield ui


def fill(ui, media=3, **values):
    ui.bridge.receive('sidebar', dict(dict(
        items=[dict(title='Mine', source=LOCAL, count=3, mediaCount=media), dict(title='Set', source=REMOTE, count=12, mediaCount=0)],
        pinned=[str(ui.home / 'Sets')], hidden=[str(ui.home / 'Music' / 'Secret')]), **values))
    ui.settle()


def test_qml_playlists_are_filtered_folded_and_opened(sidebar):
    ui, calls, qml = sidebar, sidebar.calls, sidebar.qml

    def shown():
        """Which playlists and folders the sidebar lists."""
        return [name for name in ('playlist-' + LOCAL, 'playlist-' + REMOTE, 'root-downloads', 'root-' + str(ui.home / 'Sets'))
                if (item := ui.item(name)) and item.parentItem().isVisible()]

    everything = shown()
    assert len(everything) == 4 and ui.item('playlistCount', ui.item('playlist-' + LOCAL)).property('text') == '3'
    qml('sidebarFilter.text = "SET"')
    ui.settle()
    assert shown() == everything[1::2]
    qml('sidebarFilter.text = ""')
    # A header folds its section away and back; the state is what gui.json saves.
    for folded in ('playlists', ''):
        ui.click(ui.item('playlistsHeader'))
        assert ui.item('playlistList').isVisible() == (not folded) and qml('root.sidebarCollapsed.join()') == folded
    qml('root.sidebarCollapsed = ["folders"]')
    ui.click(ui.item('playlistsHeader'))
    assert qml('root.sidebarCollapsed.join()') == 'folders,playlists'
    qml('root.sidebarCollapsed = []')
    ui.settle()
    # Arrows and Enter open a playlist as a click does.
    qml('playlistList.forceActiveFocus()')
    for key in (Qt.Key_Down, Qt.Key_Up, Qt.Key_Return):
        ui.key(key)
    assert [call for call in calls if call[0] == 'load'] == [('load', {'source': LOCAL})]
    ui.click(ui.item('playlist-' + LOCAL))
    ui.click(ui.item('playlist-' + REMOTE), modifier=Qt.ControlModifier)
    assert qml('root.selectedPlaylists.join("|")') == f'{LOCAL}|{REMOTE}'
    qml(f'root.playlistMenuAt("{LOCAL}"); playlistMenu.itemAt(8).triggered(); playlistMenu.close()')
    assert calls[-1] == ('delete_playlist', {'sources': [LOCAL, REMOTE]})
    # A long press opens the menu without opening the playlist.
    calls.clear()
    hints, point = QGuiApplication.styleHints(), qt.center(ui.item('playlist-' + LOCAL))
    interval = hints.mousePressAndHoldInterval()
    try:
        hints.setMousePressAndHoldInterval(50)
        QTest.mousePress(ui.window, Qt.LeftButton, pos=point)
        assert ui.wait(lambda: qml('playlistMenu.visible'))
        QTest.mouseRelease(ui.window, Qt.LeftButton, pos=point)
    finally:
        hints.setMousePressAndHoldInterval(interval)
    assert qml('playlistMenu.source') == LOCAL and not calls


def test_qml_playlist_and_folder_menus_act_on_the_row_they_opened_on(sidebar):
    ui, calls, qml = sidebar, sidebar.calls, sidebar.qml

    def pick(menu, target, index):
        """The backend call of an entry, or what the entry shows when it is hidden."""
        qml(f'root.{menu}At("{target}")')
        if not qml(f'{menu}.itemAt({index}).visible'):
            qml(f'{menu}.close()')
            return None
        qml(f'{menu}.itemAt({index}).triggered(); {menu}.close()')
        return calls[-1]

    assert pick('playlistMenu', REMOTE, 1) == ('refresh', {'source': REMOTE})
    assert pick('playlistMenu', REMOTE, 2) == ('restore', {'source': REMOTE})
    assert pick('playlistMenu', LOCAL, 3) == ('rename_playlist', {'source': LOCAL})
    assert pick('playlistMenu', LOCAL, 5) == ('export', {'source': LOCAL})
    # Only a local playlist's files can be exported, and only a set the signed-in account owns synchronized.
    assert [qml(f'playlistMenu.itemAt({i}).text') for i in (5, 6)] == ['Export audio…', 'Sync with SoundCloud…']
    assert [pick('playlistMenu', REMOTE, index) for index in (4, 5, 6)] == [None] * 3
    for count in (1, 0):  # some or no files here
        fill(ui, media=count)
        qml(f'root.playlistMenuAt("{LOCAL}")')
        assert qml('playlistMenu.itemAt(5).text') == f'Export local files ({count})…'
        assert qml('playlistMenu.itemAt(5).enabled') == bool(count)
        qml('playlistMenu.close()')
    sets = (ui.home / 'Sets').as_posix()
    for index, action in ((8, 'unpin'), (1, 'analyze_folder')):
        name, values = pick('folderMenu', sets, index)
        assert name == action and Path(values['path']) == ui.home / 'Sets'
    assert qml('folderMenu.itemAt(8).text') == 'Unpin folder'
    # Hidden folders come back from the Folders menu.
    secret = str(ui.home / 'Music' / 'Secret')
    assert qml('hiddenFoldersMenu.itemAt(1).text') == secret
    qml('hiddenFoldersMenu.itemAt(1).triggered()')
    assert calls[-1] == ('unhide_folder', {'path': secret})


def test_qml_tracks_and_folders_are_dropped_on_the_sidebar(sidebar):
    ui, calls = sidebar, sidebar.calls
    ui.bridge.receive('view', dict(title=str(ui.home / 'Music'), source='', local=True, generation=5,
                                   rows=[dict(row(f'local:{i}', f'Track {i}'), local=True) for i in range(3)]))
    ui.settle()
    table, target = ui.item('trackTable'), qt.center(ui.item('playlist-' + LOCAL))
    first, second = (table.mapToScene(QPointF(300, qt.qml(ui.window, 'rowHeight') * (i + .5))).toPoint() for i in (0, 1))
    # The very first press can copy one track; dragging a selected row takes every selected one, in the visible order.
    for keys in (['local:1'], ['local:0', 'local:1']):
        QTest.mousePress(ui.window, Qt.LeftButton, pos=second)
        for step in range(1, 5):
            QTest.mouseMove(ui.window, second + (target - second) * step / 4)
            ui.settle()
        assert ui.item('trackDrag').isVisible()
        QTest.mouseRelease(ui.window, Qt.LeftButton, pos=target)
        assert not ui.item('trackDrag').isVisible()
        assert calls[-1] == ('add_to_playlist', dict(source=LOCAL, keys=keys, generation=5))
        QTest.mouseClick(ui.window, Qt.LeftButton, Qt.ControlModifier, first)
    # A folder dropped on the Folders section from a file manager is added.
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(ui.home / 'Sets'))])
    for event in qt.file_drop_events(qt.center(ui.item('foldersHeader')), mime):
        QGuiApplication.sendEvent(ui.window, event)
    assert calls[-1][0] == 'add_folder' and Path(calls[-1][1]['path']) == ui.home / 'Sets'


def test_qml_long_sidebar_sections_scroll_apart_and_keep_the_divider(sidebar):
    ui, qml, height = sidebar, sidebar.qml, sidebar.qml('playlistsPane.height')
    pinned = [str(ui.home / f'Folder {i}') for i in range(50)]
    for path in pinned:
        Path(path).mkdir()
    fill(ui, items=[dict(title=f'Set {i}', source=f'sc:{i}') for i in range(50)], pinned=pinned)
    assert qml('playlistsPane.height') == height
    assert qml('playlistList.contentHeight > playlistList.height && foldersScroll.contentHeight > foldersScroll.height')
    qml('playlistList.contentY += 120')
    assert (qml('playlistList.contentY'), qml('foldersScroll.contentItem.contentY')) == (120, 0)
    # The divider can be dragged, and keeps its share when the window grows.
    start = qt.center(ui.item('sidebarSectionHandle'))
    target = start + QPoint(0, 45)
    QTest.mousePress(ui.window, Qt.LeftButton, pos=start)
    QTest.mouseMove(ui.window, target)
    QTest.mouseRelease(ui.window, Qt.LeftButton, pos=target)
    ui.settle()
    assert qml('playlistsPane.height') == height + 45
    share = ui.window.property('sidebarSplit')
    ui.window.setHeight(ui.window.height() + 80)
    ui.settle()
    assert share > .5 and qml('playlistsPane.height') == pytest.approx(qml('sidebarSections.available') * share, abs=1)


def test_batch_delete_confirms_once_and_preserves_source_numbers(backend):
    from dj_digger.crate_models import CrateRecord
    from dj_digger.models import Track

    worker, events = backend
    db = worker.services.state.db
    tracks = [Track(str(i), '', id=i) for i in [1, 2, 3, 2]]
    for source in ('a', 'b', 'c'):
        db.save_crate(CrateRecord(source, source.upper(), tracks, removed_track_keys=['3'], new_track_keys=['2']).to_json())
    worker.submit('load', {'source': 'a'})
    values = wait_event(events, 'view')
    assert [(r['key'], r['position']) for r in values['rows']] == [('2', 2), ('2', 4), ('1', 1)]
    old = db.snapshot_generations()
    for answer in (None, {}):
        worker.submit('delete_playlist', {'sources': ['a', 'b', 'a', 'missing']})
        question = wait_event(events, 'question')
        assert question['body'] == 'A\nB'
        assert db.load_crate('a') and db.load_crate('b')
        worker.answer(question['id'], answer)
        wait_event(events, 'dismiss')
    assert [p['source'] for p in wait_event(events, 'sidebar')['items']] == ['c']
    assert wait_event(events, 'view')['source'] == ''
    assert db.remember_collection(CrateRecord('b', 'B', tracks).to_json(), old) is None
