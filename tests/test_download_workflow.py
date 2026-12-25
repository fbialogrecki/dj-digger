"""Download orchestration without widgets, using real pools and settlement."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from dj_digger.gate_models import GateProfileRequired
from dj_digger.models import Track
from dj_digger.services.downloads import DownloadRequest, DownloadWorkflow
from dj_digger.services.runtime import ApplicationServices
from dj_digger.soundcloud_errors import SoundCloudLoginRequired
from dj_digger.state import TrackState


def tracks():
    return [
        Track(
            id=i,
            title=str(i),
            permalink_url=f"https://soundcloud.com/a/{i}",
            downloadable=True,
            has_downloads_left=True,
        )
        for i in (1, 2)
    ]


def run_batch(services, directory, client, items, *, emit=lambda event: None, report=False, crate="",
              agreed=True, **options):
    """One whole batch under its own operation, which is returned finished."""

    services.config.gates_agreed = agreed
    handle = services.operations.start("Downloading")
    try:
        DownloadWorkflow(
            services.downloads, DownloadRequest(crate, "gen", directory, 20), handle, client=client,
            config=services.config, emit=emit,
            progress=handle.report if report else None, **options,
        ).run_batch(items)
    finally:
        services.operations.finish(handle)
    return handle


def test_missing_settings_and_sign_in_fail_with_their_own_group_and_repeat_nothing(tmp_path):
    calls, events = Counter(), []
    state = TrackState(tmp_path / "library.db")
    with ApplicationServices(state=state) as services:

        class Client:
            def download_track(self, track, directory, **kwargs):
                calls[track.key] += 1
                raise GateProfileRequired("name and email") if track.id == 2 else SoundCloudLoginRequired("sign in")

        handle = run_batch(services, tmp_path, Client, [(track, None) for track in tracks()], emit=events.append)
        assert calls == {"1": 1, "2": 1}
        assert all(event.operation_id == handle.id for event in events)
        assert {event.key: event.group for event in events if event.kind == "failed"} == {"1": "login", "2": "profile"}


def test_a_file_a_store_gives_away_is_no_gate_and_can_be_any_playlists_track(tmp_path):
    page, events = "https://bandcamp.com/download?fsig=0a&id=7", []
    given = Track(id=None, title="Free", permalink_url="", provider="spotify", provider_track_id="0123456789abcdefghijAB")

    class Client:
        def download_track(self, track, directory, *, gate_url, **kwargs):
            assert gate_url == page
            path = directory / "free.aiff"
            path.write_bytes(b"audio")
            return path

    with ApplicationServices(state=TrackState(tmp_path / "library.db")) as services:
        run_batch(services, tmp_path, Client, [(given, page), (tracks()[0], page)], emit=events.append, agreed=False)
        assert sorted(event.key for event in events if event.kind == "downloaded") == sorted((given.key, "1"))
        assert services.state.get(given.key) == "got"


def test_no_gate_is_opened_before_the_person_agreed_to_what_gates_get(tmp_path, monkeypatch):
    """The last line of defence behind the desktop's one question: a gate link and no agreement sends nothing."""
    called, events = [], []

    class Client:
        def download_track(self, track, directory, **kwargs):
            called.append(track.key)
            path = directory / f"{track.id}.wav"
            path.write_bytes(b"audio")
            return path

    one, two = tracks()
    with ApplicationServices(state=TrackState(tmp_path / "library.db")) as services:
        monkeypatch.setattr(services.downloads, "finish_gates", lambda *a, **k: called.append("browser"))
        run_batch(services, tmp_path, Client, [(one, "https://hypeddit.com/a/one"), (two, None)],
                  emit=events.append, agreed=False)
    assert called == ["2"]  # SoundCloud's own free download is no gate
    assert [(e.key, e.group) for e in events if e.kind == "failed"] == [("1", "agreement")]


