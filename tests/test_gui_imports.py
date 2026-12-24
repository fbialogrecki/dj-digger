"""Provider playlist imports in the desktop: CSV forms, drops, prompts, the recovery choice, YouTube
attribution and link summaries, with the real backend or the real window (offline)."""
import json
import time
from pathlib import Path

import pytest
import qt
from PySide6.QtCore import QPointF, Qt, QUrl
from qt import online_rows

from dj_digger.services import youtube_auth
from tests.test_backend_imports import dispatch
from tests.test_youtube import API
from tests.test_youtube import MUSIC as API_MUSIC
from tests.test_youtube import URL as API_URL
from tests.test_youtube import VIDEO as API_VIDEO

SPOTIFY = '0123456789abcdefghijAB'
URL = 'https://www.youtube.com/playlist?list=PL0123456789'
MUSIC = URL.replace('www.youtube.com', 'music.youtube.com')
MARKER = 'Secret Mix Video'


def until(events, *kinds):
    """The next event of one of ``kinds``, with every event seen before it (errors included)."""
    seen = []
    deadline = time.monotonic() + 10
    while True:
        kind, value = events.get(timeout=max(.1, deadline - time.monotonic()))
        seen.append((kind, value))
        if kind in kinds:
            return kind, value, seen


def run(worker, action, **values):
    worker.submit(action, values)


def spotify_csv(path, title='Track'):
    path.write_text(f'ID,Title\n{SPOTIFY},{title}\n', encoding='utf-8')
    return path


def imported_view(worker, events, tmp_path):
    run(worker, 'import_csv', provider='spotify', path=str(spotify_csv(tmp_path / 'list.csv')))
    _, view, _ = until(events, 'view')
    until(events, 'providerImport')
    return view


# --- Summaries: a failed or cancelled read leaves the open view and its context as they were ---

BAD_SUMMARIES = [
    ('bad.json', 'broken line\n', 'Line {0}: {1}', [1, ['This JSON summary is damaged.']]),
    ('bad.csv', 'category,artist,title,track_url,shop_link\nshop,A,B,javascript:alert(1),\n',
     'Line {0}: {1}', [2, ['This row of the summary is not a valid track link.']]),
    ('export.csv', f'ID,Title\n{SPOTIFY},Track\n', 'Line {0}: {1}', [1, [
        'This CSV file is not a DJ Digger link summary. Import playlist exports from Spotify, TIDAL or YouTube '
        'with Import playlist from CSV file.']]),
    ('gone.json', None, 'The summary file is no longer there.', None),
    ('old.yaml', 'shop: []\n', 'Summaries saved as YAML are no longer read. Export the links again as JSON or CSV.', None),
    ('latin.csv', b'category,artist,title,track_url,shop_link\nshop,\xe9,B,https://soundcloud.com/a/b,\n',
     'Line {0}: {1}', [2, ['The summary file is not UTF-8 text.']]),
]


def test_a_summary_that_cannot_be_read_keeps_the_view_and_says_why(backend, tmp_path, caplog):
    worker, events = backend
    view = imported_view(worker, events, tmp_path)
    first = view['rows'][0]['key']
    for name, content, text, args in BAD_SUMMARIES:
        path = tmp_path / ('private-' + name)
        if content is not None:
            path.write_bytes(content if isinstance(content, bytes) else content.encode())
        run(worker, 'import_summary', path=str(path))
        _, error, seen = until(events, 'error')
        assert error['text'] == text and error.get('args') == args, name
        assert not [kind for kind, _ in seen if kind == 'view'], 'no new view before the file is valid'
        assert 'private-' not in caplog.text and str(tmp_path) not in json.dumps(error)
    # The same visible rows still take a decision under their own playlist.
    run(worker, 'mark', generation=view['generation'], keys=[first], status='skip')
    _, patch, _ = until(events, 'rowPatch')
    assert patch['generation'] == view['generation']
    assert worker.services.state.get(first, worker.view_scope()) == 'skip'


def test_summary_csv_exported_with_a_bare_name_opens_again(backend, tmp_path):
    worker, events = backend
    worker.rows = online_rows(1)
    run(worker, 'summary', keys=['1'], generation=0)
    _, question, _ = until(events, 'question')
    assert question['fields'][0]['filters'][0][0] == 'Link summaries'
    worker.answer(question['id'], {'path': str(tmp_path / 'links.json'), 'format': 'csv'})
    _, retry, _ = until(events, 'question')
    assert retry['error'] == 'A CSV summary needs a file name ending in .csv'
    assert retry['fields'][0]['value'] == str(tmp_path / 'links.json'), 'the typed path stays as typed'
    worker.answer(retry['id'], {'path': str(tmp_path / 'links'), 'format': 'csv'})
    assert qt.wait((tmp_path / 'links.csv').exists, 10000)
    generation = worker.generation
    run(worker, 'import_summary', path=str(tmp_path / 'links.csv'))
    _, view, _ = until(events, 'view')
    assert view['title'] == 'links.csv' and len(view['rows']) == 1 and view['generation'] == generation + 1
    # The menu's own form names both kinds and keeps the view when dismissed.
    run(worker, 'import_summary')
    _, question, _ = until(events, 'question')
    assert question['fields'][0]['label'] == 'Summary file (JSON or CSV)'
    worker.answer(question['id'], None)
    time.sleep(.2)
    assert worker.generation == generation + 1 and worker.rows


# --- One CSV form for the menu, a drop, a Spotify or TIDAL link and a refresh ---

def test_csv_form_drop_link_and_refresh_take_one_path(backend, tmp_path):
    worker, events = backend
    run(worker, 'import_csv')
    _, form, _ = until(events, 'question')
    assert form['title'] == 'Import playlist from CSV file'
    fields = {f['name']: f for f in form['fields']}
    assert fields['provider']['kind'] == 'segment' and fields['provider']['value'] == 'spotify'
    assert [o[0] for o in fields['provider']['options']] == ['spotify', 'tidal', 'youtube', 'youtube_music']
    assert fields['path']['filters'] == [['CSV', '*.csv *.CSV']]
    assert fields['how_tidal']['requiresValue'] == 'tidal' and fields['how_tidal']['value'].count('\n') == 2
    assert (fields['exportify']['kind'], fields['exportify']['value']) == ('link', 'https://exportify.app/')
    assert fields['exportify']['requiresValue'] == 'spotify' and form['body'] == ''
    worker.answer(form['id'], {'provider': 'spotify', 'path': str(spotify_csv(tmp_path / 'set.csv'))})
    _, result, _ = until(events, 'providerImport')
    assert result['code'] == 'ok' and result['source'].startswith('csv:spotify:')
    source = result['source']

    # A dropped DJ Digger summary opens as one, with no question.
    summary = tmp_path / 'summary.csv'
    summary.write_text('category,artist,title,track_url,shop_link\nshop,A,B,https://soundcloud.com/a/b,\n', encoding='utf-8')
    run(worker, 'import_csv', path=str(summary))
    kind, view, _ = until(events, 'view', 'question')
    assert kind == 'view' and view['title'] == 'summary.csv'

    # A dropped playlist export asks only for its service.
    run(worker, 'import_csv', path=str(tmp_path / 'set.csv'))
    _, form, _ = until(events, 'question')
    asked = {f['name']: f['value'] for f in form['fields']}
    assert asked['path'] == str(tmp_path / 'set.csv')
    assert not {'how_spotify', 'exportify', 'how_tidal', 'tunemymusic'} & set(asked), 'the file is already there'
    worker.answer(form['id'], None)

    # A Spotify link explains the file; the bridge answers the code with the same form.
    run(worker, 'dig', target='https://open.spotify.com/playlist/abc', add=True)
    _, code, _ = until(events, 'providerImport')
    assert (code['code'], code['provider']) == ('csv', 'spotify')
    run(worker, 'import_csv', provider='tidal')
    _, form, _ = until(events, 'question')
    assert form['title'] == 'Import TIDAL playlist' and [f['name'] for f in form['fields']] == ['how_tidal', 'tunemymusic', 'path']
    assert form['body'].startswith('DJ Digger cannot read TIDAL links.')
    worker.answer(form['id'], None)

    # Refresh asks for the file under the playlist's own service, saying what stays.
    run(worker, 'import_csv', provider='spotify', target=source)
    _, form, _ = until(events, 'question')
    assert form['title'] == 'Update playlist from CSV file' and form['ok'] == 'Update'
    assert 'provider' not in {f['name'] for f in form['fields']} and 'how_update' in {f['name'] for f in form['fields']}
    worker.answer(form['id'], {'path': str(spotify_csv(tmp_path / 'set.csv', 'Revised'))})
    _, view, _ = until(events, 'view')
    assert view['source'] == source and view['rows'][0]['title'] == 'Revised'

    # A summary chosen in the playlist form is pointed to its own command.
    run(worker, 'import_csv')
    _, form, _ = until(events, 'question')
    worker.answer(form['id'], {'provider': 'spotify', 'path': str(summary)})
    _, error, _ = until(events, 'error')
    assert error['text'] == 'This file is a DJ Digger link summary. Open it with Import saved summary.'


OTHER = SPOTIFY[::-1]


def test_a_new_import_leaves_bad_rows_out_and_names_them(backend, tmp_path):
    worker, events = backend
    path = tmp_path / 'set.csv'
    path.write_text(f'ID,Title\n{SPOTIFY},Track\nbroken,Lost\n{OTHER},\n')
    run(worker, 'import_csv', provider='spotify', path=str(path))
    _, done, seen = until(events, 'providerImport')
    assert done['code'] == 'ok' and done['rows'] == [(3, 'identity'), (4, 'title')]
    assert 'csvBadRows' not in [kind for kind, _ in seen]
    assert [t.title for t in worker.services.library.load(done['source']).tracks] == ['Track']


