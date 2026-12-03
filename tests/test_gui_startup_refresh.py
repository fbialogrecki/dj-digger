"""Exercise the desktop, SoundCloud adapter and SQLite with offline HTTP."""

import asyncio
import json
import logging
import os
import queue
import sqlite3
import sys
import threading
from contextlib import closing, contextmanager
from multiprocessing import connection as mpc
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import pytest
import requests
from conftest import FakeResponse

from dj_digger import auth, soundcloud
from dj_digger.config import AppConfig
from dj_digger.crate_models import CrateRecord
from dj_digger.gui import backend as desktop
from dj_digger.models import Cancelled, Crate, Track
from dj_digger.services import soundcloud_playlists
from dj_digger.services.runtime import ApplicationServices
from dj_digger.soundcloud_errors import SoundCloudError
from dj_digger.state import TrackState
from dj_digger.webext import link

PROFILE = 'https://soundcloud.com/artist'
SOURCES = [f'{PROFILE}/sets/set-{i}' for i in range(1, 6)]


def track(i):
    return Track(f'Cached {i}', f'{PROFILE}/track-{i}', id=i)


def playlist(identifier, ids=(1, 2), **fields):
    return FakeResponse(payload=dict(dict(kind='playlist', id=identifier, user_id=7, title=f'Set {identifier}',
                                          track_count=len(ids), tracks=[{'id': i} for i in ids]), **fields))


def metadata(ids, **fields):
    return FakeResponse(payload=[dict(id=int(i), title=f'Remote {i}', permalink_url=f'{PROFILE}/track-{i}', **fields)
                                 for i in ids.split(',')])


@pytest.fixture
def library(tmp_path, monkeypatch):
    monkeypatch.delenv('SOUNDCLOUD_OAUTH_TOKEN', raising=False)
    state = TrackState(tmp_path / 'startup.sqlite')
    db = state.db
    cache = soundcloud._client_id_cache()
    cache.parent.mkdir(parents=True)
    cache.write_text('x' * 32)

    def seed(source, identifier=None, *, title=None, alias=True, ids=(1, 2)):
        crate = CrateRecord.from_crate(Crate(source, [track(i) for i in ids], title or f'Set {identifier}',
                                            provider_id=identifier, owner_id=7 if identifier else None))
        record = dict(crate.to_json(), preserve_order=True)
        if alias and identifier:
            db.remember_collection(record)
        else:
            db.save_crate(record)
        return db.load_crate(source)

    @contextmanager
    def start(get, *, enabled=True):
        events = queue.Queue()
        emitted = []

        def emit(kind, value):
            emitted.append((kind, value))
            events.put((kind, value))

        def session(*, max_retries=5):
            def request(url, **kwargs):
                return get(max_retries == 0, url, kwargs)
            return SimpleNamespace(get=request, close=lambda: None)

        monkeypatch.setattr(soundcloud, 'create_requests_session', session)
        backend = desktop.Backend(emit, lambda: ApplicationServices(state=state, config=AppConfig()),
                                  refresh_playlists=enabled)

        def wait(kind):
            while True:
                event, value = events.get(timeout=5)
                if event == kind:
                    return value
                assert event != 'error', value

        def settle():
            async def pending():
                await asyncio.gather(*backend.tasks)
            asyncio.run_coroutine_threadsafe(pending(), backend.loop).result(timeout=5)

        backend.submit('start')
        wait('ready')
        try:
            yield backend, wait, settle, emitted
        finally:
            if backend.thread.is_alive():
                backend.close()
                backend.thread.join(timeout=5)
            assert not backend.thread.is_alive()

    return db, seed, start


@pytest.mark.parametrize('second_limit', [False, True])
def test_startup_cache_is_immediate_and_failures_share_the_cooldown(library, monkeypatch, caplog, second_limit):
    db, seed, start = library
    first, refused, offline, limited, last = SOURCES
    before = {source: seed(source, i) for i, source in enumerate(SOURCES, 1)}
    private = 'https://m.soundcloud.com/artist/sets/private/s-TESTSECRET?share=1'
    # Legacy share links may have no provider ID, but the stored alias already identifies the set.
    seed(private, title='Set 6')
    db.link_playlist_alias(6, private, db.snapshot_generations())
    duplicate = seed(f'{PROFILE}/sets/duplicate', 6, title='Z Alias 6', alias=False)
    for source in ('local-playlist:fixture', 'sc-snapshot:fixture', PROFILE, f'{PROFILE}/likes', f'{PROFILE}/track-2',
                   'https://soundcloud.com.evil.test/artist/sets/set', 'https://user@soundcloud.com/artist/sets/set'):
        seed(source, title=source)
    db.save_local_playlist(last, None, [track(77)])
    assert db.rename_crate(last, 'Set 5 renamed')
    assert db.set_removed_tracks(last, 'initial', ['2'], True)
    assert db.merge_track_metadata(last, 'initial', {'1': {'extra_links': [('Shop', 'https://x.example/local-edit')]}})
    monkeypatch.setenv('SOUNDCLOUD_OAUTH_TOKEN', 'FIXTURE-OAUTH')
    caplog.set_level(logging.DEBUG)
    entered, release = threading.Event(), threading.Event()
    calls, waits = [], []
    now = 0.
    attempts = 0

    def get(startup, url, request):
        nonlocal attempts
        assert startup and request['allow_redirects'] is False
        assert request['headers'] == {'Authorization': 'OAuth FIXTURE-OAUTH'}
        params = request['params']
        calls.append((url, params.get('url') or params.get('ids'), now))
        if url == f'{soundcloud.API_ROOT}/tracks':
            assert params['ids'] == '99'
            return metadata('99', purchase_url='https://artist.example/link-hub')
        assert url == f'{soundcloud.API_ROOT}/resolve'
        source = params['url']
        if source == first:
            entered.set()
            assert release.wait(5)
            return playlist(1, track_count=3)
        if source == refused:
            return FakeResponse(403)
        if source == offline:
            raise requests.ConnectionError(f'Offline: {source}')
        if source == limited:
            attempts += 1
            if attempts == 1 or second_limit:
                return FakeResponse(429, headers={'Retry-After': '7' if attempts == 1 else '11'})
            return playlist(4)
        if source == last:
            return playlist(5, (2, 1, 99, 2))
        assert source == private
        logging.getLogger('urllib3.connectionpool').debug('GET /resolve?url=%s', source)
        return playlist(6)

    def wait_cooldown(delay):
        nonlocal now
        waits.append((delay, len(calls)))
        now += delay
        return False

    monkeypatch.setattr(desktop, 'monotonic', lambda: now)
    with start(get) as (backend, wait, settle, emitted):
        assert entered.wait(5)
        monkeypatch.setattr(backend.refresh_cancel, 'wait', wait_cooldown)
        backend.submit('refresh_saved_playlists')
        backend.submit('load', {'source': last})
        view = wait('view')
        assert [row['key'] for row in view['rows']] == ['1', '77']
        backend.submit('mark', dict(generation=view['generation'], keys=['1'], status='got'))
        assert wait('rowPatch')['patches'] == {'1': {'status': 'got'}}
        assert [call[1] for call in calls] == [first]
        release.set()
        settle()
        assert [value for kind, value in emitted if kind == 'view'] == [view]
        assert not {kind for kind, _ in emitted} & {'busy', 'error', 'question', 'message'}
        assert backend.generation == view['generation']
        assert [call[1] for call in calls] == [first, refused, offline, limited, limited, last, '99', private]
        assert waits == ([(7, 4), (11, 5)] if second_limit else [(7, 4)])
        assert calls[4][2] == 7 and calls[5][2] == (18 if second_limit else 7)
        assert [db.load_crate(source) for source in SOURCES[:4]] == [before[source] for source in SOURCES[:4]]
        saved = db.load_crate(last)
        assert [item['id'] for item in saved['tracks']] == [2, 1, 99, 2]
        assert saved['title'] == 'Set 5 renamed' and saved['removed_track_keys'] == ['2']
        assert saved['tracks'][1]['extra_links'] == [['Shop', 'https://x.example/local-edit']]
        assert [item.id for item in db.load_local_playlist(last, as_record=True).active_tracks] == [1, 99, 77]
        assert backend.services.state.get('1') == 'got'
        assert db.load_crate(private)['provider_id'] == 6 and db.load_crate(duplicate['source']) == duplicate
        sidebars = [value for kind, value in emitted if kind == 'sidebar']
        assert len(sidebars) == 2
        assert next(item for item in sidebars[-1]['items'] if item['source'] == last)['count'] == 3
        assert all(secret not in caplog.text for secret in (private, 'TESTSECRET', 'FIXTURE-OAUTH', refused, offline))