def test_a_gate_behind_a_link_hub_needs_the_agreement_too(tmp_path, monkeypatch):
    from dj_digger.services import downloads

    def expand(tracks, **options):
        tracks[0].purchase_url = "https://hypeddit.com/a/one"
        return 1

    one, _two = tracks()
    one.purchase_url = "https://linktr.ee/artist"
    called, events = [], []

    class Client:
        def download_track(self, track, directory, **kwargs):
            called.append(track.key)

    monkeypatch.setattr(downloads.collection, "expand_link_hubs", expand)
    with ApplicationServices(state=TrackState(tmp_path / "library.db")) as services:
        run_batch(services, tmp_path, Client, [(one, None)], emit=events.append, crate="crate", agreed=False)
    assert not called and [(e.key, e.group) for e in events if e.kind == "failed"] == [("1", "agreement")]


def test_a_changed_gate_goes_to_the_browser_and_a_switched_off_follow_only_with_the_person_there():
    from dj_digger.gate_models import GateProtocolChanged, GateRejected, GateSocialActionsDisabled
    from dj_digger.services.downloads import _BatchProgress

    def verdict(error, attended):
        return _BatchProgress(total=1).record(tracks()[0], "https://hypeddit.com/artist/track", "failed",
                                              error("stopped"), False, attended=attended)

    assert [verdict(GateProtocolChanged, there) for there in (False, True)] == ["waiting", "waiting"]
    assert [verdict(GateSocialActionsDisabled, there) for there in (False, True)] == ["failed", "waiting"]
    assert [verdict(GateRejected, there) for there in (False, True)] == ["failed", "failed"]

def test_cancelled_pool_keeps_its_slot_and_resources_until_every_file_settles(tmp_path):
    entered, release = Event(), Event()
    state = TrackState(tmp_path / "library.db")
    services = ApplicationServices(state=state)
    handle = services.operations.start("Downloading")
    events = []

    class Client:
        def download_track(self, track, directory, **kwargs):
            entered.set()
            assert release.wait(3)
            # Publication has happened when cancellation arrives; persist it.
            path = directory / f"{track.id}.wav"
            path.write_bytes(b"audio")
            return path

    workflow = DownloadWorkflow(
        services.downloads,
        DownloadRequest("", "initial", tmp_path, 20),
        handle,
        client=Client,
        config=services.config,
        emit=events.append,
    )

    def run():
        with services.worker():
            try:
                workflow.run_batch([(tracks()[0], None)])
            finally:
                services.operations.finish(handle)

    try:
        with ThreadPoolExecutor(max_workers=1) as worker:
            task = worker.submit(run)
            try:
                assert entered.wait(2)
                services.operations.cancel(handle)
                assert services.operations.active() is handle
                assert not task.done()
                assert not state.db._closed
            finally:
                release.set()
            task.result()
        assert services.operations.active() is None
        assert state.local_file("1") == str(tmp_path / "1.wav")
        assert sum(event.kind == "downloaded" for event in events) == 1
    finally:
        release.set()
        services.stop()


def test_cancelled_http_and_browser_items_are_terminal_cancellations(tmp_path, monkeypatch):
    from dj_digger.gate_models import GateManualActionRequired
    from dj_digger.models import Cancelled
    from dj_digger.services.downloads import FileBatchResult

    for browser in (False, True):
        events = []
        with ApplicationServices(state=TrackState(tmp_path / 'library.db')) as services:
            class Client:
                def download_track(self, track, *args, **kwargs):
                    if browser:
                        raise GateManualActionRequired('manual')
                    raise Cancelled()

            monkeypatch.setattr(services.downloads, 'finish_gates', lambda *a, **k: FileBatchResult(cancelled=True))
            url = 'https://hypeddit.com/test/track' if browser else None
            run_batch(services, tmp_path, Client, [(track, url) for track in tracks()], emit=events.append)
            assert {event.key for event in events if event.kind == 'cancelled'} == {'1', '2'}
            summary = [event.summary for event in events if event.kind == 'summary'][-1]
            assert summary.cancelled == 2
            assert summary.failed == summary.completed == 0


def test_workflow_reports_published_but_unrecorded_path_without_retransfer(tmp_path, monkeypatch):
    events, calls = [], []
    with ApplicationServices(state=TrackState(tmp_path / 'library.db')) as services:
        def reject(*args):
            raise OSError('database busy')
        monkeypatch.setattr(services.state, 'set_local_file', reject)

        class Client:
            def download_track(self, track, directory, **kwargs):
                calls.append(track.key)
                path = directory / 'finished.wav'
                path.write_bytes(b'audio')
                return path

        run_batch(services, tmp_path, Client, [(tracks()[0], None)], emit=events.append)
        result = next(event for event in events if event.kind == 'unrecorded')
        assert result.path.read_bytes() == b'audio'
        assert calls == ['1']