@pytest.mark.parametrize('answer', ['update', 'cancel', 'changed'])
def test_an_update_asks_before_bad_rows_remove_tracks(backend, tmp_path, answer):
    worker, events = backend
    path = tmp_path / 'set.csv'
    path.write_text(f'ID,Title\n{SPOTIFY},Track\n{OTHER},Second\n')
    run(worker, 'import_csv', provider='spotify', path=str(path))
    source = until(events, 'providerImport')[1]['source']
    before = worker.services.state.db.load_crate(source)
    path.write_text(f'ID,Title\n{SPOTIFY},Revised\nbroken,Second\n')
    run(worker, 'import_csv', provider='spotify', path=str(path), target=source)
    _, asked, _ = until(events, 'csvBadRows')
    assert asked['rows'] == [(3, 'identity')] and worker.services.state.db.load_crate(source) == before
    if answer == 'changed':
        path.write_text(f'ID,Title\n{SPOTIFY},Other\nbroken,Second\n')
    worker.answer(asked['id'], None if answer == 'cancel' else {})
    if answer == 'cancel':
        until(events, 'dismiss')
        assert qt.wait(lambda: not worker.services.operations.active())
    else:
        _, done, _ = until(events, 'providerImport')
        assert done['code'] == ('ok' if answer == 'update' else 'conflict')
    tracks = worker.services.state.db.load_crate(source)
    if answer == 'update':
        assert [t['title'] for t in tracks['tracks']] == ['Revised']
    else:
        assert tracks == before


@pytest.mark.parametrize('pasted,event', [
    ('youtube.com/playlist?list=PL0123456789', ('expired', URL)),
    (' youtu.be/0123456789A?list=PL0123456789&si=x ', ('expired', URL)),
    ('open.spotify.com/playlist/abc?si=x', ('csv', '')),
    ('spotify:playlist:abc', ('csv', '')),
    ('https://spotify.link/abc', ('csv', '')),
    ('tidal.com/playlist/0a-1b', ('csv', '')),
])
def test_links_pasted_without_a_scheme_are_routed_like_whole_ones(backend, monkeypatch, pasted, event):
    worker, events = backend
    run(worker, 'dig')
    _, form, _ = until(events, 'question')
    worker.answer(form['id'], {'target': pasted})
    _, value, _ = until(events, 'providerImport')
    assert (value['code'], value['source']) == event


@pytest.mark.parametrize('pasted', ['youtube.com:443/playlist?list=PL0123456789', 'evil.example/youtube.com', '//youtube.com/x',
                                    'youtube.com.evil.example/playlist?list=PL0123456789', 'javascript:alert(1)', 'mix'])
def test_a_link_without_a_scheme_gets_no_looser_check(pasted):
    from dj_digger.gui.backend import playlist_link
    with pytest.raises(ValueError):
        playlist_link({'target': pasted})


# --- A new CSV import may go into a saved CSV playlist of the same service instead ---

CSV_FILES = {'spotify': f'ID,Title\n{SPOTIFY},Track\n', 'tidal': 'Title;ID\na;1\n',
             'youtube': 'Title,Video ID\nx,0123456789A\n', 'youtube_music': 'Title,Video ID\nx,0123456789A\n'}


def saved_csv(worker, tmp_path, provider, title='Same'):
    """A saved CSV playlist written straight to the library, named ``title``."""
    from dj_digger.services.playlist_csv import import_playlist_csv
    path = tmp_path / f'{provider}.csv'
    path.write_text(CSV_FILES[provider], encoding='utf-8')
    db = worker.services.state.db
    source = import_playlist_csv(db, path, provider).source
    assert db.rename_crate(source, title)
    return source


def listed(worker, provider):
    """This service's saved CSV playlists, in sidebar order."""
    return [h.source for h in worker.services.library.headers() if h.source.startswith(f'csv:{provider}:')]


def target_field(question, provider):
    return next((f for f in question['fields'] if f['name'] == 'target_' + provider), None)


def everything(worker):
    return sorted(h.source for h in worker.services.library.headers())


@pytest.fixture
def libraries(backend, tmp_path):
    """Two same-named Spotify lists, one list of each other service and a local playlist of that name too."""
    worker, events = backend
    for provider in ('spotify', 'spotify', 'tidal', 'youtube', 'youtube_music'):
        saved_csv(worker, tmp_path, provider)
    worker.services.state.db.save_local_playlist('local-playlist:same', 'Same', [])
    return worker, events


@pytest.mark.parametrize('flow', ['menu', 'drop', 'link'])
def test_every_file_import_offers_the_services_own_saved_lists(libraries, tmp_path, flow):
    worker, events = libraries
    before = everything(worker)
    path = tmp_path / 'next.csv'
    for provider, content in CSV_FILES.items():
        path.write_text(content, encoding='utf-8')
        run(worker, 'import_csv', **{'menu': {}, 'drop': dict(path=str(path)), 'link': dict(provider=provider)}[flow])
        _, form, _ = until(events, 'question')
        field = target_field(form, provider)
        assert [option[0] for option in field['options']] == ['new', *listed(worker, provider)] and field['value'] == 'new'
        if flow != 'link':  # one choice per service, shown with its own segment
            assert (field['requires'], field['requiresValue']) == ('provider', provider)
            assert {f['name'] for f in form['fields'] if f['name'].startswith('target_')} == {
                'target_spotify', 'target_tidal', 'target_youtube', 'target_youtube_music'}
        else:
            assert [f['name'] for f in form['fields'] if f['name'].startswith('target_')] == ['target_' + provider]
        assert 'local-playlist:same' not in json.dumps(form)
        # Two lists of one name never read the same.
        if provider == 'spotify':
            first, second = (option[2:] for option in field['options'][1:])
            assert first != second and first[1] == second[1] == 'Same'
        worker.answer(form['id'], None)
        _, dismissed, _ = until(events, 'dismiss')
        assert dismissed == {'id': form['id']} and everything(worker) == before


def test_an_update_goes_into_the_chosen_one_of_two_same_named_lists(backend, tmp_path, monkeypatch):
    from datetime import UTC, datetime
    from unittest.mock import Mock

    worker, events = backend
    db = worker.services.state.db
    # Same-title ties follow descending update time. Give each write its own second.
    clock = Mock()
    clock.now.side_effect = (datetime(2026, 1, 1, 0, 0, i, tzinfo=UTC) for i in range(60))
    monkeypatch.setattr('dj_digger.crate_models.datetime', clock)
    monkeypatch.setattr('dj_digger.db.datetime', clock)
    chosen = saved_csv(worker, tmp_path, 'spotify')
    other = saved_csv(worker, tmp_path, 'spotify')
    tidal = saved_csv(worker, tmp_path, 'tidal')
    assert listed(worker, 'spotify') == [other, chosen]
    before = {source: db.load_crate(source) for source in (other, tidal)}
    original = db.load_crate(chosen)
    assert original['title'] == before[other]['title'] == 'Same'
    assert original['imported_at'] < before[other]['imported_at']
    assert original['tracks'][0]['title'] == 'Track'
    run(worker, 'import_csv')
    _, form, _ = until(events, 'question')
    # Another service's hidden choice is ignored; only the chosen service's own one counts.
    worker.answer(form['id'], {'provider': 'spotify', 'path': str(spotify_csv(tmp_path / 'set.csv', 'Revised')),
                               'target_spotify': chosen, 'target_tidal': tidal})
    _, view, _ = until(events, 'view')
    assert view['source'] == chosen and view['rows'][0]['title'] == 'Revised'
    assert until(events, 'providerImport')[1]['code'] == 'ok'
    assert listed(worker, 'spotify') == [chosen, other]
    revised = db.load_crate(chosen)
    assert revised['title'] == 'Same' and revised['source'] == chosen
    assert [track['title'] for track in revised['tracks']] == ['Revised']
    assert revised['imported_at'] == original['imported_at']
    assert revised['refreshed_at'] > before[other]['imported_at']
    assert {source: db.load_crate(source) for source in (other, tidal)} == before
    # New is a separate list; nothing else is touched.
    run(worker, 'import_csv', provider='spotify')
    _, form, _ = until(events, 'question')
    worker.answer(form['id'], {'path': str(tmp_path / 'set.csv'), 'target_spotify': 'new'})
    _, view, _ = until(events, 'view')
    new = view['source']
    assert new not in (other, chosen)
    assert listed(worker, 'spotify') == [chosen, other, new]
    assert db.load_crate(new)['title'] == 'set'
    assert db.load_crate(chosen) == revised
    assert {source: db.load_crate(source) for source in (other, tidal)} == before


def test_a_target_not_offered_for_this_service_writes_nothing(libraries, tmp_path):
    worker, events = libraries
    before = everything(worker)
    path = str(spotify_csv(tmp_path / 'set.csv'))
    for forged in ('local-playlist:same', 'https://soundcloud.com/a/sets/b', URL, listed(worker, 'tidal')[0], 'csv:spotify:x', 7):
        run(worker, 'import_csv', provider='spotify')
        _, form, _ = until(events, 'question')
        worker.answer(form['id'], {'path': path, 'target_spotify': forged})
        _, again, seen = until(events, 'question')
        assert again['error'] and again['focus'] == 'target_spotify', forged
        assert not [kind for kind, _ in seen if kind in ('view', 'providerImport', 'csvRecovery')]
        worker.answer(again['id'], None)
        until(events, 'dismiss')
        assert everything(worker) == before


@pytest.mark.parametrize('stale', ['deleted', 'view', 'cancelled'])
def test_a_stale_or_cancelled_choice_writes_nothing_and_keeps_the_view(libraries, tmp_path, stale):
    worker, events = libraries
    first, second = listed(worker, 'spotify')
    run(worker, 'load', source=first)
    _, shown, _ = until(events, 'view')
    run(worker, 'import_csv', provider='spotify')
    _, form, _ = until(events, 'question')
    if stale == 'deleted':
        worker.services.library.delete(second)
    elif stale == 'view':
        worker.loop.call_soon_threadsafe(worker.new_view)
    before = everything(worker)
    answer = None if stale == 'cancelled' else {'path': str(spotify_csv(tmp_path / 'set.csv', 'Revised')),
                                                'target_spotify': second}
    worker.answer(form['id'], answer)
    if stale == 'deleted':
        _, event, seen = until(events, 'providerImport')
        assert event['code'] == 'conflict'
    else:
        _, _, seen = until(events, 'dismiss')
        run(worker, 'account')  # a later command runs, so the answer has been handled
        _, _, later = until(events, 'account')
        seen += later
    assert not [kind for kind, _ in seen if kind in ('view', 'playlistImported', 'csvRecovery')]
    assert everything(worker) == before and worker.record.source == shown['source']