@pytest.mark.parametrize('change', ['metadata', 'delete-recreate', 'account', 'alias'])
def test_in_flight_refresh_cannot_overwrite_a_changed_record_or_session(library, monkeypatch, change):
    db, seed, start = library
    source, queued = SOURCES[:2]
    before = seed(source, None if change == 'alias' else 1, title='A')
    seed(queued, 2)
    replaced = None
    entered, release = threading.Event(), threading.Event()
    calls = []

    def get(startup, url, request):
        assert startup
        params = request['params']
        calls.append(params.get('url') or params['ids'])
        if params.get('url') == source:
            entered.set()
            assert release.wait(5)
            return playlist(1, (1, 99))
        if params.get('url') == queued:
            return playlist(2)
        return metadata(params['ids'])

    with start(get) as (_, _, settle, emitted):
        assert entered.wait(5)
        if change == 'metadata':
            assert db.merge_track_metadata(source, 'initial', {'1': {'description': 'Local edit in flight'}})
        elif change == 'delete-recreate':
            db.delete_crates([source, queued])
            seed(source, 1, title='Re-imported')
            seed(queued, 2, title='Re-imported queued set')
        elif change == 'account':
            monkeypatch.setenv('SOUNDCLOUD_OAUTH_TOKEN', 'OTHER-ACCOUNT')
        else:
            other = f'{PROFILE}/sets/other'
            replaced = seed(other, 1)
        expected = db.load_crate(source)
        release.set()
        settle()
        assert db.load_crate(source) == expected
        if replaced:
            assert db.load_crate(other) == replaced
        if change in ('delete-recreate', 'account'):
            assert queued not in calls
        if change == 'account':
            assert calls == [source] and expected == before
        assert not {kind for kind, _ in emitted} & {'busy', 'view', 'error', 'question'}


@pytest.mark.parametrize('queued', [True, False])
def test_manual_refresh_claims_the_queue_or_waits_for_the_active_read(library, queued):
    _, seed, start = library
    first, second = SOURCES[:2]
    seed(first, 1)
    seed(second, 2)
    target = second if queued else first
    entered, release = threading.Event(), threading.Event()
    calls = []

    def get(startup, url, request):
        params = request['params']
        calls.append((startup, params.get('url') or params.get('ids')))
        if url.endswith('/tracks'):
            return metadata(params['ids'])
        source = params['url']
        if startup and source == first:
            entered.set()
            assert release.wait(5)
        return playlist(SOURCES.index(source) + 1)

    with start(get) as (backend, wait, settle, emitted):
        assert entered.wait(5)
        backend.submit('load', {'source': target})
        assert wait('view')['rows'][0]['title'] == 'Cached 1'
        backend.submit('refresh')
        assert wait('busy')['value']
        assert calls == [(True, first)]
        release.set()
        settle()
        assert ((True, second) in calls) == (not queued)
        assert [call[1] for call in calls if not call[0]] == [target, '1,2']
        views = [value for kind, value in emitted if kind == 'view']
        assert len(views) == 2 and views[-1]['rows'][0]['title'] == 'Remote 1'


def test_startup_refresh_is_opt_in(library):
    _, seed, start = library
    seed(SOURCES[0], 1)
    calls = []
    with start(lambda *args: calls.append(args), enabled=False) as (backend, _, settle, _):
        backend.submit('refresh_saved_playlists')
        settle()
        assert not calls


@pytest.mark.parametrize('manual', ['cancelled', 'busy'])
def test_unsuccessful_manual_refresh_leaves_the_other_set_queued(library, manual):
    _, seed, start = library
    first, second = SOURCES[:2]
    seed(first, 1)
    seed(second, 2)
    entered, release = threading.Event(), threading.Event()
    calls = []

    def get(startup, url, request):
        if url.endswith('/tracks'):
            return metadata(request['params']['ids'])
        source = request['params']['url']
        calls.append((startup, source))
        if source == first:
            entered.set()
            assert release.wait(5)
        return playlist(1) if source == first else playlist(2, (1, 99))

    with start(get) as (backend, wait, settle, _):
        try:
            assert entered.wait(5)
            if manual == 'busy':
                async def occupy():
                    return backend.services.operations.start('Fixture busy')
                handle = asyncio.run_coroutine_threadsafe(occupy(), backend.loop).result(5)
            backend.submit('refresh', {'source': second})
            if manual == 'busy':
                assert 'Fixture busy' in wait('error')['text']
                backend.services.operations.finish(handle)
            else:
                assert wait('busy')['value']
                backend.submit('cancel')
                assert not wait('busy')['value']
            assert calls == [(True, first)]
        finally:
            release.set()
        settle()
        assert calls == [(True, first), (True, second)]
        assert [track['id'] for track in backend.services.state.db.load_crate(second)['tracks']] == [1, 99]


@pytest.mark.parametrize('cancel_manual', [False, True])
def test_manual_refresh_shares_cooldown_without_holding_up_the_queue(library, monkeypatch, cancel_manual):
    db, seed, start = library
    first, second, third = SOURCES[:3]
    for i, source in enumerate((first, second, third), 1):
        seed(source, i)
    entered, release = threading.Event(), threading.Event()
    startup_waiting, manual_waiting, expire = (threading.Event() for _ in range(3))
    now = 0.
    calls = []

    def get(startup, url, request):
        params = request['params']
        source = params.get('url')
        calls.append((startup, source or params['ids'], now))
        if source == first and len(calls) == 1:
            entered.set()
            assert release.wait(5)
            return FakeResponse(429, headers={'Retry-After': '4000'})
        if url.endswith('/tracks'):
            return metadata(params['ids'])
        return playlist(SOURCES.index(source) + 1, (1, 99))

    def cooldown(delay):
        assert delay == 4000
        startup_waiting.set()
        assert expire.wait(5)
        return False

    monkeypatch.setattr(desktop, 'monotonic', lambda: now)
    with start(get) as (backend, wait, settle, _):
        try:
            assert entered.wait(5)
            monkeypatch.setattr(backend.refresh_cancel, 'wait', cooldown)
            original = backend.wait_for_refresh_cooldown

            async def observe(cancel):
                if cancel is not backend.refresh_cancel and backend.refresh_deadline > now:
                    real_wait = cancel.wait

                    def manual_wait(delay):
                        assert delay == 4000
                        manual_waiting.set()
                        return real_wait(delay) if cancel_manual else (expire.wait(5) and cancel.is_set())

                    monkeypatch.setattr(cancel, 'wait', manual_wait)
                await original(cancel)

            monkeypatch.setattr(backend, 'wait_for_refresh_cooldown', observe)
            if cancel_manual:
                release.set()
                assert startup_waiting.wait(5)
            backend.submit('refresh', {'source': second})
            assert wait('busy')['value']
            release.set()
            assert startup_waiting.wait(5) and manual_waiting.wait(5)
            assert calls == [(True, first, 0)]
            if cancel_manual:
                backend.submit('cancel')
                assert not wait('busy')['value']
                assert calls == [(True, first, 0)]
            now = 4000
        finally:
            release.set()
            expire.set()
        settle()
        assert all(sent_at == 4000 for _, _, sent_at in calls[1:])
        assert (True, third, 4000) in calls
        assert (cancel_manual, second, 4000) in calls
        if cancel_manual:
            assert (False, second, 4000) not in calls
        assert [track['id'] for track in db.load_crate(third)['tracks']] == [1, 99]


def test_partial_manual_hydration_keeps_the_cache_view_and_startup_queue(library):
    db, seed, start = library
    first, second = SOURCES[:2]
    seed(first, 1)
    before = seed(second, 2)
    entered, release = threading.Event(), threading.Event()
    calls = []

    def get(startup, url, request):
        params = request['params']
        key = params.get('url') or params['ids']
        calls.append((startup, key))
        if key == first:
            entered.set()
            assert release.wait(5)
            return playlist(1)
        if key == second:
            if startup:
                assert db.load_crate(second) == before
            return playlist(2, (1, 2, 99))
        assert url.endswith('/tracks')
        return metadata('99' if startup else '1')

    with start(get) as (backend, wait, settle, emitted):
        try:
            assert entered.wait(5)
            backend.submit('refresh', {'source': second})
            view = wait('view')
            assert [row['key'] for row in view['rows']] == ['1', '2']
            assert wait('busy')['value']
        finally:
            release.set()
        settle()
        assert calls == [(True, first), (False, second), (False, '1,2,99'), (True, second), (True, '99')]
        assert [value for kind, value in emitted if kind == 'view'] == [view]
        assert [track['id'] for track in db.load_crate(second)['tracks']] == [1, 2, 99]


def test_cooldown_from_the_last_startup_response_still_gates_manual_refresh(library, monkeypatch):
    db, seed, start = library
    source = SOURCES[0]
    before = seed(source, 1)
    entered, release, manual_waiting = (threading.Event() for _ in range(3))
    now = 0.
    calls = []

    def get(startup, url, request):
        params = request['params']
        key = params.get('url') or params['ids']
        calls.append((startup, key, now))
        if len(calls) == 1:
            entered.set()
            assert release.wait(5)
            return FakeResponse(429, headers={'Retry-After': '2'})
        if startup:
            return FakeResponse(429, headers={'Retry-After': '4000'})
        return metadata(params['ids']) if url.endswith('/tracks') else playlist(1, (1, 2, 99))

    def startup_wait(delay):
        nonlocal now
        assert delay == 2
        now += delay
        return False

    monkeypatch.setattr(desktop, 'monotonic', lambda: now)
    with start(get) as (backend, wait, settle, _):
        try:
            assert entered.wait(5)
            monkeypatch.setattr(backend.refresh_cancel, 'wait', startup_wait)
        finally:
            release.set()
        settle()
        assert backend.refresh_claimed is None and backend.refresh_deadline == 4002
        original = backend.wait_for_refresh_cooldown

        async def observe(cancel):
            real_wait = cancel.wait

            def observe_wait(delay):
                assert delay == 4000
                manual_waiting.set()
                return real_wait(delay)

            monkeypatch.setattr(cancel, 'wait', observe_wait)
            await original(cancel)

        monkeypatch.setattr(backend, 'wait_for_refresh_cooldown', observe)
        backend.submit('refresh', {'source': source})
        assert wait('busy')['value']
        assert manual_waiting.wait(5)
        backend.submit('cancel')
        assert not wait('busy')['value']
        assert calls == [(True, source, 0), (True, source, 2)]
        assert db.load_crate(source) == before
        now = 4002
        backend.submit('refresh', {'source': source})
        assert wait('busy')['value']
        settle()
        assert calls[2:] == [(False, source, 4002), (False, '1,2,99', 4002)]
        assert [track['id'] for track in db.load_crate(source)['tracks']] == [1, 2, 99]