def test_browser_gate_rows_go_to_the_browser_pass_and_other_gates_fail_at_once():
    from dj_digger.gate_models import GateAuthenticationRequired, GateGone
    from dj_digger.gates.providers import GATE_GONE
    from dj_digger.services.downloads import _BatchProgress

    one, two, three, four, five = (
        Track(id=i, title=str(i), permalink_url=f"https://soundcloud.com/a/{i}") for i in (1, 2, 3, 4, 5)
    )
    progress = _BatchProgress(total=5)
    live = GateAuthenticationRequired("the gate needs a provider sign-in")

    def record(track, url, error):
        return progress.record(track, url, "failed", error, False)
    assert record(one, "https://hypeddit.com/track/abc", live) == "waiting"
    assert record(two, "https://theartistunion.com/tracks/5832b2", GateGone(GATE_GONE)) == "failed"
    assert record(three, "https://gaterush.me/9w9HQB", live) == "waiting"
    assert record(four, "https://droploud.com/track/678f3aa8-8167-4b63-90a3-111f3a27fd8d", live) == "waiting"
    assert record(five, "https://wump.io/x", live) == "failed"  # no browser driver for it
    assert [track.key for track, _url in progress.browser_items] == ["1", "3", "4"]
    assert progress.failed == 2 and progress.failure_groups == {"gone": 1, "auth": 1}


def test_a_gate_batch_logs_start_outcome_and_end_without_secrets(tmp_path, monkeypatch, caplog):
    import logging

    from dj_digger.gate_models import GateBrowserLost, GateManualActionRequired
    from dj_digger.services.downloads import FileBatchResult, FileResult

    gate = 'https://hypeddit.com/test/track?email=me%40example.com&token=s3cret'
    with ApplicationServices(state=TrackState(tmp_path / 'library.db')) as services:
        class Client:
            def download_track(self, track, *args, **kwargs):
                raise GateManualActionRequired('manual')

        def finish(items, *args, **kwargs):
            return FileBatchResult(completed=(FileResult('1', tmp_path / '1.wav', True),),
                                   failures=(('2', GateBrowserLost('browser extension restarted')),))

        monkeypatch.setattr(services.downloads, 'finish_gates', finish)
        with caplog.at_level(logging.INFO, logger='dj_digger'):
            handle = run_batch(services, tmp_path, Client, [(track, gate) for track in tracks()], report=True)
        assert (handle.done, handle.total, handle.unit) == (2, 2, 'gates')

    text = caplog.text
    assert 'Download batch started: 2 tracks' in text and 'Browser gate batch started: 2 gates' in text
    assert 'Download hypeddit.com 1: downloaded in the browser' in text
    failed = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert any('hypeddit.com 2: failed in the browser [browser]' in r.getMessage() for r in failed)
    assert 'Download batch ended: 1 downloaded, 1 failed' in text
    boundaries = [r.getMessage() for r in caplog.records if 'batch started:' in r.getMessage()
                  or 'batch ended:' in r.getMessage()]
    assert len(boundaries) == 4 and all(f'op={handle.id[:8]}' in line for line in boundaries)
    assert all('elapsed=' in line for line in boundaries if 'batch ended:' in line)
    assert 'example.com' not in text and 's3cret' not in text and 'email=' not in text