@pytest.mark.parametrize('choice', ['new', 'update'])
def test_recovery_follows_a_new_import_and_never_an_update(libraries, tmp_path, choice):
    from dj_digger.services.playlist_csv import import_playlist_csv
    worker, events = libraries
    state, db = worker.services.state, worker.services.state.db
    path = tmp_path / 'skipped.csv'
    path.write_text(f'ID,Title\n{SPOTIFY},Track\n')
    deleted = import_playlist_csv(db, path, 'spotify')
    state.set(deleted.tracks[0].key, 'skip', deleted.scope)
    db.delete_crate(deleted.source)
    first = listed(worker, 'spotify')[0]
    run(worker, 'import_csv', path=str(path))
    _, form, _ = until(events, 'question')
    worker.answer(form['id'], {'provider': 'spotify', 'path': str(path), 'target_spotify': first if choice == 'update' else 'new'})
    kind, value, _ = until(events, 'csvRecovery', 'providerImport')
    assert kind == ('csvRecovery' if choice == 'new' else 'providerImport')
    if kind == 'csvRecovery':
        assert [option['source'] for option in value['options']] == [deleted.source]
        worker.answer(value['id'], None)


def test_refresh_and_explicit_imports_ask_nothing_new(libraries, tmp_path):
    worker, events = libraries
    first, second = listed(worker, 'spotify')
    run(worker, 'import_csv', provider='spotify', target=first)
    _, form, _ = until(events, 'question')
    assert not [f for f in form['fields'] if f['name'].startswith('target_')] and form['ok'] == 'Update'
    worker.answer(form['id'], None)
    run(worker, 'import_csv', provider='spotify', path=str(spotify_csv(tmp_path / 'set.csv')))
    _, done, seen = until(events, 'providerImport')
    assert done['code'] == 'ok' and not [kind for kind, _ in seen if kind == 'question']
    assert len(listed(worker, 'spotify')) == 3


def test_summary_errors_never_carry_the_path_or_parser_words():
    from dj_digger.gui.backend import summary_error
    from dj_digger.services.playlist_csv import PlaylistCsvError
    assert summary_error(PlaylistCsvError('size')) == dict(text='The summary file is larger than 8 MiB.')
    assert summary_error(PlaylistCsvError('encoding', 4)) == dict(text='Line {0}: {1}', args=[4, ['The summary file is not UTF-8 text.']])
    assert summary_error(PermissionError('/home/x/secret.json')) == dict(text='The summary file could not be read.')
    assert summary_error(ValueError("Invalid 'track_url'")) == dict(
        text='This file is not a DJ Digger link summary, or one of its links is not allowed.')


# --- The bridge, alone or under the real window, with a recording backend ---

class Desk:
    """What the bridge asks, says and sends."""

    def __init__(self, bridge):
        self.bridge, self.questions, self.notices = bridge, [], []
        bridge.question.connect(self.questions.append)
        bridge.notice.connect(lambda text, level: self.notices.append((text, level)))

    def calls(self, name):
        return [values for action, *rest in self.bridge.backend.calls if action == name for values in rest or [{}]]

    def answer(self, accepted=True, **values):
        self.bridge.answer(self.questions[-1]['id'], values, accepted)


class Window(Desk, qt.Window):
    def __init__(self, window, bridge):
        super().__init__(bridge)
        self.window = window

    def fits(self):
        return self.qml('dialog.x >= 0 && dialog.y >= 0 && dialog.x + dialog.width <= root.width '
                        '&& dialog.y + dialog.height <= root.height && dialog.footer.x + dialog.footer.implicitWidth <= dialog.width')


@pytest.fixture
def desk(app, tmp_path):
    from dj_digger.gui.bridge import Bridge
    qt.untranslated(app)
    bridge = Bridge(None, backend_factory=qt.PassiveBackend, home_path=tmp_path)
    yield Desk(bridge)
    bridge.deleteLater()


@pytest.fixture
def ui(app, tmp_path):
    qt.untranslated(app)
    with qt.main_window(tmp_path) as (window, bridge, warnings):
        bridge.receive('ready', {})
        ui = Window(window, bridge)
        ui.settle()
        yield ui
        assert not [w for w in warnings if any(e in w for e in ('TypeError', 'ReferenceError', 'Binding loop'))], warnings


def playlists():
    return [dict(title='Exportify set', source='csv:spotify:' + '1' * 32, count=3, provider='spotify', csv=True, youtubeApi=False),
            dict(title='Diamond set', source='csv:tidal:' + '2' * 32, count=1, provider='tidal', csv=True, youtubeApi=False),
            dict(title=URL, source=URL, count=0, provider='youtube', csv=False, youtubeApi=True),
            dict(title='Mine', source='local-playlist:a', count=2, provider='local', csv=False, youtubeApi=False),
            dict(title='Cloud', source='https://soundcloud.com/a/sets/b', count=2, provider='soundcloud', csv=False, youtubeApi=False)]


def test_every_playlist_names_its_source_with_a_permitted_mark(ui):
    ui.bridge.receive('sidebar', dict(items=playlists(), pinned=[], hidden=[]))
    ui.settle()
    found = {}
    for index, item in enumerate(playlists()):
        delegate = f'playlistList.itemAtIndex({index})'
        found[item['source']] = (ui.qml(delegate + '.kindName'), ui.qml(delegate + '.provider'))
        mark = ui.item('playlist-' + item['source'])
        image = ui.item('playlistMark', mark).childItems()[0]
        assert image.property('implicitWidth') > 0, 'the mark file is packaged and loads'
        assert image.property('width') == (21 if item['provider'] not in ('local', 'soundcloud') else 14)
        if ui.qml(delegate + '.provider'):
            assert str(image.property('source').toString()).endswith(f"provider-{item['provider']}.svg")
            # Single-colour marks only: near-black on the light theme, never the accent.
            assert image.property('color').name() in ('#000000', '#212121', '#ffffff')
    assert found == {
        'csv:spotify:' + '1' * 32: ('Spotify playlist from a CSV file', 'spotify'),
        'csv:tidal:' + '2' * 32: ('TIDAL playlist from a CSV file', 'tidal'),
        URL: ('YouTube playlist, titles from YouTube while connected', 'youtube'),
        'local-playlist:a': ('Local playlist', ''),
        'https://soundcloud.com/a/sets/b': ('SoundCloud playlist', '')}
    # TIDAL's diamond comes with its name; screen readers hear the title and the kind.
    tidal = ui.item('playlist-csv:tidal:' + '2' * 32)
    row = ui.item('playlistMark', tidal).parentItem()
    assert any(child.property('text') == 'TIDAL' and child.isVisible() for child in row.childItems())
    assert ui.qml('playlistList.itemAtIndex(0).Accessible.name') == 'Exportify set, Spotify playlist from a CSV file'


def youtube_view(ui, connected=True):
    ui.bridge.receive('youtubeState', {'connected': connected})
    rows = [dict(qt.row('youtube:api:' + 'a' * 64, MARKER), provider='youtube', youtubeApi=True, openable=True,
                 playable=False, url='https://www.youtube.com/watch?v=0123456789A', artist='Channel One'),
            dict(qt.row('spotify:' + SPOTIFY, 'User track'), provider='spotify', youtubeApi=False, openable=True,
                 url='https://open.spotify.com/track/' + SPOTIFY)]
    ui.bridge.receive('view', dict(generation=3, title='Playlist', source=URL, provider='youtube', youtubeApi=True,
                                   csv=False, refreshable=True, local=False, rows=rows))
    ui.settle()


def test_youtube_rows_carry_their_mark_and_open_only_at_youtube(ui):
    youtube_view(ui)
    assert ui.item('youtubeBanner').isVisible()
    assert ui.item('youtubeAttribution').property('text').startswith('Video titles, channels and links come from YouTube')
    titles = []
    def texts(item):
        titles.extend([item.property('text')] if item.property('text') is not None else [])
        for child in item.childItems():
            texts(child)
    texts(ui.qml('header'))
    assert 'Channel' in titles and 'Artist' not in titles, 'the second column names the channel, not an artist'
    marks = []
    def collect(item):
        for child in item.childItems():
            if child.objectName() == 'youtubeMark' and child.isVisible():
                marks.append(child)
            collect(child)
    collect(ui.item('trackTable'))
    assert len(marks) == 1, 'one YouTube video in view, one mark'
    assert marks[0].property('implicitWidth') > 0 and ui.item('youtubeBannerMark').property('implicitWidth') > 0
    ui.bridge.model.select(0)
    ui.settle()
    kinds = ui.qml('desktop.model.selectionKinds')
    assert kinds['api'] == 1 and kinds['provider'] == 'youtube'
    assert ui.qml('root.selectionApi') and not ui.qml('root.selectionShareable')
    assert not ui.qml('openAction.enabled || downloadAction.enabled || cartAction.enabled || acquireAction.enabled')
    assert not ui.qml('exportLinksAction.enabled')
    ui.qml('contextMenu.popup()')
    ui.settle()
    texts = {ui.qml(f'contextMenu.itemAt({i}).objectName'): ui.qml(f'contextMenu.itemAt({i}).visible')
             for i in range(ui.qml('contextMenu.count'))}
    assert texts['openProvider'] and not texts['open'] and not texts['cart'] and not texts['copyLink']
    names = [ui.qml(f'contextMenu.itemAt({i}).objectName') for i in range(ui.qml('contextMenu.count'))]
    assert ui.qml(f'contextMenu.itemAt({names.index("openProvider")}).text') == 'Open in YouTube'
    ui.qml('contextMenu.close()')
    assert ui.bridge.copy() == 0, 'API titles and channels never reach the clipboard'
    ui.bridge.openInProvider()
    assert ui.calls('open_provider') == [dict(keys=['youtube:api:' + 'a' * 64], generation=3)]
    # A Spotify row of the same view keeps the store actions and opens at Spotify.
    ui.bridge.model.select(1)
    ui.settle()
    assert ui.qml('desktop.model.selectionKinds.provider') == 'spotify' and ui.qml('root.selectionShareable')
    # Disconnection: the banner says what is missing and nothing the bridge keeps names a video.
    ui.bridge.receive('youtubeState', {'connected': False})
    ui.settle()
    assert ui.notices[-1] == ('Disconnected from YouTube. Video titles and channels were cleared from DJ Digger.', 'info')
    assert ui.item('youtubeAttribution').property('text').startswith('Not connected to YouTube')
    assert ui.item('youtubeBannerAction').property('text') == 'Connect YouTube…'
    kept = json.dumps([ui.qml('JSON.stringify(root.messages)'), ui.qml('root.errorMessage'), ui.bridge.message,
                       [q for q in ui.questions], list(ui.bridge._prompts), ui.bridge._after_connect])
    assert MARKER not in kept and 'Channel One' not in kept
    reloaded = [dict(qt.row('youtube:api:' + 'a' * 64, ''), provider='youtube', youtubeApi=True, openable=True,
                     playable=False, url='https://www.youtube.com/watch?v=0123456789A', search='')]
    ui.bridge.receive('view', dict(generation=4, title='Playlist', source=URL, provider='youtube', youtubeApi=True,
                                   csv=False, refreshable=True, local=False, rows=reloaded))
    ui.bridge.model.filter(MARKER, {})
    assert ui.bridge.model.rowCount() == 0, 'search finds nothing of a cleared title'


