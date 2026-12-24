"""The profile panel (listing, choice, import) and the library answers behind the "On disk" badges."""
import asyncio

import pytest

pytest.importorskip('PySide6')
from qt import desk, run_in, wait_event  # noqa: E402

from dj_digger.crate_models import CrateRecord  # noqa: E402
from dj_digger.db import Database  # noqa: E402
from dj_digger.gui.backend import Dismissed  # noqa: E402
from dj_digger.gui.import_queue import WAITING_IMPORTS  # noqa: E402
from dj_digger.models import Crate, Track  # noqa: E402
from dj_digger.services.profile_import import import_profile, list_profile  # noqa: E402
from dj_digger.soundcloud_errors import SoundCloudError  # noqa: E402

URL = 'https://soundcloud.com/owner'


class Profile:
    """owner (5) made a public and a private set; a set by someone else is on the same pages."""
    oauth_token = 'token'

    def __init__(self, me=5):
        self.me, self.read = me, []

    def close(self):
        pass

    def resolve(self, url):
        assert url == URL
        return dict(id=5, kind='user', username='The Owner', likes_count=7)

    def _request(self, url, params):
        rows = [(10, 5, 'public', 'Mine'), (11, 6, 'public', 'Liked set'), (12, 5, 'private', 'Secret')]
        return {'collection': [dict(id=i, user_id=user, sharing=sharing, title=title, track_count=1)
                               for i, user, sharing, title in rows], 'next_href': None}

    def _get(self, path, **params):
        if path == '/me':
            if isinstance(self.me, Exception):
                raise self.me
            return {'id': self.me}
        if path == '/tracks':
            return [dict(id=1, title='One', permalink_url=URL + '/one')]
        self.read.append(path)
        return dict(id=int(path.rsplit('/', 1)[1]), title='Set', track_count=1, tracks=[{'id': 1}], permalink_url=f'{URL}/sets/{path[-2:]}')


@pytest.mark.parametrize(('me', 'token', 'titles'), [(5, 'token', ['Mine', 'Secret']), (6, 'token', ['Mine']), (5, '', ['Mine']),
                                                      (SoundCloudError('expired', status_code=401), 'token', ['Mine'])])
def test_private_playlists_are_listed_only_for_their_signed_in_owner(me, token, titles):
    client = Profile(me)
    client.oauth_token = token
    found = list_profile(client, URL)
    assert [row['title'] for row in found['playlists']] == titles
    assert found['own'] is (titles[-1] == 'Secret') and found['name'] == 'The Owner' and found['likes'] == 7


def test_only_the_chosen_playlists_are_read_and_a_vanished_one_is_named(tmp_path):
    db, client = Database(tmp_path / 'test.db'), Profile()
    try:
        report = import_profile(client, db, URL, private=True, only={12: 'Secret', 99: 'Gone'})
    finally:
        db.close()
    assert client.read == ['/playlists/12']
    assert [(row['title'], row['status']) for row in report] == [('Secret', 'imported'), ('Gone', 'skipped')]


@pytest.fixture
def panel(backend, monkeypatch):
    """The backend with a fake profile, the browser's reply and the calls that collect likes."""
    worker, events = backend
    client = Profile()
    monkeypatch.setattr(type(worker.services), 'client', property(lambda self: client))
    worker.services._client = client
    worker.browser_ready = True
    replies = []
    request = {'op': 'import', 'url': URL + '/sets', 'date': '2026-12-24', 'request': 'one', 'reply': replies.append}
    return worker, events, replies, request


def test_the_browser_hears_that_the_panel_opened_not_what_was_chosen(panel, monkeypatch):
    worker, events, replies, request = panel
    likes = []
    monkeypatch.setattr(worker.services.collection, 'collect', lambda target, *args, **kwargs: likes.append(target))
    task = run_in(worker, worker.action_remote(request))
    shown = wait_event(events, 'profilePanel')
    assert shown['loading'] and shown['playlists'] == [] and shown['name'] == 'owner'
    rows = wait_event(events, 'profileRows')
    assert [row['title'] for row in rows['playlists']] == ['Mine', 'Secret'] and rows['id'] == shown['id']
    assert replies == [], 'the window has not shown it yet'
    shown['shown']()
    run_in(worker, asyncio.sleep(.05)).result(5)
    assert replies == ['accepted'] and not task.done()
    # A full line refuses the import: the same panel comes back with its ticks.
    lock = worker.services.operations.start('Downloading')
    worker.waiting_imports.extend([(('dig', str(n)), 'dig', '', {}) for n in range(WAITING_IMPORTS)])
    worker.answer(shown['id'], {'ids': ['10'], 'likes': True})
    again = wait_event(events, 'profilePanel')
    assert again['error'] and again['ticked'] == ['10'] and again['likesTicked'] is True and not again['loading']
    worker.waiting_imports.clear()
    worker.services.operations.finish(lock)
    worker.answer(again['id'], {'ids': ['10', '777'], 'likes': True})
    result = wait_event(events, 'question')
    assert result['title'] == 'Profile import' and result['fields'][0]['args'] == [1, 2]
    assert likes == [URL + '/likes'] and worker.services.client.read == ['/playlists/10']
    worker.answer(result['id'], {})
    task.result(5)
    assert worker.profile_panel == ''