def test_a_failed_gate_logs_the_step_that_stopped_it_but_no_foreign_error_text(tmp_path, monkeypatch, caplog):
    """The owner's log of four refused Hypeddit gates said only type=GateManualActionRequired."""
    import logging

    from dj_digger.gate_models import (
        GateDownloadError,
        GateManualActionRequired,
        GateProtocolChanged,
    )
    from dj_digger.services.downloads import FileBatchResult

    gate = 'https://hypeddit.com/test/track?email=me%40example.com'
    with ApplicationServices(state=TrackState(tmp_path / 'library.db')) as services:
        class Client:
            def download_track(self, track, *args, **kwargs):
                raise GateProtocolChanged('Hypeddit changed its download')

        def finish(items, *args, **kwargs):
            return FileBatchResult(failures=(
                ('1', GateManualActionRequired('Spotify wants you to sign in; open the gate in the browser')),
                ('2', GateDownloadError(r'[Errno 13] Permission denied: C:\Users\someone\Music\2.wav')),
            ))

        monkeypatch.setattr(services.downloads, 'finish_gates', finish)
        with caplog.at_level(logging.INFO, logger='dj_digger'):
            run_batch(services, tmp_path, Client, [(track, gate) for track in tracks()])

    failed = {r.getMessage().split(':')[0]: r.getMessage() for r in caplog.records if r.levelno == logging.WARNING}
    assert failed['Download hypeddit.com 1'].endswith(
        '[manual] type=GateManualActionRequired reason=Spotify wants you to sign in; open the gate in the browser'
        ' after=Hypeddit changed its download')
    assert failed['Download hypeddit.com 2'].endswith('[download] type=GateDownloadError')
    assert 'someone' not in caplog.text and 'example.com' not in caplog.text


def test_acquisition_distinguishes_resolved_hub_gone_and_possible_write(tmp_path, monkeypatch):
    from dj_digger.gate_models import GateGone, mark_gate_write
    from dj_digger.services import downloads

    events, called = [], []
    known_gate = "https://hypeddit.com/track/artist-track"
    unknown_hub = "https://unknown.example/wrapper"
    store = "https://artist.bandcamp.com/track/track"
    items = []
    for i, url in enumerate((unknown_hub, known_gate, known_gate, unknown_hub), 1):
        items.append((Track(id=i, title=str(i), permalink_url=f"https://soundcloud.com/a/{i}",
                            purchase_url=url), url))

    def expand(tracks, **options):
        track, = tracks
        if track.key != "1":
            return 0
        track.purchase_url = store
        return 1

    class Client:
        def download_track(self, track, directory, **kwargs):
            called.append(track.key)
            if track.key == "3":
                mark_gate_write()
            raise GateGone("the gate page no longer exists")

    with ApplicationServices(state=TrackState(tmp_path / "library.db")) as services:
        monkeypatch.setattr(downloads.collection, "expand_link_hubs", expand)
        run_batch(services, tmp_path, Client, items, emit=events.append, crate="crate")

    outcomes = {e.key: (e.kind, e.group) for e in events if e.kind in {"failed", "no_download", "waiting"}}
    assert outcomes == {
        "1": ("no_download", ""),
        "2": ("failed", "gone"),
        "3": ("failed", "gate_effect_unknown"),
        "4": ("failed", "protocol"),
    }
    assert sorted(called) == ["2", "3", "4"]


def test_combined_browser_limit_marks_only_unsubmitted_rows_not_started(tmp_path, monkeypatch):
    from dj_digger.gate_models import GateCaptchaRequired, mark_gate_write
    from dj_digger.services import downloads

    events = []
    gate = "https://hypeddit.com/artist/track"
    items = [(track, gate) for track in tracks()]

    with ApplicationServices(state=TrackState(tmp_path / "library.db")) as services:
        class Client:
            def download_track(self, track, *args, **kwargs):
                if track.key == "2":
                    mark_gate_write()
                raise GateCaptchaRequired("CAPTCHA")

        monkeypatch.setattr(downloads, "BROWSER_BATCH_MAX", 0)
        run_batch(services, tmp_path, Client, items, emit=events.append)

    assert {(e.key, e.kind, e.group) for e in events if e.kind in {"not_started", "failed", "waiting"}} == {
        ("1", "not_started", ""),
        ("2", "failed", "gate_effect_unknown"),
    }