def test_a_track_without_audio_offers_its_service_page_only_on_request(ui):
    youtube_view(ui)
    ui.bridge.model.select(0)
    ui.settle()
    ui.qml('table.forceActiveFocus()')
    ui.key(Qt.Key_Return)  # Enter, a double click and Space all ask to play
    assert ui.wait(lambda: ui.qml('dialog.visible'))
    question = ui.questions[-1]
    assert question['title'] == 'Not playable in DJ Digger' and question['ok'] == 'Open in YouTube'
    assert 'YouTube' in question['body'] and 'browser' in question['body']
    assert MARKER not in json.dumps(question) and 'Channel One' not in json.dumps(question)
    assert not ui.calls('play') and not ui.calls('open_provider')
    ui.key(Qt.Key_Escape)
    assert ui.wait(lambda: not ui.qml('dialog.visible'))
    assert not ui.calls('open_provider') and not ui.calls('play')
    # The play gesture never answers it: a second play adds no question, and Return or OK at once (a held key,
    # or a repeat some systems report as a new press) only asks again.
    from dj_digger.gui.bridge import UNSHARE_SETTLE_SECONDS
    asked = len(ui.questions)
    ui.bridge.action('play')
    ui.bridge.action('play')
    assert ui.wait(lambda: ui.qml('dialog.opened')) and len(ui.questions) == asked + 1
    ui.settle()
    ui.key(Qt.Key_Return)  # wherever the window sends it, the open offer neither stacks nor opens
    assert len(ui.questions) == asked + 1 and not ui.calls('open_provider')
    ui.qml('dialog.submitKey({isAutoRepeat: false, accepted: true})')  # the dialog's own Return, as a new press
    assert ui.wait(lambda: ui.qml('dialog.visible')) and len(ui.questions) == asked + 2
    ui.qml('dialog.accept()')
    assert ui.wait(lambda: ui.qml('dialog.visible')) and len(ui.questions) == asked + 3
    assert not ui.calls('open_provider') and not ui.calls('play')
    # Only a later, deliberate OK opens the page, the one current track's, through open_provider.
    time.sleep(UNSHARE_SETTLE_SECONDS)
    ui.qml('dialog.accept()')
    opened = [dict(keys=['youtube:api:' + 'a' * 64], generation=3)]
    assert ui.calls('open_provider') == opened and not ui.calls('play')
    # Queue steps never ask or open anything.
    ui.bridge.step(1)
    ui.bridge.step(-1)
    assert len(ui.calls('step')) == 2 and ui.calls('open_provider') == opened
    # A track with audio plays as before: the Spotify row, then a video with its own file.
    ui.bridge.model.select(1)
    ui.bridge.action('play')
    assert len(ui.calls('play')) == 1
    ui.bridge.receive('view', dict(generation=4, title='Playlist', source=URL, provider='youtube', youtubeApi=True,
                                   csv=False, refreshable=True, local=False, rows=[dict(
                                       qt.row('youtube:api:' + 'b' * 64, MARKER), provider='youtube', youtubeApi=True,
                                       openable=True, playable=True, url='https://www.youtube.com/watch?v=0123456789B')]))
    ui.bridge.model.select(0)
    ui.bridge.action('play')
    assert len(ui.calls('play')) == 2 and ui.calls('open_provider') == opened


def test_a_video_without_a_file_opens_its_official_page_only_on_request(backend, ui, monkeypatch):
    """The real worker turns the offer's answer into the video's own canonical page, and nothing before it."""
    from dj_digger.gui.bridge import UNSHARE_SETTLE_SECONDS
    worker, events = backend
    monkeypatch.setattr(youtube_auth, 'request', API())
    monkeypatch.setattr(youtube_auth, 'authorize', lambda *a, **kw: ('fake', 3600))
    monkeypatch.setattr(worker.services.collection, 'collect', lambda *a: pytest.fail('SoundCloud read'))
    opened = []
    monkeypatch.setattr(worker.services.opening, 'open_one', lambda url, *_: opened.append(url) or True)
    monkeypatch.setattr(browser_module(), 'open_url', lambda url, *_: pytest.fail('a browser outside open_provider'))
    dispatch(worker, 'youtube_login')
    dispatch(worker, 'import_youtube', url=API_MUSIC)
    sent = ui.bridge.backend.calls

    imported = False
    while not imported or not events.empty():
        kind, value = events.get(timeout=10)
        assert kind != 'error', value
        ui.bridge.receive(kind, value)
        imported = imported or kind == 'providerImport' and value['code'] == 'ok'
    video = next(i for i, r in enumerate(ui.bridge.table.visible) if API_VIDEO in r.get('url', ''))
    assert ui.bridge.table.visible[video]['playable'] is False
    ui.bridge.model.select(video)
    ui.bridge.action('play')
    assert ui.wait(lambda: ui.qml('dialog.visible') and ui.qml('dialog.title') == 'Not playable in DJ Digger')
    assert ui.qml('dialog.okText') == 'Open in YouTube Music'
    assert not opened and not [c for c in sent if c[0] in ('play', 'open_provider')]
    time.sleep(UNSHARE_SETTLE_SECONDS)
    ui.qml('dialog.accept()')
    (action, values), = [c for c in sent if c[0] == 'open_provider']
    dispatch(worker, action, **values)
    assert opened == ['https://music.youtube.com/watch?v=' + API_VIDEO]


def browser_module():
    from dj_digger import browser
    return browser


def test_import_errors_read_as_sentences(desk):
    for code, line, text in (
            ('identity', 7, 'Line 7: This row has no valid track ID or link of this service.'),
            ('quota', 0, 'YouTube has no more requests for DJ Digger today. Try again later, or import a CSV file.'),
            ('conflict', 0, 'The file or the playlist changed in the meantime. Nothing was imported; import it again.'),
            ('unknown-code', 0, 'The import did not finish.')):
        desk.bridge.receive('providerImport', dict(provider='spotify', source='', code=code, line=line, omitted=0))
        assert desk.notices[-1] == (text, 'error')


def test_results_links_and_refresh_answer_with_the_right_command(desk):
    bridge = desk.bridge
    bridge.receive('providerImport', dict(provider='youtube', source=URL, code='ok', line=0, omitted=2))
    assert desk.notices[-1] == ('Playlist imported. Left out unavailable, private or deleted videos: 2', 'info')
    bridge.receive('providerImport', dict(provider='spotify', source='', code='csv', line=0, omitted=0))
    bridge.receive('providerImport', dict(provider='tidal', source='csv:tidal:' + '2' * 32, code='csv', line=0, omitted=0))
    assert desk.calls('import_csv') == [dict(provider='spotify', target=''), dict(provider='tidal', target='csv:tidal:' + '2' * 32)]
    bridge.receive('providerImport', dict(provider='youtube', source='', code='blocked', line=0, omitted=0))
    assert desk.notices[-1][1] == 'info' and 'Open in YouTube' in desk.notices[-1][0]
    # The same list pasted from the Music host: an explicit update under its canonical source.
    bridge.receive('providerImport', dict(provider='youtube_music', source=URL, code='exists', line=0, omitted=0))
    question = desk.questions[-1]
    assert question['title'] == 'Playlist already imported' and question['ok'] == 'Update'
    assert not desk.calls('import_youtube')
    desk.answer()
    assert desk.calls('import_youtube') == [dict(url=MUSIC, target=URL)]
    # No connection set up in this copy: CSV instead, never a request for credentials.
    bridge.receive('providerImport', dict(provider='youtube', source='', code='client', line=0, omitted=0))
    question = desk.questions[-1]
    assert question['fields'] == [] and 'secret' not in question['body'].lower() and 'client' not in question['body'].lower()
    desk.answer()
    assert desk.calls('import_csv')[-1] == dict(provider='youtube')


def focus(ui, name):
    """Tab through the dialog until the control named ``name`` has the focus."""
    target = ui.item(name)
    for _ in range(40):
        if ui.window.activeFocusItem() == target:
            return target
        ui.key(Qt.Key_Tab)
    raise AssertionError(name)