@pytest.mark.parametrize('legacy', [False, True])
def test_bad_alias_can_use_a_complete_saved_alternative(library, legacy):
    db, seed, start = library
    first, second, third = SOURCES[:3]
    seed(first, None if legacy else 1, title='A')
    seed(second, None if legacy else 1, title='B', alias=False)
    seed(third, 3, title='C')
    if not legacy:
        assert db.rename_crate(first, 'A renamed')
        assert db.merge_track_metadata(first, 'initial', {'1': {'description': 'Canonical edit'}})
    before = [db.load_crate(source) for source in (first, second)]
    calls = []

    def get(startup, url, request):
        assert startup
        params = request['params']
        key = params.get('url') or params['ids']
        calls.append(key)
        if key == first:
            return playlist(1, track_count=3) if legacy else FakeResponse(404)
        if key == second:
            return playlist(1, (1, 99))
        if key == third:
            return playlist(3, (1, 77))
        assert url.endswith('/tracks')
        return metadata(key)

    with start(get) as (_, _, settle, _):
        settle()
        assert calls == [first, second, '99', third, '77']
        canonical, other = (second, first) if legacy else (first, second)
        assert db.playlist_aliases()['1'] == canonical
        saved = db.load_crate(canonical)
        assert [track['id'] for track in saved['tracks']] == [1, 99]
        assert db.load_crate(other) == before[0 if legacy else 1]
        if not legacy:
            assert saved['title'] == 'A renamed' and saved['tracks'][0]['description'] == 'Canonical edit'


def test_private_source_failure_cannot_use_an_id_lookup_or_a_different_owner(library, monkeypatch):
    db, seed, start = library
    private = SOURCES[0] + '/s-TESTPRIVATE?secret_token=s-TESTQUERY'
    alternative = SOURCES[1]
    before = seed(private, 1, title='A')
    other = seed(alternative, 1, title='B', alias=False)
    monkeypatch.setenv('SOUNDCLOUD_OAUTH_TOKEN', 'FIXTURE-PRIVATE')
    calls = []

    def get(startup, url, request):
        assert startup and url == f'{soundcloud.API_ROOT}/resolve'
        assert request['allow_redirects'] is False and request['headers'] == {'Authorization': 'OAuth FIXTURE-PRIVATE'}
        calls.append(request['params']['url'])
        if calls[-1] == private:
            return FakeResponse(302, headers={'Location': 'https://fixture.invalid/redirect'})
        assert calls[-1] == alternative
        return playlist(1, (1, 99), user_id=8)

    with start(get) as (_, _, settle, _):
        settle()
        assert calls == [private, alternative]
        assert db.load_crate(private) == before and db.load_crate(alternative) == other


@pytest.mark.parametrize('replace_client', [False, True])
def test_account_change_after_sqlite_enqueue_cannot_commit(library, monkeypatch, replace_client):
    db, seed, start = library
    first, second = SOURCES[:2]
    before = seed(first, 1)
    second_before = seed(second, 2)
    monkeypatch.setenv('SOUNDCLOUD_OAUTH_TOKEN', 'FIXTURE-OLD')
    blocked, release, enqueued = (threading.Event() for _ in range(3))
    submit = db._executor.submit
    calls = []

    def block():
        blocked.set()
        assert release.wait(5)

    def capture(fn, *args, **kwargs):
        future = submit(fn, *args, **kwargs)
        if fn.__name__ == 'remember_collection':
            enqueued.set()
        return future

    def get(startup, _url, request):
        assert startup and request['headers'] == {'Authorization': 'OAuth FIXTURE-OLD'}
        params = request['params']
        calls.append(params.get('url') or params['ids'])
        if calls[-1] == first:
            return playlist(1, (1, 99))
        assert calls[-1] == '99'
        submit(block)
        assert blocked.wait(5)
        return metadata('99')

    monkeypatch.setattr(db._executor, 'submit', capture)
    with start(get) as (backend, _, settle, _):
        try:
            assert enqueued.wait(5)
            if replace_client:
                backend.services.adopt_login('FIXTURE-OLD')
            else:
                monkeypatch.setenv('SOUNDCLOUD_OAUTH_TOKEN', 'FIXTURE-NEW')
        finally:
            release.set()
        settle()
        assert calls == [first, '99']
        assert db.load_crate(first) == before and db.load_crate(second) == second_before


@pytest.mark.parametrize('first', ['sign-out', 'commit'])
def test_actual_sign_out_and_startup_commit_are_serialized_off_the_backend_loop(library, monkeypatch, first):
    db, seed, start = library
    source = SOURCES[0]
    before = seed(source, 1)
    auth.save_token('FIXTURE-OLD', 'fixture', 7)
    hydrating, finish_http, committing, finish_commit, attempting_sign_out, clearing, finish_clear = (
        threading.Event() for _ in range(7)
    )
    calls = []
    writing = False

    def trace(statement):
        nonlocal writing
        if statement.upper() == 'BEGIN IMMEDIATE':
            writing = True
        if statement.upper() == 'COMMIT' and writing:
            writing = False
            committing.set()
            assert finish_commit.wait(5)

    def get(startup, url, request):
        assert startup and request['headers'] == {'Authorization': 'OAuth FIXTURE-OLD'}
        params = request['params']
        calls.append(params.get('url') or params['ids'])
        if not url.endswith('/tracks'):
            return playlist(1, (1, 2, 99))
        hydrating.set()
        assert finish_http.wait(5)
        db._executor.submit(db._conn.set_trace_callback, trace).result(5)
        return metadata('99')

    real_clear = auth.clear_token

    def clear():
        clearing.set()
        assert finish_clear.wait(5)
        real_clear()

    monkeypatch.setattr(auth, 'clear_token', clear)
    with start(get) as (backend, wait, settle, _):
        sign_out = backend.services.sign_out

        def observe_sign_out():
            attempting_sign_out.set()
            sign_out()

        monkeypatch.setattr(backend.services, 'sign_out', observe_sign_out)
        try:
            assert hydrating.wait(5)
            client = backend.services.client
            if first == 'commit':
                finish_http.set()
                assert committing.wait(5)
            backend.submit('logout')
            question = wait('question')
            assert question['title'] == 'Sign out'
            backend.answer(question['id'], {})
            assert attempting_sign_out.wait(5)
            if first == 'sign-out':
                assert clearing.wait(5)
                finish_http.set()
                assert not committing.wait(.1)
            else:
                assert not clearing.wait(.1)
            responsive = threading.Event()

            def read_client():
                assert backend.services.client is client
                responsive.set()

            backend.loop.call_soon_threadsafe(read_client)
            assert responsive.wait(2)
        finally:
            finish_http.set()
            finish_commit.set()
            finish_clear.set()
        settle()
        assert clearing.is_set() and backend.services.client is not client
        assert auth.get_stored_token() is None and calls == [source, '99']
        saved = db.load_crate(source)
        if first == 'sign-out':
            assert not committing.is_set() and saved == before
        else:
            assert [track['id'] for track in saved['tracks']] == [1, 2, 99]


@pytest.mark.parametrize('result', ['empty', 'paginated', 'wrong-id', 'wrong-owner', 'missing-track'])
def test_startup_retains_a_complete_copy_when_membership_cannot_replace_it(library, result):
    db, seed, start = library
    source = SOURCES[0]
    before = seed(source, 1)

    def get(startup, url, _request):
        assert startup
        if url.endswith('/tracks'):
            assert result == 'missing-track'
            return FakeResponse(payload=[])
        replies = {
            'empty': playlist(1, ()),
            'paginated': playlist(1, (1,), next_href=f'{soundcloud.API_ROOT}/playlists/1'),
            'wrong-id': playlist(5, (1,)),
            'wrong-owner': playlist(1, (1,), user_id=8),
            'missing-track': playlist(1, (1, 99)),
        }
        return replies[result]

    with start(get) as (_, _, settle, emitted):
        settle()
        assert db.load_crate(source) == before
        assert [kind for kind, _ in emitted].count('sidebar') == 1


def test_cold_client_id_discovery_failure_is_attempted_once(library):
    _, seed, start = library
    soundcloud._client_id_cache().unlink()
    for i, source in enumerate(SOURCES, 1):
        seed(source, i)
    calls = []

    def get(startup, url, request):
        calls.append((startup, url))
        assert 'headers' not in request
        raise requests.ConnectionError('Offline')

    with start(get) as (_, _, settle, _):
        settle()
        assert calls == [(True, soundcloud.DISCOVER_URL)]