@pytest.mark.parametrize("reply", [{}, [], {"status": "unknown"}, {"status": None}, {"status": []}])
def test_ambiguous_email_check_stops_without_retry_or_browser(tmp_path, monkeypatch, reply):
    from unittest.mock import Mock

    from test_gates import _name_gate_session, _named

    from dj_digger.gates.providers import resolve_hypeddit_download_url
    from dj_digger.services.downloads import FileBatchResult

    url = "https://hypeddit.com/fixture/name"
    session = _name_gate_session(verification=reply)

    class Client:
        def download_track(self, *args, **kwargs):
            resolve_hypeddit_download_url(url, session, config=_named())

    events = []
    browser = Mock(return_value=FileBatchResult())
    with ApplicationServices(state=TrackState(tmp_path / "library.db")) as services:
        monkeypatch.setattr(services.downloads, "finish_gates", browser)
        run_batch(services, tmp_path, Client, [(tracks()[0], url)], emit=events.append)

    assert [call.args[0].split("/")[-1] for call in session.post.call_args_list] == ["ge", "verifyEmailAddress"]
    browser.assert_not_called()
    assert [e.group for e in events if e.kind in {"failed", "waiting"}] == ["gate_effect_unknown"]


def test_protocol_failure_after_gate_submission_never_starts_browser(tmp_path, monkeypatch):
    from test_gates import StubConfig, gate_html, session_for_gate
    from test_gates_droploud_gaterush import _DL_GATE, _droploud_page, _reply, _session

    from dj_digger.gates.providers import resolve_gate_download_url
    from dj_digger.services.downloads import FileBatchResult

    hypeddit = "https://hypeddit.com/track/test"
    cases = [
        (hypeddit, session_for_gate(gate_html(steps="sc"), {"download_status": True})),
        (hypeddit, session_for_gate(gate_html(steps="sc"), {"download_status": True, "URL": "http://127.0.0.1"})),
        (_DL_GATE, _session({_DL_GATE: _reply(text=_droploud_page([{"type": "email"}]))},
                            {"/step": _reply(body={"ok": True}), "/download": _reply(body={})})),
    ]
    browser = []
    with ApplicationServices(state=TrackState(tmp_path / "library.db")) as services:
        monkeypatch.setattr(services.downloads, "finish_gates", lambda *a, **kw: browser.append(1) or FileBatchResult())
        for url, session in cases:
            class Client:
                def download_track(self, *args, **kwargs):
                    resolve_gate_download_url(url, session, config=StubConfig("dj@example.com"))

            events = []
            run_batch(services, tmp_path, Client, [(tracks()[0], url)], emit=events.append)
            assert [e.group for e in events if e.kind == "failed"] == ["gate_effect_unknown"]
        assert not browser


def test_a_smart_link_is_never_a_gate_or_a_download_route(tmp_path):
    """distrokid, bfan.link, armada.lnk.to ... list shops and streaming, never a file."""

    from dj_digger.links import categorise
    from dj_digger.rows import Row
    from dj_digger.services.acquire import route
    from dj_digger.services.downloads import acquisition_download_link, find_gate_url

    def track(**fields):
        return Track(id=1, title="t", permalink_url="https://soundcloud.com/a/t", **fields)

    for hub in ("https://distrokid.com/hyperfollow/a/b", "https://exodus.bfan.link/x",
                "https://armada.lnk.to/FeelTheVibe", "https://li.sten.to/sindex"):
        only_hub = track(purchase_url=hub)
        assert find_gate_url(categorise(only_hub)) is None, hub
        assert acquisition_download_link(only_hub, categorise(only_hub)) is None, hub
        assert route(Row(0, only_hub, categorise(only_hub)), "new") == "neither", hub
        with_store = track(purchase_url=hub, extra_links=[("https://a.bandcamp.com/track/t", "Buy")])
        assert route(Row(0, with_store, categorise(with_store)), "new") == "store_only", hub

    # An unknown host may still hand over a file, and a gate beside a hub is still the gate.
    unknown = track(purchase_url="https://files.example/t.mp3")
    assert find_gate_url(categorise(unknown)) == "https://files.example/t.mp3"
    gate = track(purchase_url="https://orcd.co/x", extra_links=[("https://hypeddit.com/a/t", "Free")])
    assert find_gate_url(categorise(gate)) == "https://hypeddit.com/a/t"

    events = []
    with ApplicationServices(state=TrackState(tmp_path / "library.db")) as services:
        only_hub = track(purchase_url="https://csr.lnk.to/Lover")
        run_batch(services, tmp_path, lambda: None, [(only_hub, find_gate_url(categorise(only_hub)))],
                  emit=events.append, crate="crate")
    assert not [e for e in events if e.kind == "failed"]