def test_youtube_consent_comes_first_and_the_pasted_list_imports_once_connected(ui, monkeypatch):
    from dj_digger import browser
    opened = []
    monkeypatch.setattr(browser, 'open_url', lambda url, *_: opened.append(url) or True)
    bridge = ui.bridge
    bridge.receive('youtubeState', {'connected': False})
    bridge.receive('providerImport', dict(provider='youtube_music', source=URL, code='expired', line=0, omitted=0))
    assert ui.wait(lambda: ui.qml('dialog.visible'))
    consent = ui.questions[-1]
    assert consent['title'] == 'Connect YouTube' and consent['ok'] == 'Continue in browser'
    assert [(f['name'], f['kind']) for f in consent['fields'][-5:]] == [
        ('contact', 'copy'), ('terms', 'link'), ('privacy', 'link'), ('security', 'link'), ('agree', 'bool')]
    notice = ' '.join(f['value'] for f in consent['fields'] if f['kind'] == 'note')
    for said in ('YouTube API Services', 'read-only', 'one hour', 'SHA-256', 'no ads', 'sets no cookies', 'clipboard',
                 'asks Google once to revoke', 'no server', 'not saved; you are asked each time'):
        assert said in notice, said
    assert consent['fields'][-1]['value'] is False and not ui.qml('dialog.values.agree')
    assert ui.wait(lambda: ui.qml('dialog.opened'))
    ui.settle()
    assert ui.qml('dialog.standardButton(Dialog.Ok).text') == 'Continue in browser'
    assert not ui.calls('youtube_login')
    # Keyboard: a policy link opens its fixed page and connects nothing.
    ui.settle()
    focus(ui, 'open-security')
    ui.key(Qt.Key_Space)
    ui.bridge.openPolicy('https://evil.example/')
    assert ui.wait(lambda: opened == ['https://security.google.com/settings/security/permissions'])
    # Continuing without the tick, or with a forged answer, asks again with the box unticked and focused.
    ui.qml('dialog.accept()')
    assert ui.wait(lambda: ui.qml('dialog.visible') and ui.qml('dialog.error') == 'Tick the agreement to continue, or cancel.')
    assert ui.questions[-1]['focus'] == 'agree' and ui.questions[-1]['fields'][-1]['value'] is False
    assert ui.questions[-1]['fields'][-1]['hint'] == 'Tick the agreement to continue, or cancel.', 'said beside the box too'
    ident = ui.qml('dialog.ident')
    ui.qml('dialog.setValue("agree", "yes")')
    ui.qml('dialog.accept()')
    assert not ui.calls('youtube_login')
    assert ui.wait(lambda: ui.qml('dialog.ident') != ident and ui.qml('dialog.visible'))
    ui.settle()
    box = ui.item('bool-agree')
    assert ui.window.activeFocusItem() == box, 'the agreement is focused and scrolled into view'
    ui.key(Qt.Key_Space)
    assert ui.qml('dialog.values.agree') is True and ui.qml('dialogScroll.contentItem.contentY') > 0
    ui.qml('dialog.accept()')
    login, = ui.calls('youtube_login')
    assert login['callbackText'] == 'DJ Digger is connected to YouTube. You can close this tab.'
    assert login['errorText'].startswith('DJ Digger was not connected')
    # Connected: the new list pasted before the consent is imported at once, from its own host, without asking again.
    asked = len(ui.questions)
    bridge.receive('youtubeState', {'connected': True})
    assert ui.calls('import_youtube') == [{'url': MUSIC}]
    ui.settle()
    assert len(ui.questions) == asked and not ui.qml('dialog.visible')
    # Only once: the same state again, or a later reconnection, imports nothing more.
    bridge.receive('youtubeState', {'connected': True})
    bridge.receive('youtubeState', {'connected': False})
    bridge.receive('youtubeState', {'connected': True})
    assert ui.calls('import_youtube') == [{'url': MUSIC}]
    # A refresh that needed the connection asks again, with the agreement unticked; Cancel connects nothing.
    bridge.receive('youtubeState', {'connected': False})
    bridge.receive('sidebar', dict(items=playlists(), pinned=[], hidden=[]))
    bridge.receive('providerImport', dict(provider='youtube', source=URL, code='expired', line=0, omitted=0))
    assert ui.wait(lambda: ui.qml('dialog.visible') and ui.questions[-1]['title'] == 'Connect YouTube')
    assert ui.qml('dialog.values.agree') is False and ui.qml('dialogScroll.contentItem.contentY') == 0, 'read from the top'
    ui.key(Qt.Key_Escape)
    assert ui.wait(lambda: not ui.qml('dialog.visible')) and len(ui.calls('youtube_login')) == 1
    bridge.connectYouTube()
    assert ui.wait(lambda: ui.qml('dialog.visible'))
    ui.qml('dialog.setValue("agree", true)')
    ui.qml('dialog.accept()')
    bridge.receive('providerImport', dict(provider='youtube', source='', code='denied', line=0, omitted=0))
    bridge.receive('youtubeState', {'connected': True})
    ui.settle()
    assert ui.questions[-1]['title'] == 'Connect YouTube', 'a refused sign-in drops the waiting list'
    assert ui.notices[-1] == ('YouTube access was not granted.', 'error') and ui.qml('root.errorMessage') == ui.notices[-1][0]


def other_view(bridge, source='local-playlist:a'):
    bridge.receive('view', dict(generation=bridge.view['generation'] + 5, title='Other', source=source, provider='local',
                                youtubeApi=False, csv=False, refreshable=False, local=False, rows=[]))


def expired(bridge, source=URL):
    """A link or refresh found no session; the bridge asks to connect for it."""
    bridge.receive('youtubeState', {'connected': False})
    bridge.receive('providerImport', dict(provider='youtube', source=source, code='expired', line=0, omitted=0))


def menu_consent(desk):
    desk.bridge.connectYouTube()
    desk.answer(agree=True)


INTERRUPTIONS = {
    'sign-in cancelled': lambda desk: desk.bridge.cancelOperation('a' * 32),
    'sign-in refused': lambda desk: desk.bridge.receive('providerImport', dict(
        provider='youtube', source='', code='denied', line=0, omitted=0)),
    'another view': lambda desk: other_view(desk.bridge),
    'another playlist opened': lambda desk: desk.bridge.load('local-playlist:a'),
    'another action': lambda desk: desk.bridge.action('dig'),
    'CSV import': lambda desk: desk.bridge.importCsv(),
    'dropped file': lambda desk: desk.bridge.dropFiles([(Path.home() / 'set.csv').as_uri()]),
    'playlist action': lambda desk: desk.bridge.playlistAction('duplicate_playlist', 'https://soundcloud.com/a/sets/b'),
    'playlist deleted': lambda desk: desk.bridge.deletePlaylists([URL]),
    'folder opened': lambda desk: desk.bridge.openFolder(str(Path.home())),
    'disconnect': lambda desk: desk.bridge.disconnectYouTube(),
    'connect from the menu': menu_consent,
}


@pytest.mark.parametrize('saved', [False, True], ids=['new link', 'saved list'])
@pytest.mark.parametrize('agreed', [False, True], ids=['asked', 'agreed'])
def test_a_waiting_import_never_resumes_after_an_interruption(desk, agreed, saved):
    """An interruption ends the link of a consent still open and of one already given: however the connection comes
    about afterwards, nothing is imported or offered."""
    bridge = desk.bridge
    bridge.receive('sidebar', dict(items=playlists() if saved else [], pinned=[], hidden=[]))
    for name, interrupt in INTERRUPTIONS.items():
        other_view(bridge, '')
        expired(bridge)
        consent = desk.questions[-1]['id']
        if agreed:
            bridge.answer(consent, {'agree': True}, True)
        interrupt(desk)
        if not agreed:
            bridge.answer(consent, {'agree': True}, True)
        asked = len(desk.questions)
        bridge.receive('youtubeState', {'connected': True})
        assert not desk.calls('import_youtube') and not desk.calls('refresh') and len(desk.questions) == asked, name
        assert bridge._after_connect is None, name


@pytest.mark.parametrize('steps, imported', [
    (['connected'], False),  # asked, never answered
    (['closed', 'connected'], False),
    (['unticked', 'connected'], False),  # asked again, never agreed
    (['unticked', 'ticked', 'connected', 'connected'], True),  # a mistaken first answer, then the agreement; once only
    (['cancel', 'unticked', 'ticked', 'connected'], False),  # the question asked again keeps nothing of an ended link
])
def test_only_a_consent_given_for_the_link_imports_it(desk, steps, imported):
    bridge = desk.bridge
    expired(bridge)
    for step in steps:
        if step in ('ticked', 'unticked', 'closed'):
            desk.answer(step != 'closed', agree=step == 'ticked')
        elif step == 'cancel':
            bridge.cancelOperation('a' * 32)
        else:
            bridge.receive('youtubeState', {'connected': True})
    assert desk.calls('import_youtube') == ([{'url': URL}] if imported else [])
    assert len(desk.calls('youtube_login')) == steps.count('ticked')
    assert bridge._after_connect is None


def test_an_agreement_for_a_link_ends_with_a_failed_sign_in(desk):
    """A sign-in that failed without an import result must not let a later consent without the link import it."""
    bridge = desk.bridge
    bridge.receive('youtubeState', {'connected': False})
    bridge.connectYouTube()
    menu = desk.questions[-1]['id']
    expired(bridge)
    desk.answer(agree=True)
    bridge.receive('error', {'text': 'Signing in failed'})
    bridge.answer(menu, {'agree': True}, True)
    bridge.receive('youtubeState', {'connected': True})
    assert len(desk.calls('youtube_login')) == 2 and not desk.calls('import_youtube')


def test_a_list_open_when_the_session_ended_counts_only_until_another_view(desk):
    """Signed out with a list open, then a folder: a new link pasted there imports once agreed, in that folder."""
    bridge = desk.bridge
    bridge.receive('youtubeState', {'connected': True})
    other_view(bridge, URL)
    bridge.receive('youtubeState', {'connected': False})
    bridge.receive('view', dict(generation=bridge.view['generation'] + 6, title='Music', local=False, rows=[]))
    other = 'https://www.youtube.com/playlist?list=PLother-02'
    expired(bridge, other)
    desk.answer(agree=True)
    bridge.receive('youtubeState', {'connected': True})
    assert desk.calls('import_youtube') == [{'url': other}]


def test_a_saved_list_still_asks_before_it_is_refreshed(desk):
    bridge = desk.bridge
    bridge.receive('sidebar', dict(items=playlists(), pinned=[], hidden=[]))
    for interrupt in (other_view, lambda bridge: bridge.cancelOperation('a' * 32), None):
        other_view(bridge, '')
        expired(bridge)
        desk.answer(agree=True)
        bridge.receive('youtubeState', {'connected': True})
        assert (desk.questions[-1]['title'], desk.questions[-1]['ok']) == ('YouTube is connected', 'Refresh')
        assert not desk.calls('refresh')
        if interrupt:  # its late answer refreshes nothing
            interrupt(bridge)
        desk.answer()
    assert desk.calls('refresh') == [{'source': URL}] and not desk.calls('import_youtube')