def test_close_interrupts_a_long_cooldown(library, monkeypatch):
    _, seed, start = library
    seed(SOURCES[0], 1)
    entered, release, waiting = threading.Event(), threading.Event(), threading.Event()

    def limit(*_):
        entered.set()
        assert release.wait(5)
        return FakeResponse(429, headers={'Retry-After': '4000'})

    with start(limit) as (backend, _, _, _):
        assert entered.wait(5)
        real_wait = backend.refresh_cancel.wait

        def wait(delay):
            waiting.set()
            return real_wait(delay)

        monkeypatch.setattr(backend.refresh_cancel, 'wait', wait)
        release.set()
        assert waiting.wait(5)
        backend.close()
        backend.thread.join(timeout=2)
        assert not backend.thread.is_alive()


@pytest.mark.parametrize('header, expected', [('7', 7), ('bogus', None), ('Wed, 21 Oct 2015 07:28:00 GMT', 0)])
@pytest.mark.parametrize('endpoint', ['api', 'discover', 'bundle'])
def test_rate_limit_header_is_read_from_every_soundcloud_request(library, header, expected, endpoint):
    asset = 'https://a-v2.sndcdn.com/assets/fixture.js'

    def get(url, **_):
        if endpoint == 'bundle' and url == soundcloud.DISCOVER_URL:
            return FakeResponse(text=asset)
        return FakeResponse(429, headers={'Retry-After': header})

    with soundcloud.SoundCloudClient(session=SimpleNamespace(get=get, close=lambda: None)) as client:
        with pytest.raises(SoundCloudError) as caught:
            if endpoint == 'api':
                client.resolve(SOURCES[0])
            else:
                client._discover_client_id(force=True)
    assert (caught.value.status_code, caught.value.retry_after) == (429, expected)


@pytest.fixture
def removal_peer(monkeypatch):
    """An offline socket peer that advertises removal like the shipped extension."""
    if sys.platform != 'linux':
        pytest.skip('SoundCloud playlist removal requires the Linux transport')
    hello = dict(event='hello', protocol=link.PROTOCOL, instance='fixture', browser='Fixture browser',
                 permissions=True, playlistWrite=True, playlistRemove=True)
    with TemporaryDirectory(prefix='rm-') as directory:
        address = (link.PIPE_PREFIX + Path(directory).name if os.name == 'nt' else str(Path(directory) / 's'))
        key = b'x' * 32
        with link.Listener(address, key) as listener, mpc.Client(address, authkey=key) as peer:
            # Background now-playing updates are unrelated to the removal/cancel wire contract.
            monkeypatch.setattr(listener, 'publish_player', lambda _state: None)

            def send(frame):
                peer.send_bytes(json.dumps(frame).encode())

            send(hello)
            connection = listener.connection()
            opened = []
            open_session = connection.session

            def session():
                opened.append(value := open_session())
                return value

            def update(**fields):
                expected = dict(hello, **fields)
                if expected['playlistRemove'] is None:
                    del expected['playlistRemove']
                send(expected)
                with listener._cond:
                    assert listener._cond.wait_for(lambda: connection.hello == expected, 5)

            def receive():
                assert peer.poll(5), 'no frame received'
                return json.loads(peer.recv_bytes())

            monkeypatch.setattr(connection, 'session', session)
            yield SimpleNamespace(listener=listener, connection=connection, socket=peer, sessions=opened,
                                  update=update, send=send, receive=receive)


REMOVAL_A, REMOVAL_B = SOURCES[:2]
REMOVAL_MEMBERS = (3, 1, 2)
REMOVAL_ARGS = dict(track=f'{PROFILE}/track-1', account=PROFILE, destination=REMOVAL_A)
UNCERTAIN = 'Could not confirm the removal on SoundCloud'


def begin_removal(backend, peer, view, **selection):
    backend.services.browser_link = peer.listener
    return asyncio.run_coroutine_threadsafe(backend.action_remove_from_soundcloud(
        {'generation': view['generation'], 'keys': ['1'], **selection}), backend.loop)


def removal_request(peer):
    frame = peer.receive()
    assert frame == {'id': frame['id'], 'cmd': 'playlist.removeTrack', 'args': REMOVAL_ARGS}
    assert len(peer.sessions) == 1
    return frame['id']


@pytest.fixture
def removal_library(library, tmp_path):
    db, seed, start = library
    auth.save_token('FIXTURE-REMOVAL', 'artist', 7)
    file = tmp_path / 'track-1.wav'
    file.write_bytes(b'local audio fixture')
    db.set_track_state('1', 'got', str(file))
    for identifier, source in enumerate((REMOVAL_A, REMOVAL_B), 1):
        seed(source, identifier, ids=REMOVAL_MEMBERS)
        db.rename_crate(source, f'Local rename {identifier}')
        db.save_local_playlist(source, None, [track(97), track(1), track(98)], preserve_duplicates=True)
        raw = db.load_crate(source)
        raw['removed_track_keys'] = ['97']
        raw['new_track_keys'] = ['1', '2', '98']
        raw['tracks'][0]['description'] = 'Cached metadata'
        db.save_crate(raw)

    def rows():
        with closing(sqlite3.connect(db.path)) as conn:
            return SimpleNamespace(
                a=conn.execute('SELECT * FROM crates WHERE source=?', (REMOVAL_A,)).fetchall(),
                b=conn.execute('SELECT * FROM crates WHERE source=?', (REMOVAL_B,)).fetchall(),
                overlay_a=conn.execute('SELECT * FROM local_playlist_soundcloud_items WHERE source=? ORDER BY position',
                                       (REMOVAL_A,)).fetchall(),
                overlay_b=conn.execute('SELECT * FROM local_playlist_soundcloud_items WHERE source=? ORDER BY position',
                                       (REMOVAL_B,)).fetchall(),
                status=conn.execute('SELECT * FROM track_states').fetchall(),
                files=conn.execute('SELECT * FROM track_local_files').fetchall(),
                aliases=db.playlist_aliases(), generations=db.snapshot_generations(), contents=file.read_bytes(),
            )

    return SimpleNamespace(db=db, start=start, rows=rows)


def removal_api(path, request, *, members=REMOVAL_MEMBERS, account=None, track_fields=None, **playlist_fields):
    assert request['headers'] == {'Authorization': 'OAuth FIXTURE-REMOVAL'}
    if path == '/me':
        return FakeResponse(payload=account or {'id': 7, 'permalink_url': PROFILE})
    if path == '/tracks':
        assert request['params']['ids'] == '1'
        return FakeResponse(payload=[dict({'id': 1, 'title': 'Verified track', 'permalink_url': REMOVAL_ARGS['track']},
                                          **(track_fields or {}))])
    assert path == '/playlists/1'
    fields = dict({'title': 'Server playlist title', 'permalink_url': REMOVAL_A}, **playlist_fields)
    return playlist(1, members, **fields)


@pytest.mark.parametrize('winner', ['remove', 'startup', 'unconfirmed', 'unchanged-postcheck'])
def test_removal_races_startup_refresh_in_both_commit_orders(removal_library, removal_peer, monkeypatch, winner):
    db, start, rows = removal_library.db, removal_library.start, removal_library.rows
    old = rows()
    settled = [row for row in old.overlay_a if row[2] != '1']
    startup_record = committed = removal_view = None
    refresh_entered, release_refresh, postcheck_entered, release_postcheck = (threading.Event() for _ in range(4))
    requests_seen, cas_results = [], []
    remember = db.remember_collection

    def observe(*args, **kwargs):
        result = remember(*args, **kwargs)
        cas_results.append((bool(kwargs.get('forget_keys')), result))
        return result

    def get(startup, url, request):
        path = url.removeprefix(soundcloud.API_ROOT)
        if startup:
            if path == '/tracks':
                requests_seen.append('startup hydrate 99')
                assert request['params']['ids'] == '99'
                return metadata('99')
            assert path == '/resolve'
            if request['params']['url'] == REMOVAL_B:
                return playlist(2, REMOVAL_MEMBERS)
            assert request['params']['url'] == REMOVAL_A
            refresh_entered.set()
            assert release_refresh.wait(5)
            return playlist(1, (*REMOVAL_MEMBERS, 99), title='Different stale server title')
        requests_seen.append(path)
        if path == '/playlists/1' and requests_seen.count(path) == 3:
            postcheck_entered.set()
            assert release_postcheck.wait(5)
            if winner != 'unchanged-postcheck':
                return removal_api(path, request, members=(3, 2))
        return removal_api(path, request)

    monkeypatch.setattr(db, 'remember_collection', observe)
    with start(get) as (backend, wait, settle, emitted):
        try:
            assert refresh_entered.wait(5)
            backend.submit('load', {'source': REMOVAL_A})
            view = wait('view')
            future = begin_removal(backend, removal_peer, view)
            question = wait('question')
            assert question['ok'] == 'Remove from SoundCloud'
            assert {f['name']: f['value'] for f in question['fields']} == {
                'track': 'Verified track', 'playlist': 'Server playlist title', 'account': PROFILE,
                'browser': 'Fixture browser',
            }
            assert requests_seen == ['/me', '/tracks', '/playlists/1']
            assert not removal_peer.sessions and not removal_peer.socket.poll(0)
            backend.answer(question['id'], {})
            rid = removal_request(removal_peer)
            assert requests_seen == ['/me', '/tracks', '/playlists/1', '/me', '/playlists/1']
            if winner == 'unconfirmed':
                removal_peer.send(dict(id=rid, ok=False, error={'code': 'unconfirmed'}))
            else:
                removal_peer.send(dict(id=rid, ok=True, result={'destination': REMOVAL_A}))
                assert postcheck_entered.wait(5)
            assert rows() == old  # no local writes even after the browser acknowledged the request
            if winner == 'startup':
                release_refresh.set()
                settle()
                startup_record = rows()
                # The server list now holds the locally added 1, so that addition is settled and cleared.
                assert startup_record.a != old.a and startup_record.overlay_a == settled
            release_postcheck.set()
            if winner == 'remove':
                future.result(5)
                committed = rows()
                removal_view = wait('view')
                assert removal_view['generation'] == view['generation'] + 1
                assert [row['key'] for row in removal_view['rows']] == ['3', '2', '98']
            elif winner == 'startup':
                with pytest.raises(ValueError, match='Removed on SoundCloud; refresh this playlist'):
                    future.result(5)
                assert rows() == startup_record
            else:
                with pytest.raises(ValueError, match=UNCERTAIN):
                    future.result(5)
                assert rows() == old
        finally:
            release_postcheck.set()
            release_refresh.set()
        settle()
        assert not removal_peer.socket.poll(0) and not removal_peer.connection._sessions
        saved = db.load_crate(REMOVAL_A)
        current = rows()
        assert saved['title'] == 'Local rename 1' and saved['renamed']
        assert saved['removed_track_keys'] == ['97'] and saved['tracks'][0]['description'] == 'Cached metadata'
        assert (vars(current) | {'a': old.a, 'overlay_a': old.overlay_a}) == vars(old)
        assert 'startup hydrate 99' in requests_seen
        messages = [value['text'] for kind, value in emitted if kind == 'message']
        views = [value for kind, value in emitted if kind == 'view']
        assert 'error' not in {kind for kind, _ in emitted}
        if winner == 'remove':
            assert cas_results[0][0] and cas_results[0][1] is not None and cas_results[1:] == [(False, None)]
            assert current == committed and [row['id'] for row in saved['tracks']] == [3, 2]
            assert current.overlay_a == settled
            assert saved['new_track_keys'] == ['2', '98']
            assert views == [view, removal_view] and messages == ['Track removed from SoundCloud']
        else:
            assert cas_results[0][0] is False and cas_results[0][1] is not None
            assert cas_results[1:] == ([(True, None)] if winner == 'startup' else [])
            assert [row['id'] for row in saved['tracks']] == [3, 1, 2, 99]
            assert current.overlay_a == settled
            assert views == [view] and not messages and backend.generation == view['generation']