def test_a_closed_panel_imports_nothing_and_a_new_profile_takes_it_over(panel):
    worker, events, _, request = panel
    first = run_in(worker, worker.action_remote(request))
    one = wait_event(events, 'profilePanel')
    second = run_in(worker, worker.action_profile_panel({'url': URL, 'opened': None}))
    two = wait_event(events, 'profilePanel')
    with pytest.raises(Dismissed):
        first.result(5)
    assert worker.profile_panel == two['id'] != one['id']
    worker.answer(two['id'], {'ids': [], 'likes': False})  # nothing ticked
    second.result(5)
    assert worker.services.client.read == [] and worker.services.operations.active() is None


def test_the_window_ticks_playlists_but_not_the_likes(app, tmp_path):
    with desk(tmp_path) as ui:
        shown = []
        base = dict(id='p1', url=URL, name='The Owner', loading=True, error='', playlists=[], likes=0, own=False)
        ui.bridge.receive('profilePanel', dict(base, shown=lambda: shown.append(1)))
        ui.settle()
        dialog = ui.qml('profileDialog.visible')
        assert dialog and shown == [1] and ui.qml('root.dialogOpen')
        assert not ui.qml('profileDialog.standardButton(Dialog.Ok).enabled')
        rows = [dict(id=2_000_000_010, title='Mine', count=3, private=False), dict(id=12, title='Secret', count=1, private=True)]
        ui.bridge.receive('profileRows', dict(base, id='other', loading=False, playlists=rows))
        assert ui.qml('profilePanel.playlists.length') == 0, 'rows of a closed panel'
        ui.bridge.receive('profileRows', dict(base, loading=False, playlists=rows, likes=7))
        ui.settle()
        assert ui.qml('profileDialog.standardButton(Dialog.Ok).enabled')
        ui.qml('profilePanel.toggle(1)')
        ui.qml('profileDialog.accept()')
        ident, values = ui.bridge.backend.answers[-1]
        assert ident == 'p1' and values['likes'] is False and list(values['ids']) == ['2000000010']
        ui.bridge.receive('dismiss', {'id': 'p1'})
        assert not ui.qml('profileDialog.visible')
        # Refused while something ran: the same ticks, and the reason.
        ui.bridge.receive('profilePanel', dict(base, id='p1b', shown=lambda: shown.append(2)))
        ui.settle()
        ui.bridge.receive('profilePanel', dict(base, id='p1c', shown=lambda: shown.append(3)))
        assert shown == [1, 2, 3], 'a panel that takes an open one over is confirmed too'
        ui.bridge.receive('dismiss', {'id': 'p1b'})
        assert ui.qml('profileDialog.visible')
        ui.bridge.receive('profilePanel', dict(base, id='p2', loading=False, playlists=rows, likes=7, ticked=['12'], likesTicked=True,
                                               error='Another task is running. Import again when it ends.', shown=lambda: None))
        ui.settle()
        ui.qml('profileDialog.reject()')
        assert ui.bridge.backend.answers[-1] == ('p2', None)
        assert ui.qml('JSON.stringify(profilePanel.answer())') == '{"ids":["12"],"likes":true}'


def test_only_tracks_with_a_present_file_are_on_disk_and_the_switch_stops_the_answers(backend, tmp_path):
    worker, _ = backend
    worker.services.config.soundcloud_badges = True
    state, answers = worker.services.state, []
    tracks = [Track(name, f'{URL}/{name}', id=number) for number, name in enumerate(('here', 'deleted', 'none'), 1)]
    tracks.append(Track('old', f'{URL}/old'))  # saved before IDs: keyed by its link
    save = lambda name, tracks: state.db.remember_collection(CrateRecord.from_crate(Crate(f'{URL}/sets/{name}', tracks, name)).to_json())  # noqa: E731
    save('a', tracks)
    file = tmp_path / 'here.mp3'
    file.write_bytes(b'x')
    for key, path in (('1', file), ('2', tmp_path / 'deleted.mp3'), (f'{URL}/old', file)):
        state.set_local_file(key, path)
    urls = [f'{URL}/{name}' for name in ('here', 'deleted', 'none', 'old', 'unknown')]
    ask = lambda: run_in(worker, worker.action_library_request({'urls': urls, 'reply': answers.append})).result(5)  # noqa: E731
    ask()
    state.set_local_file('3', file)  # downloaded a moment ago
    ask()
    worker.services.config.soundcloud_badges = False
    ask()
    assert answers == [[True, False, False, True, False], [True, False, True, True, False]]


def test_a_switched_off_badge_is_no_ability(backend):
    worker, _ = backend
    worker.browser_ready, worker.services.browser_link = True, object()
    seen = []
    worker.flush_browser = lambda: seen.append(worker.browser_state['abilities'])

    async def publish():
        for on in (True, False):
            worker.services.config.soundcloud_badges = on
            worker.publish_browser()
            await asyncio.sleep(.3)
            worker.browser_timer = None
    run_in(worker, publish()).result(5)
    assert seen == [['profile-panel', 'on-disk'], ['profile-panel']]