def test_the_worker_opens_only_the_current_video_page(backend, monkeypatch):
    """A stale view, an unknown key or a supplied address opens nothing but the video's own canonical page."""
    worker, events = backend
    monkeypatch.setattr(youtube_auth, 'request', API())
    monkeypatch.setattr(youtube_auth, 'authorize', lambda *a, **kw: ('fake', 3600))
    opened = []
    monkeypatch.setattr(worker.services.opening, 'open_one', lambda url, *_: opened.append(url) or True)
    dispatch(worker, 'youtube_login')
    dispatch(worker, 'import_youtube', url=API_URL)
    key = next(r.track.key for r in worker.rows if API_VIDEO in r.track.permalink_url)
    generation = worker.generation
    dispatch(worker, 'open_provider', keys=[key], generation=generation - 1)
    dispatch(worker, 'open_provider', keys=['absent'], generation=generation)
    assert not opened
    dispatch(worker, 'open_provider', keys=[key], generation=generation, url='https://example.invalid/')
    assert opened == ['https://www.youtube.com/watch?v=' + API_VIDEO]
    for row in worker.rows:
        row.track.permalink_url = 'https://www.youtube.com.evil.example/watch?v=' + API_VIDEO
    dispatch(worker, 'open_provider', keys=[key], generation=generation)
    assert len(opened) == 1


def test_the_pasted_list_imports_through_the_real_worker_right_after_the_sign_in(backend, ui, monkeypatch):
    """The import follows the very event that ends the sign-in job; the worker must have freed its slot by then."""
    worker, events = backend
    api = API()
    monkeypatch.setattr(youtube_auth, 'request', api)
    monkeypatch.setattr(youtube_auth, 'authorize', lambda *a, **kw: ('fake', 3600))
    monkeypatch.setattr(worker.services.collection, 'collect', lambda *a: pytest.fail('SoundCloud read'))
    sent, forwarded = ui.bridge.backend.calls, []

    def relay(stop):
        while True:
            kind, value = events.get(timeout=10)
            assert kind != 'error', value
            ui.bridge.receive(kind, value)
            while sent:  # what the window asks for goes straight to the worker, as soon as it is asked
                action, *rest = sent.pop(0)
                forwarded.append(action)
                worker.submit(action, *rest)
            if stop(kind, value):
                return value

    worker.submit('import_youtube', {'url': API_MUSIC})
    assert relay(lambda kind, value: kind == 'providerImport')['code'] == 'expired'
    assert ui.wait(lambda: ui.qml('dialog.visible') and ui.questions[-1]['title'] == 'Connect YouTube')
    ui.qml('dialog.setValue("agree", true)')
    ui.qml('dialog.accept()')
    asked = len(ui.questions)
    result = relay(lambda kind, value: kind == 'providerImport')
    assert result['code'] == 'ok' and result['source'] == API_URL and result['omitted'] == 2
    # The worker's own first-run welcome may ask; the window asks nothing between the consent and the list.
    assert not [q for q in ui.questions[asked:] if q['id'].startswith('import-')]
    assert forwarded.count('youtube_login') == 1 and forwarded.count('import_youtube') == 1, forwarded
    assert ui.qml('desktop.view.source') == API_URL


def test_the_privacy_notice_can_be_read_at_any_time_and_never_connects(ui, tmp_path, monkeypatch):
    from dj_digger import browser
    from dj_digger.gui.bridge import PRIVACY_CONTACT
    opened = []
    monkeypatch.setattr(browser, 'open_url', lambda url, *_: opened.append(url) or True)
    contact = Path('PRIVACY.md').read_text(encoding='utf-8').split('## Contact', 1)[1]
    assert f'[{PRIVACY_CONTACT}](mailto:{PRIVACY_CONTACT})' in contact, 'the in-app contact is the policy\'s'
    assert ui.qml('menuBar.menuAt(0).itemAt(6).text') == 'YouTube privacy notice…'
    # Busy, connecting or connected: the notice still opens, only to read, close and follow the fixed links.
    for state in ('busy', 'connected', 'signing in'):
        ui.bridge.receive('busy', dict(value=state == 'busy', text=''))
        ui.bridge.receive('youtubeState', {'connected': state == 'connected'})
        ui.settle()
        assert ui.qml('menuBar.menuAt(0).itemAt(6).enabled'), state
        ui.qml('menuBar.menuAt(0).itemAt(6).action.trigger()')
        assert ui.wait(lambda: ui.qml('dialog.visible') and ui.qml('dialog.title') == 'YouTube privacy notice')
        assert ui.qml('dialog.info') and ui.qml('dialog.okText') == 'Close'
        fields = ui.questions[-1]['fields']
        assert 'agree' not in [f['name'] for f in fields] and fields == ui.bridge._youtube_notice()
        assert next(f['value'] for f in fields if f['name'] == 'contact') == PRIVACY_CONTACT
        ui.settle()
        focus(ui, 'open-terms')
        ui.key(Qt.Key_Space)
        ui.key(Qt.Key_Return)
        if ui.qml('dialog.visible'):
            ui.qml('dialog.accept()')
        assert ui.wait(lambda: not ui.qml('dialog.visible'))
        ui.bridge.youtubePrivacy()
        assert ui.wait(lambda: ui.qml('dialog.visible'))
        ui.key(Qt.Key_Escape)
        assert ui.wait(lambda: not ui.qml('dialog.visible'))
    assert ui.wait(lambda: opened == ['https://www.youtube.com/t/terms'] * 3)
    assert not ui.calls('youtube_login') and not ui.calls('import_youtube') and not ui.calls('youtube_logout')
    # The banner of a YouTube view offers it too.
    ui.bridge.receive('busy', dict(value=False, text=''))
    youtube_view(ui)
    from PySide6.QtTest import QTest
    button = ui.item('youtubeBannerPrivacy')
    QTest.mouseClick(ui.window, Qt.LeftButton, Qt.NoModifier,
                     button.mapToScene(QPointF(button.width() / 2, button.height() / 2)).toPoint())
    assert ui.wait(lambda: ui.qml('dialog.visible') and ui.qml('dialog.title') == 'YouTube privacy notice')
    ui.qml('dialog.reject()')
    assert not ui.calls('youtube_login')
    # Nothing about the notice or an agreement is written to the settings.
    config = tmp_path / 'config'
    written = [p.read_text(errors='replace') for p in config.rglob('*') if p.is_file()] if config.exists() else []
    assert not [text for text in written if 'agree' in text or 'privacy' in text.lower()]


def recovery(ui, ident, options):
    ui.bridge.receive('csvRecovery', dict(id=ident, provider='spotify', options=options))
    assert ui.wait(lambda: ui.qml('dialog.visible') and ui.qml('dialog.ident') == ident)
    ui.settle()
    return ui.questions[-1]


def test_csv_recovery_asks_for_one_explicit_choice(ui):
    same = dict(count=1, positions=[1, 3], matches=2)
    options = [dict(same, source='csv:spotify:' + '1' * 32), dict(same, source='csv:spotify:' + '2' * 32),
               dict(source='csv:spotify:' + '3' * 32, count=4, positions=list(range(1, 21)), matches=25)]
    question = recovery(ui, 'r1', options)
    assert question['title'] == 'Bring back earlier Skip marks?' and question['cancel'] == 'Cancel import'
    details, choice = question['fields']
    assert details['value'].splitlines() == [
        'Deleted playlist 1: Skip marks 1; marked rows in this file 2 (1, 3)',
        'Deleted playlist 2: Skip marks 1; marked rows in this file 2 (1, 3)',
        'Deleted playlist 3: Skip marks 4; marked rows in this file 25 (' + ', '.join(map(str, range(1, 21))) + ', …)']
    assert choice['value'] == 'new', 'a new playlist is the default, never a deleted one'
    assert [o[0] for o in choice['options']] == ['new', '0', '1', '2']
    assert 'csv:' not in json.dumps(question), 'sets are named by number, not by their source'
    assert ui.fits()
    # Enter on the dialog takes the default: a new, independent playlist.
    ui.qml('dialog.accept()')
    assert ui.bridge.backend.answers[-1] == ('r1', {'new': True})
    # The keyboard picks the second of two look-alike sets.
    recovery(ui, 'r2', options)
    for _ in range(12):
        if ui.window.activeFocusItem() and ui.window.activeFocusItem().inherits('QQuickComboBox'):
            break
        ui.key(Qt.Key_Tab)
    combo = ui.window.activeFocusItem()
    assert combo.inherits('QQuickComboBox')
    ui.key(Qt.Key_Down)
    ui.key(Qt.Key_Down)
    assert ui.qml('dialog.values.choice') == '1'
    ui.qml('dialog.accept()')
    assert ui.bridge.backend.answers[-1] == ('r2', {'restore': 'csv:spotify:' + '2' * 32})
    # Cancel, a forged index and the backend's dismissal all import nothing.
    recovery(ui, 'r3', options)
    ui.key(Qt.Key_Escape)
    assert ui.bridge.backend.answers[-1] == ('r3', None)
    recovery(ui, 'r4', options)
    ui.qml('dialog.setValue("choice", "7")')
    ui.qml('dialog.accept()')
    assert ui.bridge.backend.answers[-1] == ('r4', None)
    recovery(ui, 'r5', options)
    ui.bridge.receive('dismiss', {'id': 'r5'})
    assert ui.wait(lambda: not ui.qml('dialog.visible'))
    assert 'r5' not in ui.bridge._recovery and ui.bridge.backend.answers[-1][0] == 'r4'


def test_bad_rows_are_named_after_an_import_and_asked_about_before_an_update(ui):
    rows = [[3, 'identity'], [9, 'title']]
    named = 'Line 3: This row has no valid track ID or link of this service.\nLine 9: This row has no track name.'
    ui.bridge.receive('providerImport', dict(provider='spotify', source='csv:spotify:x', code='ok', line=0, omitted=0, rows=rows))
    assert ui.wait(lambda: ui.qml('dialog.visible') and ui.qml('dialog.info'))
    assert ui.questions[-1]['fields'][0]['value'] == named and ui.notices[-1] == ('Playlist imported', 'info')
    ui.qml('dialog.accept()')
    for ident, accept in (('b1', True), ('b2', False)):
        ui.bridge.receive('csvBadRows', dict(id=ident, provider='spotify', rows=rows))
        assert ui.wait(lambda ident=ident: ui.qml('dialog.visible') and ui.qml('dialog.ident') == ident)
        ui.settle()
        assert ui.questions[-1]['fields'][0]['value'] == named and 'removed from this playlist' in ui.questions[-1]['body']
        assert ui.fits()
        ui.qml('dialog.accept()' if accept else 'dialog.reject()')
        answered, values = ui.bridge.backend.answers[-1]
        assert answered == ident and (values is not None) == accept