@pytest.mark.parametrize('case', [
    'no-capability', 'invalid-capability', 'no-permissions', 'stale-view', 'no-selection', 'multiple-selection',
    'foreign', 'unknown-owner', 'missing-id', 'partial', 'local', 'snapshot', 'private-link', 'alias', 'overlay-only',
    'duplicate-target', 'server-duplicate', 'server-missing', 'partial-server', 'foreign-server', 'destination',
    'wrong-me', 'wrong-track',
])
def test_removal_refuses_before_prompt_or_session(removal_library, removal_peer, case):
    db, start, rows = removal_library.db, removal_library.start, removal_library.rows
    raw = db.load_crate(REMOVAL_A)
    source = {'local': 'local-playlist:test', 'snapshot': 'sc-snapshot:test',
              'private-link': REMOVAL_A + '/s-FIXTURE'}.get(case, REMOVAL_A)
    if case == 'alias':
        db.delete_crate(REMOVAL_A)
        db.link_playlist_alias(1, REMOVAL_B, db.snapshot_generations())
        assert db.playlist_aliases()['1'] == REMOVAL_B
    if case == 'duplicate-target':
        raw['tracks'].append(raw['tracks'][1])
    raw.update({'foreign': {'owner_id': 9}, 'unknown-owner': {'owner_id': None}, 'missing-id': {'provider_id': None},
                'partial': {'partial': True}}.get(case, {}), source=source)
    db.save_crate(raw)
    before = rows(), db.load_crate(source)
    if case in ('no-capability', 'invalid-capability', 'no-permissions'):
        removal_peer.update(**{'no-capability': {'playlistRemove': None}, 'invalid-capability': {'playlistRemove': 1},
                               'no-permissions': {'permissions': False}}[case])
    seen = []

    def get(startup, url, request):
        assert not startup
        path = url.removeprefix(soundcloud.API_ROOT)
        seen.append(path)
        fields = {'partial-server': {'next_href': 'https://fixture.invalid/unread'}, 'foreign-server': {'user_id': 8},
                  'destination': {'permalink_url': REMOVAL_B}, 'server-duplicate': {'members': (3, 1, 2, 1)},
                  'server-missing': {'members': (3, 2)},
                  'wrong-me': {'account': {'id': 8, 'permalink_url': PROFILE}},
                  'wrong-track': {'track_fields': {'permalink_url': f'{PROFILE}/wrong-track'}}}.get(case, {})
        assert fields, 'local refusal should precede API reads'
        return removal_api(path, request, **fields)

    with start(get, enabled=False) as (backend, wait, _, emitted):
        backend.submit('load', {'source': source})
        view = wait('view')
        if case in ('unknown-owner', 'missing-id'):
            assert next(item for item in backend.saved_playlists if item['source'] == source)['verifyOwner']
        selection = {'stale-view': {'generation': view['generation'] - 1}, 'no-selection': {'keys': []},
                     'multiple-selection': {'keys': ['1', '2']}, 'overlay-only': {'keys': ['98']}}.get(case, {})
        with pytest.raises(Cancelled if case == 'stale-view' else ValueError):
            begin_removal(backend, removal_peer, view, **selection).result(5)
        expected_reads = {'wrong-me': ['/me'], 'wrong-track': ['/me', '/tracks']}
        for server_case in ('server-duplicate', 'server-missing', 'partial-server', 'foreign-server', 'destination'):
            expected_reads[server_case] = ['/me', '/tracks', '/playlists/1']
        assert seen == expected_reads.get(case, [])
        assert (rows(), db.load_crate(source)) == before
        assert not removal_peer.sessions and not removal_peer.socket.poll(0)
        assert [kind for kind, _ in emitted if kind in ('question', 'view', 'message')] == ['view']


@pytest.mark.parametrize('expected_last', [True, False])
def test_removal_rejects_conflicting_track_rows_before_consent(removal_library, removal_peer, expected_last):
    old = removal_library.rows()
    expected = dict(id=1, title='Verified track', permalink_url=REMOVAL_ARGS['track'])
    other = dict(expected, permalink_url=f'{PROFILE}/another-track')
    payload = [other, expected] if expected_last else [expected, other]
    seen = []

    def get(startup, url, request):
        assert not startup
        path = url.removeprefix(soundcloud.API_ROOT)
        seen.append(path)
        if path == '/tracks':
            assert request['params']['ids'] == '1'
            return FakeResponse(payload=payload)
        return removal_api(path, request)

    with removal_library.start(get, enabled=False) as (backend, wait, _, emitted):
        backend.submit('load', {'source': REMOVAL_A})
        with pytest.raises(ValueError, match='could not confirm the selected track'):
            begin_removal(backend, removal_peer, wait('view')).result(5)
        assert seen == ['/me', '/tracks']
        assert removal_library.rows() == old
        assert not removal_peer.sessions and not removal_peer.socket.poll(0)
        assert [kind for kind, _ in emitted if kind in ('question', 'view', 'message')] == ['view']
        # The existing hydration API still projects duplicate replies by ID.
        assert backend.services.client.hydrate_tracks([1])[0].permalink_url == payload[-1]['permalink_url']


@pytest.mark.parametrize('change', ['capability', 'permissions', 'cancel', 'account', 'view'])
def test_removal_refuses_change_processed_while_waiting_to_write(removal_library, removal_peer, monkeypatch, change):
    old = removal_library.rows()
    connection = removal_peer.connection
    waiting, resume = threading.Event(), threading.Event()
    paths = []
    send_nowait = connection._send_nowait

    def observe(data):
        if b'"cmd":"playlist.removeTrack"' in data.tobytes() and not resume.is_set():
            waiting.set()
            raise BlockingIOError()
        return send_nowait(data)

    def get(startup, url, request):
        assert not startup
        path = url.removeprefix(soundcloud.API_ROOT)
        paths.append(path)
        return removal_api(path, request)

    monkeypatch.setattr(connection, '_send_nowait', observe)
    with removal_library.start(get, enabled=False) as (backend, wait, _, emitted):
        backend.submit('load', {'source': REMOVAL_A})
        task = begin_removal(backend, removal_peer, wait('view'))
        question = wait('question')
        try:
            backend.answer(question['id'], {})
            assert waiting.wait(1) and len(removal_peer.sessions) == 1
            if change == 'capability':
                removal_peer.update(playlistRemove=None)
            elif change == 'permissions':
                removal_peer.send({'event': 'permissions', 'granted': False})
                with removal_peer.listener._cond:
                    assert removal_peer.listener._cond.wait_for(lambda: connection.hello['permissions'] is False, 5)
            elif change == 'cancel':
                handle = backend.services.operations.visible
                assert handle is not None
                backend.submit('cancel')
                assert handle.cancel.wait(1)
            elif change == 'account':
                # The writer must not keep the credential lock while waiting.
                lock = auth.credential_guard()
                assert lock.acquire(timeout=0.5)
                try:
                    auth.save_token('FIXTURE-OTHER')
                    auth.save_token('FIXTURE-REMOVAL', 'artist', 7)
                finally:
                    lock.release()
            else:
                backend.submit('load', {'source': REMOVAL_B})
                assert wait('view')['source'] == REMOVAL_B
            assert not removal_peer.socket.poll(0)
        finally:
            resume.set()
        if change in ('cancel', 'account'):
            with pytest.raises(Cancelled):
                task.result(5)
        else:
            with pytest.raises(ValueError, match=UNCERTAIN if change == 'view' else 'browser connection changed'):
                task.result(5)
        assert not removal_peer.socket.poll(0) and not connection._sessions and not connection._pending
        assert removal_library.rows() == old
        assert paths == ['/me', '/tracks', '/playlists/1', '/me', '/playlists/1']
        assert [kind for kind, _ in emitted if kind in ('view', 'message')] == (
            ['view', 'view'] if change == 'view' else ['view'])


def test_removal_write_error_after_admission_is_uncertain_even_with_cancel(removal_library, removal_peer, monkeypatch):
    old = removal_library.rows()
    connection = removal_peer.connection
    with removal_library.start(lambda _, url, request: removal_api(url.removeprefix(soundcloud.API_ROOT), request),
                               enabled=False) as (backend, wait, _, emitted):
        backend.submit('load', {'source': REMOVAL_A})
        task = begin_removal(backend, removal_peer, wait('view'))
        question = wait('question')
        handle = backend.services.operations.visible
        assert handle is not None
        attempted = []

        def fail_write(data):
            attempted.append(json.loads(data[4:].tobytes())['cmd'])
            handle.cancel.set()
            raise OSError('fixture write error')

        monkeypatch.setattr(connection, '_send_nowait', fail_write)
        backend.answer(question['id'], {})
        with pytest.raises(ValueError, match=UNCERTAIN):
            task.result(5)
        assert attempted == ['playlist.removeTrack']
        assert not connection._sessions and not connection._pending
        assert removal_library.rows() == old
        assert [kind for kind, _ in emitted if kind in ('view', 'message')] == ['view']


@pytest.mark.parametrize('change', ['dismiss', 'cancel', 'client', 'token', 'capability', 'restart', 'close', 'view',
                                    'account', 'title', 'members', 'destination'])
def test_removal_revalidates_approval_before_opening_a_session(removal_library, removal_peer, monkeypatch, change):
    old = removal_library.rows()
    requests_seen = []
    changed = threading.Event()

    def get(startup, url, request):
        assert not startup
        path = url.removeprefix(soundcloud.API_ROOT)
        requests_seen.append(path)
        fields = {'account': {'account': {'id': 7, 'permalink_url': 'https://soundcloud.com/changed'}},
                  'title': {'title': 'Different server title'}, 'members': {'members': (3, 2)},
                  'destination': {'permalink_url': REMOVAL_B}}.get(change, {}) if changed.is_set() else {}
        return removal_api(path, request, **fields)

    with removal_library.start(get, enabled=False) as (backend, wait, _, emitted):
        backend.submit('load', {'source': REMOVAL_A})
        view = wait('view')
        future = begin_removal(backend, removal_peer, view)
        question = wait('question')
        assert not removal_peer.sessions and not removal_peer.socket.poll(0)
        if change == 'cancel':
            backend.submit('cancel')
        elif change == 'client':
            backend.services.adopt_login('FIXTURE-REMOVAL')
        elif change == 'token':
            monkeypatch.setenv('SOUNDCLOUD_OAUTH_TOKEN', 'FIXTURE-OTHER')
        elif change == 'capability':
            removal_peer.update(playlistRemove=None)
        elif change == 'restart':
            removal_peer.update(instance='new-instance')
        elif change == 'close':
            removal_peer.connection.close()
        elif change == 'view':
            backend.submit('load', {'source': REMOVAL_B})
            assert wait('view')['source'] == REMOVAL_B
        changed.set()
        if change != 'cancel':
            backend.answer(question['id'], None if change == 'dismiss' else {})
        with pytest.raises(Cancelled if change in ('dismiss', 'cancel', 'client', 'token') else ValueError):
            future.result(5)
        suffix = {'account': ['/me'], **dict.fromkeys(('title', 'members', 'destination'), ['/me', '/playlists/1'])}
        assert requests_seen == ['/me', '/tracks', '/playlists/1', *suffix.get(change, [])]
        assert removal_library.rows() == old and not removal_peer.sessions
        if change != 'close':
            assert not removal_peer.socket.poll(0)
        assert not [kind for kind, _ in emitted if kind == 'message']
        assert [value['source'] for kind, value in emitted if kind == 'view'] == (
            [REMOVAL_A, REMOVAL_B] if change == 'view' else [REMOVAL_A])


@pytest.mark.parametrize('outcome', ['wrong-reply', 'concurrent-change', 'still-listed', 'disconnect', 'timeout',
                                     'cancel', 'cancel-postcheck', 'switch-view'])
def test_dispatched_removal_never_retries_or_commits_without_confirmation(
        removal_library, removal_peer, monkeypatch, outcome):
    db, rows = removal_library.db, removal_library.rows
    old = rows()
    postcheck = threading.Event()
    release = threading.Event()
    paths = []

    def get(startup, url, request):
        assert not startup
        path = url.removeprefix(soundcloud.API_ROOT)
        paths.append(path)
        if path == '/playlists/1' and paths.count(path) == 3:
            postcheck.set()
            if outcome in ('cancel-postcheck', 'switch-view'):
                assert release.wait(5)
            # concurrent-change: another track went too, which is fine; still-listed: the target was not removed.
            return removal_api(path, request, members={'concurrent-change': (3,), 'still-listed': (2, 1, 3)}.get(outcome, (3, 2)))
        return removal_api(path, request)

    with removal_library.start(get, enabled=False) as (backend, wait, _, emitted):
        try:
            backend.submit('load', {'source': REMOVAL_A})
            view = wait('view')
            future = begin_removal(backend, removal_peer, view)
            question = wait('question')
            if outcome == 'timeout':
                ticks = iter((0, 26))
                monkeypatch.setattr(soundcloud_playlists, 'monotonic', lambda: next(ticks))
            backend.answer(question['id'], {})
            rid = removal_request(removal_peer)
            if outcome == 'disconnect':
                removal_peer.socket.close()
            elif outcome == 'cancel':
                backend.submit('cancel')
            elif outcome != 'timeout':
                dest = REMOVAL_B if outcome == 'wrong-reply' else REMOVAL_A
                removal_peer.send(dict(id=rid, ok=True, result={'destination': dest}))
            if outcome in ('cancel', 'timeout'):
                assert removal_peer.receive() == {'cmd': 'cancel', 'args': {'id': rid}}
            if outcome in ('cancel-postcheck', 'switch-view'):
                assert postcheck.wait(5) and rows() == old
                if outcome == 'cancel-postcheck':
                    backend.submit('cancel')
                    # Process cancellation on the backend loop before releasing the HTTP response.
                    async def cancelled():
                        assert backend.services.operations.visible.cancel.is_set()
                    asyncio.run_coroutine_threadsafe(cancelled(), backend.loop).result(5)
                else:
                    backend.submit('load', {'source': REMOVAL_B})
                    assert wait('view')['source'] == REMOVAL_B
                release.set()
            if outcome in ('switch-view', 'concurrent-change'):
                future.result(5)
            else:
                with pytest.raises(ValueError, match=UNCERTAIN):
                    future.result(5)
        finally:
            release.set()
        assert not removal_peer.connection._sessions
        if outcome != 'disconnect':
            assert not removal_peer.socket.poll(0)
        expected_postcheck = outcome in ('concurrent-change', 'still-listed', 'cancel-postcheck', 'switch-view')
        assert paths.count('/playlists/1') == 2 + expected_postcheck
        messages = [value['text'] for kind, value in emitted if kind == 'message']
        views = [value['source'] for kind, value in emitted if kind == 'view']
        if outcome in ('switch-view', 'concurrent-change'):
            assert messages == ['Track removed from SoundCloud']
            assert views == ([REMOVAL_A, REMOVAL_B] if outcome == 'switch-view' else [REMOVAL_A, REMOVAL_A])
            assert [row['id'] for row in db.load_crate(REMOVAL_A)['tracks']] == [3, 2]
            current = rows()
            assert (vars(current) | {'a': old.a, 'overlay_a': old.overlay_a}) == vars(old)
        else:
            assert rows() == old and views == [REMOVAL_A] and not messages


@pytest.mark.parametrize('guard_fails', [True, False])
def test_local_removal_forgets_only_target_markers_and_rolls_back_together(removal_library, guard_fails):
    db, rows = removal_library.db, removal_library.rows
    raw = db.load_crate(REMOVAL_A)
    raw['removed_track_keys'] = ['97', '1']
    db.save_crate(raw)
    old = rows()

    @contextmanager
    def guard():
        def check():
            if guard_fails:
                raise Cancelled()
        yield check

    def commit(generation, alias: str | None = REMOVAL_A):
        return db.remember_collection(dict(raw, tracks=[row for row in raw['tracks'] if row['id'] != 1]),
                                      generation, unchanged=raw, session_guard=guard, forget_keys=['1'],
                                      expected_alias=alias)

    assert commit('stale-generation') is None and rows() == old
    assert commit('initial', alias=None) is None and rows() == old
    if guard_fails:
        with pytest.raises(Cancelled):
            commit('initial')
        assert rows() == old
    else:
        assert commit('initial') is not None
        updated = db.load_crate(REMOVAL_A)
        assert updated['removed_track_keys'] == ['97'] and updated['new_track_keys'] == ['2', '98']
        assert rows().overlay_a == [row for row in old.overlay_a if row[2] != '1']