def test_the_three_steps_open_only_their_own_site(ui, monkeypatch):
    from dj_digger import browser
    from dj_digger.gui.provider_imports import ProviderImports
    opened = []
    monkeypatch.setattr(browser, 'open_url', lambda url, *_: opened.append(url) or True)
    title, body, fields, _ = ProviderImports.csv_form('spotify', '', '')
    ui.bridge.receive('question', dict(id='s1', title=title, body=body, fields=fields, ok='Import', cancel='', error='', focus=''))
    assert ui.wait(lambda: ui.qml('dialog.opened'))
    ui.settle()
    focus(ui, 'open-exportify')
    ui.key(Qt.Key_Space)
    assert ui.wait(lambda: opened == ['https://exportify.app/'])
    assert ui.qml('dialog.visible'), 'the form waits for the file'


def test_dropped_files_choose_their_import(ui, tmp_path):
    from PySide6.QtCore import QMimeData
    from PySide6.QtGui import QGuiApplication
    csv, summary, other = tmp_path / 'set.csv', tmp_path / 'links.JSON', tmp_path / 'Crates'
    for path in (csv, summary, other):
        path.write_text('x')
    assert ui.bridge.dropFiles([QUrl.fromLocalFile(str(summary)).toString()])
    assert ui.calls('import_summary') == [dict(path=str(summary))]
    # Anything else must be a folder; only the worker looks (drop_folder).
    assert ui.bridge.dropFiles([QUrl.fromLocalFile(str(other)).toString()])
    assert ui.calls('drop_folder') == [dict(path=str(other))]
    assert not ui.bridge.dropFiles([QUrl.fromLocalFile(str(csv)).toString(), QUrl.fromLocalFile(str(summary)).toString()])
    assert ui.notices[-1] == ('Drop a playlist link, a folder, or one CSV or JSON file.', 'error')
    # Only one local file URI, checked as dropped: text, web links, hosts, queries and fragments are refused.
    named = tmp_path / 'Set #1 100% ść.csv'
    assert ui.bridge.dropFiles([QUrl.fromLocalFile(str(named))])
    assert ui.calls('import_csv') == [dict(path=str(named))]
    for dropped in ([str(csv)], ['/etc/passwd.json'],
                    [QUrl('file://server/share/list.json')], [QUrl('file:///tmp/a.csv?x=.csv')],
                    [QUrl('file:///tmp/a.csv#.csv')], [QUrl.fromLocalFile(str(csv)).toString() + '%00.csv']):
        assert not ui.bridge.dropFiles(dropped), dropped
        assert ui.notices[-1] == ('Only a file or folder on this computer can be added. Drop it from a local folder.', 'error')
    assert ui.calls('import_csv') == [dict(path=str(named))] and ui.calls('import_summary') == [dict(path=str(summary))]
    ui.bridge.backend.calls.clear()
    # A real drop on the track area reaches the window's drop target.
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(csv))])
    table = ui.item('trackTable')
    point = table.mapToScene(QPointF(table.width() / 2, table.height() / 2)).toPoint()
    for event in qt.file_drop_events(point, mime):
        QGuiApplication.sendEvent(ui.window, event)
    assert ui.calls('import_csv') == [dict(path=str(csv))]


def test_menu_commands_and_preferences_offer_the_way_in_and_out(ui):
    assert ui.qml('menuBar.menuAt(0).itemAt(1).text') == 'Import playlist from CSV file…'
    ui.key(Qt.Key_A, Qt.ShiftModifier)
    assert ui.calls('import_csv') == [{}]
    ui.bridge.receive('youtubeState', {'connected': True})
    ui.settle()
    assert ui.qml('menuBar.menuAt(0).itemAt(5).text') == 'Disconnect YouTube'
    ui.qml('menuBar.menuAt(0).itemAt(5).action.trigger()')
    assert ui.calls('youtube_logout') == [{}]


def test_every_import_sentence_is_translated():
    from PySide6.QtCore import QTranslator

    from dj_digger.gui import backend
    from dj_digger.gui.bridge import LANGUAGES
    from dj_digger.gui.provider_imports import CSV_HINTS, CSV_LINK_TEXT
    sent = [*CSV_HINTS.values(), *CSV_LINK_TEXT.values(), 'Paste a playlist link from SoundCloud, YouTube or YouTube Music',
            'Spotify and TIDAL playlists come in as a CSV file; paste their link to see how.', 'Summary file (JSON or CSV)',
            'Link summaries', 'A CSV summary needs a file name ending in .csv', 'A JSON summary needs a file name ending in .json',
            'Playlist from', 'CSV file', 'Choose where the playlist comes from', 'Update playlist from CSV file',
            'Import Spotify playlist', 'Import TIDAL playlist', 'Import playlist from CSV file',
            'This file is a DJ Digger link summary. Open it with Import saved summary.',
            'Import into', 'A new playlist', '{0}. {1} · tracks: {2} · updated {3}', '{0}. {1} · tracks: {2}',
            'Choose a new playlist or one of the saved playlists listed', next(f['hint'] for f in target_form()['fields'] if f['name'] == 'target_spotify'),
            "The file's tracks replace this playlist's tracks, in the file's order. Your statuses, linked files, removed tracks "
            "and the playlist's name stay."]
    from dj_digger.services.playlist_csv import PlaylistCsvError
    for error in (PlaylistCsvError('size'), PlaylistCsvError('encoding'), PlaylistCsvError('file'), FileNotFoundError(),
                  ValueError('Invalid summary CSV header'), ValueError('Invalid summary CSV record ending on line 3'),
                  ValueError('x is YAML'), ValueError('other')):
        message = backend.summary_error(error)
        sent += [message['text'], *(arg[0] for arg in message.get('args', ()) if isinstance(arg, list))]
    for code in LANGUAGES:
        translator = QTranslator()
        assert translator.load(f'dj_digger/gui/translations/{code}.qm')
        for text in sent:
            assert translator.translate('Bridge', text) not in ('', text), (code, text)


LONG = 'Warehouse set recorded live through the whole long night, part one'


def target_form(provider=''):
    """The CSV form as the backend builds it, with two Spotify lists of one long name and one TIDAL list."""
    from dj_digger.gui.provider_imports import ProviderImports
    lists = {'spotify': [['csv:spotify:' + '1' * 32, '{0}. {1} · tracks: {2} · updated {3}', 1, LONG, 42, '2026-12-18 14:05'],
                         ['csv:spotify:' + '2' * 32, '{0}. {1} · tracks: {2} · updated {3}', 2, LONG, 42, '2026-12-18 14:05']],
             'tidal': [['csv:tidal:' + '3' * 32, '{0}. {1} · tracks: {2}', 1, 'Diamond set', 1]]}
    title, body, fields, _ = ProviderImports.csv_form(provider, '', '', lists)
    return dict(id='t1', title=title, body=body, fields=fields, ok='Import', cancel='', error='', focus='')


def target_combos(ui):
    combos = []
    def find(item):
        combos.extend([item] if item.inherits('QQuickComboBox') and item.isVisible() else [])
        for child in item.childItems():
            find(child)
    find(ui.qml('dialog.contentItem'))
    return combos


def test_the_target_is_chosen_by_keyboard_for_the_chosen_service_only(ui):
    ui.bridge.receive('question', target_form())
    assert ui.wait(lambda: ui.qml('dialog.opened'))
    ui.settle()
    combo, = target_combos(ui)
    assert combo.property('displayText') == 'A new playlist', 'a new list unless one is chosen'
    for _ in range(20):
        if ui.window.activeFocusItem() == combo:
            break
        ui.key(Qt.Key_Tab)
    assert ui.window.activeFocusItem() == combo
    ui.key(Qt.Key_Down)
    ui.key(Qt.Key_Down)
    assert ui.qml('dialog.values.target_spotify') == 'csv:spotify:' + '2' * 32
    assert combo.property('displayText').startswith('2. ' + LONG[:20])
    # Another service shows only its own lists; Spotify's choice stays out of its answer.
    ui.qml('dialog.setValue("provider", "tidal")')
    ui.settle()
    tidal, = target_combos(ui)
    assert tidal is not combo and tidal.property('count') == 2
    ui.qml('dialog.setValue("provider", "spotify")')
    ui.settle()
    ui.qml('dialog.setValue("path", "/music/set.csv")')
    ui.qml('dialog.accept()')
    ident, values = ui.bridge.backend.answers[-1]
    assert ident == 't1' and values['target_spotify'] == 'csv:spotify:' + '2' * 32 and values['provider'] == 'spotify'