def test_page_hint_pulls_only_that_saved_set_once_and_keeps_local_edits(library, monkeypatch):
    db, seed, start = library
    seed(SOURCES[0], 1)
    other = seed(SOURCES[1], 2)
    assert db.set_removed_tracks(SOURCES[0], db.crate_generation(SOURCES[0]), ['2'], True) is not None
    monkeypatch.setattr(desktop, 'CHANGED_QUIET', 0.05)
    calls = []

    def get(startup, url, request):
        assert startup  # the startup pass's own single-attempt client
        calls.append(url)
        if url.endswith('/tracks'):
            return metadata(request['params']['ids'])
        assert request['params']['url'] == SOURCES[0]
        return playlist(1, (1, 2, 3))

    with start(get, enabled=False) as (backend, _, settle, emitted):
        for url in (SOURCES[0], SOURCES[0], SOURCES[0], 'https://soundcloud.com/other/sets/unsaved'):
            backend.submit('playlist_changed', {'url': url})
        settle()
        saved = db.load_crate(SOURCES[0])
        assert [item['id'] for item in saved['tracks']] == [1, 2, 3]  # added on SoundCloud
        assert saved['removed_track_keys'] == ['2']  # removed here, and still removed here
        assert len([url for url in calls if not url.endswith('/tracks')]) == 1  # three hints, one pull
        assert db.load_crate(SOURCES[1]) == other
        assert [kind for kind, _ in emitted].count('sidebar') == 2


def test_page_hint_after_the_startup_pass_pulls(library, monkeypatch):
    db, seed, start = library
    seed(SOURCES[0], 1)
    calls = []

    def get(startup, url, request):
        calls.append(url)
        if url.endswith('/tracks'):
            return metadata(request['params']['ids'])
        return playlist(1, (1, 2, 3) if len(calls) > 1 else (1, 2))

    monkeypatch.setattr(desktop, 'CHANGED_QUIET', 0.05)
    with start(get) as (backend, _, settle, _):
        settle()  # the startup pass ran and is over
        assert backend.refresh_claimed is None and len(calls) == 1
        backend.submit('playlist_changed', {'url': SOURCES[0]})
        settle()
        assert [item['id'] for item in db.load_crate(SOURCES[0])['tracks']] == [1, 2, 3]


def test_a_waiting_page_hint_never_holds_up_close(library, monkeypatch):
    _, seed, start = library
    seed(SOURCES[0], 1)
    monkeypatch.setattr(desktop, 'CHANGED_QUIET', 60)
    with start(lambda *args: playlist(1)) as (backend, _, settle, _):
        settle()
        backend.submit('playlist_changed', {'url': SOURCES[0]})
        started = desktop.monotonic()
    assert desktop.monotonic() - started < 5  # the context manager closed and joined the backend thread


def pending_api(paths, before=(4, 3, 1, 2), after=(4, 3, 2)):
    """SoundCloud for a pushed removal: track 4 was added there meanwhile, which must not block it."""
    def get(startup, url, request):
        path = url.removeprefix(soundcloud.API_ROOT)
        if startup:  # Sync's pull, through the startup pass's read-only client
            if path == '/tracks':
                return metadata(request['params']['ids'])
            assert path == '/resolve' and request['params']['url'] == REMOVAL_A
            return playlist(1, before, permalink_url=REMOVAL_A)
        paths.append(path)
        if path == '/playlists/1':
            return removal_api(path, request, members=after if paths.count(path) > 2 else before)
        return removal_api(path, request)
    return get


@pytest.mark.parametrize('mode', ['auto', 'ask-remove', 'ask-keep', 'off', 'no-browser'])
def test_local_remove_follows_the_sync_setting_to_soundcloud(removal_library, removal_peer, mode):
    db, start = removal_library.db, removal_library.start
    paths = []
    with start(pending_api(paths), enabled=False) as (backend, wait, settle, emitted):
        backend.services.config.playlist_sync = mode.split('-')[0] if mode != 'no-browser' else 'auto'
        backend.services.browser_link = None if mode == 'no-browser' else removal_peer.listener
        backend.submit('load', {'source': REMOVAL_A})
        view = wait('view')
        backend.submit('remove', {'generation': view['generation'], 'keys': ['1']})
        question = wait('question')
        offer = {f['name']: f['value'] for f in question['fields']}
        assert offer == {'auto': {'soundcloud': 'Also removed on SoundCloud'},
                         'ask': {'soundcloud': 'remove'}, 'off': {},
                         'no': {'soundcloud': desktop.SOUNDCLOUD_REMOVAL_MANUAL}}[mode.split('-')[0]]
        backend.answer(question['id'], {'ask-keep': {'soundcloud': 'keep'}, 'ask-remove': {'soundcloud': 'remove'}}.get(mode, {}))
        if mode in ('auto', 'ask-remove'):
            rid = removal_request(removal_peer)
            removal_peer.send(dict(id=rid, ok=True, result={'destination': REMOVAL_A}))
            assert wait('message') == {'text': 'Removed from SoundCloud: {0}', 'args': [1]}
        settle()
        saved = db.load_crate(REMOVAL_A)
        if mode in ('auto', 'ask-remove'):
            assert paths == ['/me', '/tracks', '/playlists/1', '/me', '/playlists/1', '/playlists/1']
            assert [row['id'] for row in saved['tracks']] == [3, 2] and saved['removed_track_keys'] == ['97']
        else:
            assert not paths and not removal_peer.socket.poll(0)
            assert [row['id'] for row in saved['tracks']] == [3, 1, 2] and saved['removed_track_keys'] == ['97', '1']
            assert soundcloud_playlists.pending_sync(db, REMOVAL_A)[1][0].id == 1  # offered again by Sync
        assert 'error' not in {kind for kind, _ in emitted}


def test_sync_dialog_lists_both_sides_and_pushes_only_the_ticked_one(removal_library, removal_peer):
    db, start = removal_library.db, removal_library.start
    db.set_removed_tracks(REMOVAL_A, db.crate_generation(REMOVAL_A), ['1'], True)
    paths = []
    with start(pending_api(paths), enabled=False) as (backend, wait, settle, emitted):
        backend.services.browser_link = removal_peer.listener
        settle()
        backend.submit('sync_soundcloud', {'source': REMOVAL_A})
        question = wait('question')
        fields = {f['name']: f for f in question['fields']}
        # 98 was added here and is not on SoundCloud; 97 was added and removed here; 1 was removed here.
        assert fields['adds_count']['args'] == [1] and fields['adds_list']['value'] == 'Cached 98'
        assert fields['removes_count']['args'] == [1] and fields['removes_list']['value'] == 'Cached 1'
        assert fields['adds']['value'] == 'add' and fields['removes']['value'] == 'keep'  # removal is opt-in
        backend.answer(question['id'], {'adds': 'keep', 'removes': 'remove'})
        rid = removal_request(removal_peer)
        removal_peer.send(dict(id=rid, ok=True, result={'destination': REMOVAL_A}))
        assert wait('message') == {'text': 'Removed from SoundCloud: {0}', 'args': [1]}
        settle()
        adds, removes = soundcloud_playlists.pending_sync(db, REMOVAL_A)
        assert [t.id for t in adds] == [98] and removes == []
        assert 'error' not in {kind for kind, _ in emitted}


def test_owned_private_share_link_removes_through_its_plain_permalink(removal_library, removal_peer):
    db, start = removal_library.db, removal_library.start
    private = REMOVAL_A + '/s-FIXTURE'
    raw = db.load_crate(REMOVAL_A)
    db.delete_crate(REMOVAL_A)
    db.save_crate(dict(raw, source=private))
    db.link_playlist_alias(1, private, db.snapshot_generations())
    paths = []
    with start(pending_api(paths, before=REMOVAL_MEMBERS, after=(3, 2)), enabled=False) as (backend, wait, _, emitted):
        backend.submit('load', {'source': private})
        view = wait('view')
        assert next(item for item in backend.saved_playlists if item['source'] == private)['owned']
        future = begin_removal(backend, removal_peer, view)
        backend.answer(wait('question')['id'], {})
        rid = removal_request(removal_peer)  # destination is the plain permalink, never the share token
        removal_peer.send(dict(id=rid, ok=True, result={'destination': REMOVAL_A}))
        future.result(5)
        assert [row['id'] for row in db.load_crate(private)['tracks']] == [3, 2]
        assert 'error' not in {kind for kind, _ in emitted}


def test_confirmed_removal_settles_only_its_track_and_keeps_another_pending_addition(removal_library, removal_peer):
    """B (2) is in the last server list and was also added here; SoundCloud dropped it meanwhile. The commit of the
    removal of A (1) is not a fresh full read, so B's addition must stay owed, also after the next refresh."""
    db, start, rows = removal_library.db, removal_library.start, removal_library.rows
    assert db.save_local_playlist(REMOVAL_A, None, [track(2)], preserve_duplicates=True) == (1, 0)
    paths, pulls = [], []
    api = pending_api(paths, before=REMOVAL_MEMBERS, after=(3,))

    def get(startup, url, request):
        if not startup:
            return api(startup, url, request)
        pulls.append(request['params']['url'])  # the next refresh, with the startup pass's read-only client
        return playlist(1, (3,), permalink_url=REMOVAL_A)

    def state():
        raw = db.load_crate(REMOVAL_A)
        return ([row['id'] for row in raw['tracks']], raw['removed_track_keys'], raw['new_track_keys'],
                [row[2] for row in rows().overlay_a], [t.id for t in soundcloud_playlists.pending_sync(db, REMOVAL_A)[0]])

    with start(get, enabled=False) as (backend, wait, _, emitted):
        backend.submit('load', {'source': REMOVAL_A})
        future = begin_removal(backend, removal_peer, wait('view'))
        backend.answer(wait('question')['id'], {})
        rid = removal_request(removal_peer)
        removal_peer.send(dict(id=rid, ok=True, result={'destination': REMOVAL_A}))
        future.result(5)
        # A's markers are gone; B is still in the stored list, so it is not owed yet, but its addition is kept.
        assert state() == ([3, 2], ['97'], ['2', '98'], ['97', '98', '2'], [98])
        asyncio.run_coroutine_threadsafe(backend.pull_saved_set(REMOVAL_A), backend.loop).result(5)
        assert pulls == [REMOVAL_A]
        assert state() == ([3], ['97'], ['2', '98'], ['97', '98', '2'], [98, 2])
        assert 'error' not in {kind for kind, _ in emitted}


@pytest.fixture
def owned_set(library):
    """One saved set owned by the signed-in account; nothing is owed in its cached copy."""
    db, seed, start = library
    auth.save_token('FIXTURE-SYNC', 'artist', 7)
    seed(SOURCES[0], 1)
    db.link_playlist_alias(1, SOURCES[0], db.snapshot_generations())
    return db, seed, start


def sync(backend, source=SOURCES[0]):
    return asyncio.run_coroutine_threadsafe(backend.action_sync_soundcloud({'source': source}), backend.loop)


def test_sync_during_the_startup_read_reports_not_checked(owned_set):
    db, _, start = owned_set
    entered, release = threading.Event(), threading.Event()

    def get(startup, url, request):
        entered.set()
        assert release.wait(5)
        return playlist(1)

    with start(get) as (backend, _, settle, emitted):
        try:
            assert entered.wait(5)
            with pytest.raises(ValueError, match='SoundCloud playlist operation in progress'):
                sync(backend).result(5)
        finally:
            release.set()
        settle()
    assert not {kind for kind, _ in emitted} & {'question', 'message'}


def test_sync_after_an_api_error_reports_not_checked_and_keeps_the_copy(owned_set):
    db, _, start = owned_set
    before = db.load_crate(SOURCES[0])
    with start(lambda *_: FakeResponse(500), enabled=False) as (backend, _, _, emitted):
        with pytest.raises(ValueError, match='SoundCloud could not confirm all playlist members'):
            sync(backend).result(5)
        assert db.load_crate(SOURCES[0]) == before
    assert not {kind for kind, _ in emitted} & {'question', 'message'}


def test_sync_derives_its_dialog_from_a_confirmed_empty_playlist(owned_set):
    db, _, start = owned_set
    db.save_local_playlist(SOURCES[0], None, [track(98)])
    assert db.set_removed_tracks(SOURCES[0], db.crate_generation(SOURCES[0]), ['1'], True)
    with start(lambda *_: playlist(1, ()), enabled=False) as (backend, wait, _, emitted):
        future = sync(backend)
        question = wait('question')
        fields = {f['name']: f for f in question['fields']}
        # SoundCloud holds nothing: 98 is owed there, and 1 is removed on both sides, so nothing is to remove.
        assert fields['adds_count']['args'] == [1] and fields['adds_list']['value'] == 'Cached 98'
        assert 'removes_count' not in fields
        backend.answer(question['id'], {'adds': 'keep'})
        future.result(5)
        saved = db.load_crate(SOURCES[0])
        assert saved['tracks'] == [] and saved['removed_track_keys'] == []
    assert 'error' not in {kind for kind, _ in emitted}


@pytest.mark.parametrize('private', [False, True])
def test_sync_reports_a_match_only_after_a_confirmed_unchanged_read(owned_set, private):
    db, seed, start = owned_set
    source = SOURCES[0]
    if private:
        db.delete_crate(source)
        source += '/s-FIXTURE'
        seed(source, 1)
    reads = []

    def get(startup, url, request):
        assert startup and url == f'{soundcloud.API_ROOT}/resolve'
        reads.append(request['params']['url'])
        return playlist(1, permalink_url=SOURCES[0])

    with start(get, enabled=False) as (backend, wait, _, emitted):
        assert sync(backend, source).result(5) is None
        assert wait('message') == {'text': 'This playlist already matches SoundCloud'}
    assert reads == [source]
    assert 'error' not in {kind for kind, _ in emitted}


def until(condition, timeout=5):
    deadline = desktop.time.monotonic() + timeout
    while not condition():
        assert desktop.time.monotonic() < deadline, 'condition not reached'
        desktop.time.sleep(.01)


def set_reader(seen):
    def get(startup, url, request):
        assert startup
        seen.append(source := request['params']['url'])
        return playlist(SOURCES.index(source) + 1)
    return get


def test_waiting_page_hints_hold_no_worker_thread(library, monkeypatch):
    _, seed, start = library
    for i, source in enumerate(SOURCES[:3], 1):
        seed(source, i)
    monkeypatch.setattr(desktop, 'CHANGED_QUIET', 60)
    with start(set_reader([]), enabled=False) as (backend, _, settle, _):
        settle()
        calls = []
        io = backend.io

        async def observe(function, *args, **kwargs):
            calls.append(function)
            return await io(function, *args, **kwargs)

        monkeypatch.setattr(backend, 'io', observe)
        for source in SOURCES[:3]:
            backend.submit('playlist_changed', {'url': source})
        until(lambda: backend.changed_due == dict.fromkeys(SOURCES[:3]))
        assert backend.refresh_cancel.wait not in calls  # each waiting hint used to occupy a pool thread


def test_page_hint_entries_expire_and_unsaved_sets_are_never_read(library, monkeypatch):
    _, seed, start = library
    seed(SOURCES[0], 1)
    monkeypatch.setattr(desktop, 'CHANGED_QUIET', 0.01)
    monkeypatch.setattr(desktop, 'CHANGED_GAP', 0.05)
    reads = []
    with start(set_reader(reads), enabled=False) as (backend, _, settle, _):
        for source in SOURCES[:3]:
            backend.submit('playlist_changed', {'url': source})
        settle()
        until(lambda: not backend.changed_due)
    assert reads == [SOURCES[0]]


def test_a_pull_queued_behind_a_429_waits_out_the_new_pause(library, monkeypatch):
    _, seed, start = library
    seed(SOURCES[0], 1)
    seed(SOURCES[1], 2)
    entered, release = threading.Event(), threading.Event()
    lock_events = queue.Queue()
    reads = []
    now = 0.

    class ObservedLock(asyncio.Lock):
        async def acquire(self):
            lock_events.put('acquire')
            return await super().acquire()

        def release(self):
            lock_events.put('release')
            super().release()

    def get(startup, url, request):
        source = request['params']['url']
        reads.append((source, now))
        if source == SOURCES[0]:
            entered.set()
            assert release.wait(5)
            return FakeResponse(429, headers={'Retry-After': '7'})
        return playlist(2)

    def next_lock_event():
        return lock_events.get(timeout=5)

    monkeypatch.setattr(desktop, 'monotonic', lambda: now)
    with start(get, enabled=False) as (backend, _, settle, _):
        settle()
        backend.refresh_lock = ObservedLock()
        try:
            first = asyncio.run_coroutine_threadsafe(backend.pull_saved_set(SOURCES[0]), backend.loop)
            assert next_lock_event() == 'acquire' and entered.wait(5)
            second = asyncio.run_coroutine_threadsafe(backend.pull_saved_set(SOURCES[1]), backend.loop)
            assert next_lock_event() == 'acquire'  # queued behind the read in flight
        finally:
            release.set()
        assert first.result(5) is False
        assert [next_lock_event(), next_lock_event()] == ['release', 'release']
        assert reads == [(SOURCES[0], 0)]  # the second read gave the lock back without a request
        assert backend.refresh_deadline == 7 and not second.done()
        now = 7.
        assert second.result(5) is True
        assert reads == [(SOURCES[0], 0), (SOURCES[1], 7)]


def test_sync_of_a_duplicate_record_never_borrows_the_canonical_read(owned_set):
    db, seed, start = owned_set
    duplicate = seed(f'{PROFILE}/sets/duplicate', 1, alias=False)['source']  # same SoundCloud ID, not the alias
    reads = []

    def get(startup, url, request):
        reads.append(request['params']['url'])
        return playlist(1, permalink_url=SOURCES[0])

    with start(get, enabled=False) as (backend, _, _, emitted):
        assert next(item for item in backend.saved_playlists if item['source'] == duplicate)['owned']
        with pytest.raises(ValueError, match='SoundCloud could not confirm all playlist members'):
            sync(backend, duplicate).result(5)
    assert reads == [SOURCES[0]]  # only the canonical record was read and refreshed
    assert not {kind for kind, _ in emitted} & {'question', 'message'}