@pytest.mark.parametrize('code', ['de', 'fr', 'ru'])  # the longest catalogs and the widest letters
def test_long_translations_fit_the_smallest_window(ui, code):
    ui.window.setWidth(760)
    ui.window.setHeight(520)
    english = ui.bridge._youtube_notice()
    ui.bridge.language(code)
    ui.settle()
    # Every heading and paragraph of the privacy notice is translated; addresses stay as they are.
    for source, shown in zip(english, ui.bridge._youtube_notice(), strict=True):
        assert shown['label'] != source['label'], (code, source['label'])
        assert (shown['value'] != source['value']) == (source['kind'] == 'note'), (code, source['name'])
    ui.bridge.receive('youtubeState', {'connected': False})
    ui.bridge.connectYouTube()
    assert ui.wait(lambda: ui.qml('dialog.visible'))
    ui.settle()
    assert ui.qml('dialog.title') != 'Connect YouTube' and ui.fits()
    agree = focus(ui, 'bool-agree')
    assert agree.mapToItem(ui.qml('dialog.contentItem'), QPointF(agree.width(), 0)).x() <= ui.qml('dialog.contentItem.width')
    assert not agree.property('contentItem').property('truncated') and ui.fits()
    ui.qml('dialog.reject()')
    ui.bridge.youtubePrivacy()
    assert ui.wait(lambda: ui.qml('dialog.visible') and ui.qml('dialog.info'))
    ui.settle()
    assert ui.qml('dialog.title') != 'YouTube privacy notice' and ui.fits()
    ui.qml('dialog.reject()')
    recovery(ui, 'fit', [dict(source='csv:spotify:' + '1' * 32, count=2, positions=list(range(1, 21)), matches=40)] * 2)
    assert ui.qml('dialog.title') != 'Bring back earlier Skip marks?' and ui.fits()
    combo, = target_combos(ui)
    assert combo.property('count') == 3
    for index in range(3):
        combo.setProperty('currentIndex', index)
        ui.settle()
        text = combo.property('contentItem')  # a clipping text field, so compare widths, not `truncated`
        assert text.property('contentWidth') <= text.property('width') - text.property('leftPadding') - text.property('rightPadding'), (
            code, combo.property('displayText'))
    ui.qml('dialog.reject()')
    youtube_view(ui, connected=False)
    banner = ui.item('youtubeAttribution')
    assert not banner.property('truncated') and banner.property('text').count('YouTube')
    assert ui.item('youtubeBanner').property('width') <= ui.window.width()
    ui.bridge.receive('sidebar', dict(items=playlists(), pinned=[], hidden=[]))
    ui.settle()
    assert ui.qml('playlistList.itemAtIndex(0).kindName') != 'Spotify playlist from a CSV file'
    # Two saved lists of one long name read apart from their first characters, even where the end is cut.
    ui.bridge.receive('question', target_form('spotify'))
    assert ui.wait(lambda: ui.qml('dialog.opened'))
    ui.settle()
    assert ui.fits()
    combo, = target_combos(ui)
    shown = []
    for index in range(3):
        combo.setProperty('currentIndex', index)
        ui.settle()
        shown.append(combo.property('displayText'))
    assert shown[0] != 'A new playlist' and shown[1].startswith('1. ') and shown[2].startswith('2. '), (code, shown)
    assert LONG in shown[1] and shown[1].replace('1. ', '2. ', 1) == shown[2]
    ui.qml('dialog.reject()')
    # A summary error, nested sentence included, reaches the window in the chosen language.
    from dj_digger.gui.backend import summary_error
    from dj_digger.services.playlist_csv import PlaylistCsvError
    ui.bridge.receive('error', summary_error(PlaylistCsvError('encoding', 4)))
    shown = ui.qml('root.errorMessage')
    assert '4' in shown and 'Line' not in shown and 'UTF-8 text' not in shown, shown


# --- Measured text widths last exactly as long as the rows they were measured for ---

SESSION = ('Secret Mix', 'Secret Song', 'Artist – Topic', API_VIDEO, 'entry-0')


def remembered(ui):
    """Session texts the window's width measurements still hold."""
    found = ui.qml('JSON.stringify(root.textWidths || {})')
    return [text for text in SESSION if text in found]


class Session:
    """A synthetic YouTube session through the real worker into the real window. Each event reaches the window on
    its own, and right after it, before the window runs anything queued or paints, the measurements may hold no
    session text the table's rows no longer carry. No timer or frame takes part in that check."""

    def __init__(self, backend, ui, monkeypatch):
        self.worker, self.events = backend
        self.ui, self.monkeypatch = ui, monkeypatch
        monkeypatch.setattr(self.worker.services.collection, 'collect', lambda *a: pytest.fail('SoundCloud read'))
        monkeypatch.setattr(youtube_auth, 'authorize', lambda *a, **kw: ('fake', 3600))
        self.connect(API())

    def connect(self, api):
        self.api = api
        self.monkeypatch.setattr(youtube_auth, 'request', api)
        dispatch(self.worker, 'youtube_login')

    def relay(self, done):
        """Hands over events up to the one ``done`` accepts and whatever is already queued after it."""
        finished = False
        while not finished or not self.events.empty():
            kind, value = self.events.get(timeout=10)
            assert kind != 'error', value
            self.ui.bridge.receive(kind, value)
            rows = repr(self.ui.bridge.table.rows)
            assert not [text for text in remembered(self.ui) if text not in rows], kind
            if kind == 'question':
                self.worker.answer(value['id'], {})
            finished = finished or done(kind, value)
        self.ui.settle()
        assert not [text for text in remembered(self.ui) if text not in repr(self.ui.bridge.table.rows)]

    def open(self, route):
        dispatch(self.worker, 'import_youtube', url=route)
        self.relay(lambda kind, value: kind == 'providerImport')
        assert 'Secret Song' in repr(self.ui.bridge.table.visible)
        assert 'Secret Song' in remembered(self.ui), 'the widths were measured while connected'

    def end(self, ending):
        if ending == 'expired':
            self.api.failure = 'expired'
            dispatch(self.worker, 'refresh', source=API_URL)
        else:
            if ending == 'revoke':
                self.api.failure = 'network'
            dispatch(self.worker, 'youtube_logout')
        self.disconnected()

    def disconnected(self):
        """The worker's whole answer to a session that ended, the reloaded list and sidebar included."""
        disconnected = False

        def done(kind, value):
            nonlocal disconnected
            disconnected = disconnected or kind == 'youtubeState' and not value['connected']
            return disconnected and kind == 'sidebar'
        self.relay(done)
        assert not self.worker.youtube.connected


@pytest.fixture
def session(backend, ui, monkeypatch):
    return Session(backend, ui, monkeypatch)


@pytest.mark.parametrize('route, ending', [(API_MUSIC, 'expired'), (API_URL, 'revoke')])
def test_disconnection_leaves_no_session_text_in_the_measurements(session, route, ending):
    session.open(route)
    # Rows a filter hides at the moment of disconnection were measured before it and count as well.
    session.ui.bridge.table.filter('no such text', {})
    session.ui.settle()
    assert not session.ui.bridge.table.visible and 'Secret Song' in remembered(session.ui)
    session.end(ending)
    assert not remembered(session.ui)


@pytest.mark.parametrize('case', ['refresh of the open list', 'new link while it is open'])
def test_the_worker_reloading_the_open_list_after_expiry_keeps_the_waiting_link(session, case):
    """Expiry reloads the open list in the worker after ``expired`` was sent: the same list, so the consent still
    leads to its Refresh question or to the new link's import."""
    ui, worker = session.ui, session.worker
    session.open(API_URL)
    sent = ui.bridge.backend.calls
    sent.clear()
    session.api.failure = 'expired'
    other = 'https://www.youtube.com/playlist?list=PLother-02'
    if case == 'refresh of the open list':
        worker.submit('refresh', {'source': API_URL})
    else:
        worker.submit('import_youtube', {'url': other})
    session.disconnected()
    assert ui.qml('desktop.view.source') == API_URL
    consent = next(q for q in reversed(ui.questions) if q['title'] == 'Connect YouTube')
    session.api.failure = None
    ui.bridge.answer(consent['id'], {'agree': True}, True)
    (action, values), = sent
    sent.clear()
    worker.submit(action, values)
    session.relay(lambda kind, value: kind == 'youtubeState' and value['connected'])
    if case == 'refresh of the open list':
        assert (ui.questions[-1]['title'], ui.questions[-1]['ok']) == ('YouTube is connected', 'Refresh')
        assert not sent
        ui.bridge.answer(ui.questions[-1]['id'], {}, True)
        assert sent == [('refresh', {'source': API_URL})]
    else:
        assert sent == [('import_youtube', {'url': other})]


def test_a_local_playlist_keeps_its_rows_and_drops_their_session_text_with_the_session(session):
    session.open(API_URL)
    worker = session.worker
    local = 'local-playlist:mixed'
    worker.services.state.db.save_local_playlist(local, 'User', [worker.rows[0].track])
    dispatch(worker, 'load', source=local)
    session.relay(lambda kind, value: kind == 'view' and value['source'] == local and value['rows'])
    assert 'Secret Song' in remembered(session.ui)
    session.end('logout')
    assert session.ui.bridge.table.visible and session.ui.bridge._view['source'] == local
    assert not remembered(session.ui)


def test_deleting_the_open_playlist_forgets_its_text_while_the_session_lasts(session):
    session.open(API_URL)
    session.worker.submit('delete_playlist', {'source': API_URL})
    session.relay(lambda kind, value: kind == 'view' and not value['rows'])
    assert session.worker.youtube.connected and not session.ui.bridge.table.rows
    assert not remembered(session.ui)


class Other(API):
    """A second account whose playlist names its tracks differently."""

    def __call__(self, route, params, token=None):
        found = json.dumps(super().__call__(route, params, token), ensure_ascii=False)
        return json.loads(found.replace('Secret', 'Second').replace('Artist', 'Singer'))


def test_the_next_session_finds_nothing_of_the_one_before(session):
    session.open(API_URL)
    session.end('logout')
    assert not remembered(session.ui)
    session.connect(Other())
    dispatch(session.worker, 'refresh', source=API_URL)
    session.relay(lambda kind, value: kind == 'view' and value['rows'])
    session.ui.settle()
    found = session.ui.qml('JSON.stringify(root.textWidths || {})')
    assert 'Second Song' in found and 'Singer – Topic' in found
    assert not [text for text in ('Secret Mix', 'Secret Song', 'Artist – Topic') if text in found]


def test_every_row_change_drops_the_widths_in_the_same_call(ui):
    """A patch, an update and a new view each replace the remembered widths at once, also two in a row."""
    youtube_view(ui)
    widths = lambda: ui.qml('JSON.stringify(root.textWidths || {})')  # noqa: E731
    key = 'youtube:api:' + 'a' * 64
    assert MARKER in widths()
    ui.bridge.receive('rowPatch', dict(generation=3, patches={key: {'title': 'Patched'}}))
    assert MARKER not in widths()
    # A patch measures nothing anew, as before widths were remembered, and the next filter measures the patched title.
    ui.bridge.table.filter('', {})
    ui.settle()
    assert 'Patched' in widths() and MARKER not in widths()
    rows = [dict(row, title='Updated') if row['key'] == key else row for row in ui.bridge.table.rows]
    ui.bridge.receive('rows', dict(generation=3, rows=rows))
    assert 'Patched' not in widths()
    ui.settle()
    assert 'Updated' in widths()
    # Two changes in a row before the window runs anything leave nothing measured for either earlier list.
    ui.bridge.receive('rowPatch', dict(generation=3, patches={key: {'title': 'Again'}}))
    ui.bridge.receive('view', dict(generation=4, title='Playlist', source=URL, provider='youtube', youtubeApi=True,
                                   csv=False, refreshable=True, local=False, rows=[]))
    assert not [text for text in ('Updated', 'Again', MARKER) if text in widths()]
    ui.settle()
    assert not [text for text in ('Updated', 'Again', MARKER) if text in widths()]
