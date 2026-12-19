"""Offline desktop worker boundaries for local audio exports."""
import json
import wave
from pathlib import Path
from threading import Event

import pytest

pytest.importorskip('PySide6')

from dj_digger import export
from dj_digger.crate_models import CrateRecord
from dj_digger.decks import DEFAULT_DECKS, Profile
from dj_digger.models import GOT, SKIP, Cancelled, Track
from dj_digger.services.operations import OperationHandle
from tests.test_gui import backend, run_in, wait_event  # noqa: F401


@pytest.fixture
def desktop(backend, tmp_path, monkeypatch):  # noqa: F811
    worker, events = backend
    music = tmp_path / 'music'
    music.mkdir()
    audio = music / 'fixture.wav'
    with wave.open(str(audio), 'wb') as stream:
        stream.setparams((2, 2, 44100, 0, 'NONE', 'not compressed'))
        stream.writeframes(b'\0' * 1764)
    monkeypatch.setattr(export, 'probe', lambda *_: dict(Profile('wav', 16, 44100).media(), duration=.01))
    monkeypatch.setattr(export, 'pcm_summary', lambda *args, **kw: ('', 882, 0))

    async def options(config):
        return dict(folder=str(tmp_path / 'out'), decks=list(DEFAULT_DECKS), format='auto', mode='copy', recursive=True)

    async def review(plan, cancel):
        assert plan.summary()['copied'] == 1

    monkeypatch.setattr(worker, 'export_form', options)
    monkeypatch.setattr(worker, 'review_export', review)
    return worker, events, audio


def test_playlist_assignments_skip_duplicates_offline_and_progress(desktop, monkeypatch):
    worker, events, audio = desktop
    state = worker.services.state
    tracks = [Track(str(i), '', provider='spotify', provider_track_id=str(i)) for i in range(5)]
    record = CrateRecord('csv:spotify:test', 'Night / Shift', [*tracks, tracks[0]], provider='spotify')
    state.db.save_crate(record.to_json())
    for i in (0, 1, 2, 3):
        path = audio if i == 0 else audio.with_name(str(i) + '.wav')
        state.set_many([(tracks[i].key, GOT)], record.scope, files={tracks[i].key: path})
    state.set(tracks[1].key, SKIP, record.scope)
    worker.submit('load', dict(source=record.source))
    view = wait_event(events, 'view')
    stages = []
    original = OperationHandle.report

    def observe(self, *args):
        stages.append(args)
        original(self, *args)

    monkeypatch.setattr(OperationHandle, 'report', observe)
    keys = [t.key for i, t in enumerate(tracks) if i != 3]
    run_in(worker, worker.action_export(dict(generation=view['generation'], keys=keys))).result(10)
    path = audio.parents[1] / 'out' / 'Night _ Shift' / 'dj-digger-report.json'
    result = json.loads(path.read_text())
    assert result['summary']['skipped'] == 4  # duplicate, Skip, unassigned, offline
    assert result['summary']['copied'] == 1
    assert result['missing'] == [str(audio.with_name('2.wav'))]
    assert state.is_manual(tracks[2].key)
    assert ('checking', 2, 2, 'files') in stages and ('writing', 2, 2, 'files') in stages
    # Consume the expected partial-result notification before checking the folder action.
    while (event := events.get(timeout=10))[0] != 'error':
        pass
    assert event[1]['args'][:2] == [['partial'], 1]
    ident = result['plan']['id']
    run_in(worker, worker.action_open_export(dict(id=ident, path='ignored'))).result(10)
    assert wait_event(events, 'exportFolder') == dict(path=str(path.parent))
    path.parent.rename(path.parent.with_name('moved'))
    path.parent.mkdir()
    with pytest.raises(Cancelled):
        run_in(worker, worker.action_open_export(dict(id=ident))).result(10)


@pytest.mark.parametrize('change', ['view', 'detach', 'skip', 'cancel', 'deleted'])
def test_review_changes_refuse_export(desktop, monkeypatch, change):
    worker, events, audio = desktop
    state = worker.services.state
    record = CrateRecord('sc-snapshot:1', 'Set', [Track('Track', '', id=1)])
    state.db.save_crate(record.to_json())
    state.set_local_file('1', audio)
    worker.submit('load', dict(source=record.source))
    view = wait_event(events, 'view')

    async def mutate(plan, cancel):
        if change == 'view':
            worker.new_view()
        elif change == 'detach':
            state.detach(['1'], record.scope)
        elif change == 'skip':
            state.set('1', SKIP, record.scope)
        elif change == 'deleted':
            state.db.delete_crate(record.source)
        else:
            cancel.set()

    monkeypatch.setattr(worker, 'review_export', mutate)
    with pytest.raises(Cancelled):
        run_in(worker, worker.action_export(dict(generation=view['generation'], keys=['1']))).result(10)
    assert not (audio.parents[1] / 'out').exists()


def test_youtube_api_overlay_only_exports_local_audio(desktop, monkeypatch):
    worker, events, audio = desktop
    source = 'https://www.youtube.com/playlist?list=SecretId'
    track = Track('Secret track', '', provider='youtube', provider_track_id='api:SecretVideo', local_path=str(audio))
    record = CrateRecord(source, 'Secret playlist', [track], provider='youtube', provider_id='SecretId')
    monkeypatch.setattr(worker, 'load_with_providers', lambda source: record)
    worker.submit('load', dict(source=source))
    view = wait_event(events, 'view')
    run_in(worker, worker.action_export(dict(generation=view['generation'], keys=[track.key]))).result(10)
    report = audio.parents[1] / 'out' / 'music' / 'dj-digger-report.json'
    assert 'Secret' not in report.read_text()
    assert 'Secret' not in json.dumps(worker.services.state.db.media_operations())


def test_resume_old_journal_uses_exact_folder_and_writing_stage(desktop, monkeypatch):
    worker, events, audio = desktop
    db = worker.services.state.db
    plan = export.plan_export([audio], audio.parents[1], source_name='dj-digger-abcdef123456')
    cancel = Event()
    cancel.set()
    export.execute(plan, db, cancel=cancel)
    record = db.media_operations()[plan.id]
    del record['folder_identity'], record['plan']['destination_identity'], record['plan']['skipped']
    db.record_media_operation(plan.id, record)
    worker.submit('resume')
    question = wait_event(events, 'question')
    assert question['body'] == plan.folder
    worker.answer(question['id'], {})
    while (value := wait_event(events, 'operationProgress'))['state'] != 'finished':
        pass
    assert value['stage'] == 'writing' and value['done'] == value['total'] == 1
    assert (Path(plan.folder) / audio.name).read_bytes() == audio.read_bytes()
    assert worker.last_export == plan.id


def test_whole_folder_applies_skip_and_filter(desktop):
    worker, events, audio = desktop
    for name in ('fixture2.wav', 'other.wav'):
        audio.with_name(name).write_bytes(audio.read_bytes())
    worker.submit('folder', {'path': str(audio.parent)})
    view = wait_event(events, 'view')
    skipped = next(row for row in view['rows'] if row['path'].endswith('fixture2.wav'))
    worker.services.state.set(skipped['key'], SKIP)
    run_in(worker, worker.action_export(dict(generation=view['generation'], keys=[], search='fixture'))).result(10)
    report = json.loads((audio.parents[1] / 'out' / 'music' / 'dj-digger-report.json').read_text())
    assert report['summary']['skipped'] == report['summary']['copied'] == 1
    assert report['results'][0]['source'] == str(audio)


def test_analysis_range_reapplies_active_filter_and_matches_folder_export(desktop):
    from dj_digger.gui.model import TrackModel
    from dj_digger.media import signature

    worker, events, path = desktop
    local = worker.local.register(path)
    db = worker.services.state.db
    db.update_media_metadata(local.local_id, signature(path), {'duration': 1, 'tags': {'bpm': '64'}})
    db.save_analysis(local.local_id, signature(path), 'test', {'bpm': 64})

    def selected():
        return worker.export_paths(path.parent, {'bpm': (125, 130)}, {'recursive': False}, None)[0]

    worker.submit('folder', {'path': str(path.parent)})
    model = TrackModel()
    model.replace(wait_event(events, 'view')['rows'])
    model.filter('', {'bpmMin': 125, 'bpmMax': 130})
    assert not model.visible and selected() == ()
    assert worker.services.accounts.save_preferences({'analysis_bpm_min': 110})
    worker.loop.call_soon_threadsafe(worker.refresh_analysis_values)
    model.update_rows(wait_event(events, 'rows')['rows'])
    assert [row['bpm'] for row in model.visible] == [128]
    assert selected() == (path,)
    db.set_media_manual(local.local_id, {'bpm': 64})
    assert selected() == ()


def test_resume_offers_only_the_named_consistent_journal(desktop):
    """A result's Resume (an ``id``) is that export or nothing; only the menu (no ``id``) takes the latest."""
    worker, events, audio = desktop
    db = worker.services.state.db
    refused = 'This export is finished or no longer known, so it cannot be resumed'
    plans = {}
    for name in ('finished', 'legacy', 'first', 'latest'):
        plans[name] = plan = export.plan_export([audio], audio.parents[1] / 'out', source_name=name)
        cancel = Event()
        if name != 'finished':
            cancel.set()
        export.execute(plan, db, cancel=cancel)
        if name == 'legacy':  # an older journal: no identities or skip count, results kept in the record
            record = db.media_operations()[plan.id]
            del record['folder_identity'], record['plan']['destination_identity'], record['plan']['skipped']
            done = {'source': str(audio), 'status': 'complete'}
            record['results'] = [done, {'source': '/elsewhere.wav', 'status': 'complete'}]
            db.record_media_operation(plan.id, record)
            db.record_copy_result(plan.id, done)  # the same file in the table as well: counted once

    def offered(values):
        """The folder Resume asks about and its count, or the message it sends instead."""
        worker.submit('resume', values)
        while (event := events.get(timeout=10))[0] not in ('question', 'message'):
            assert event[0] != 'error', event
        if event[0] == 'message':
            return event[1]['text']
        progress = event[1]['fields'][0]['args']
        worker.answer(event[1]['id'], None)
        assert wait_event(events, 'message')['text'] == 'Cancelled'
        return event[1]['body'], progress

    assert offered({}) == (plans['latest'].folder, [0, 1])
    assert offered({'id': plans['first'].id}) == (plans['first'].folder, [0, 1])
    assert offered({'id': plans['legacy'].id}) == (plans['legacy'].folder, [1, 1])
    for ident in (plans['finished'].id, 'unknown', '', None, ['ambiguous'], {'id': plans['first'].id}, 7):
        assert offered({'id': ident}) == refused, ident
    # A newest row holding another export's plan is never offered, by name or from the menu.
    db.record_media_operation('f' * 32, db.media_operations()[plans['legacy'].id])
    db.record_media_operation(plans['first'].id, db.media_operations()[plans['latest'].id])
    assert offered({'id': 'f' * 32}) == offered({'id': plans['first'].id}) == refused
    assert offered({}) == (plans['latest'].folder, [0, 1])
    assert not [path for name in ('legacy', 'first', 'latest') for path in Path(plans[name].folder).glob('*.wav')]
    # With no consistent journal left the menu says there is nothing to resume.
    for name in ('legacy', 'latest'):
        db.finish_copy_report(plans[name].id)
    assert offered({}) == 'No unfinished folder exports'


def test_selected_folder_export_rejects_reused_name_before_review(desktop, monkeypatch):
    worker, _, old = desktop
    original = worker.local.register(old)
    from dj_digger.rows import Row
    worker.record, worker.folder = None, old.parent
    worker.rows = [Row(0, original, [])]
    new = worker.local.rename(original, 'new')
    before = new.read_bytes()
    old.write_bytes(b'unrelated')
    assert worker.local.register(old).local_id != original.local_id

    async def refuse(*args):
        pytest.fail('A stale selection reached the export dialog')

    monkeypatch.setattr(worker, 'export_form', refuse)
    values = dict(generation=worker.generation, keys=[original.key], selected=True)
    run_in(worker, worker.action_export(values)).result(10)
    assert old.read_bytes() == b'unrelated' and new.read_bytes() == before


@pytest.mark.parametrize('when', ['before', 'options', 'review'])
def test_replaced_alias_cannot_be_exported(desktop, monkeypatch, when):
    from dj_digger.rows import Row
    from tests.conftest import make_symlink

    worker, _, audio = desktop
    link = make_symlink(audio.with_name('alias.wav'), audio)
    track = worker.local.register(link)
    worker.record, worker.folder = None, audio.parent
    worker.rows = [Row(0, track, [])]
    values = dict(generation=worker.generation, keys=[track.key], selected=True)
    reached = []

    def substitute():
        link.unlink()
        link.write_bytes(audio.read_bytes())

    async def options(config):
        reached.append('options')
        if when == 'options':
            substitute()
        return dict(folder='', decks=list(DEFAULT_DECKS), format='aiff', mode='replace', recursive=False)

    async def review(plan, cancel):
        reached.append('review')
        if when == 'review':
            substitute()

    monkeypatch.setattr(worker, 'export_form', options)
    monkeypatch.setattr(worker, 'review_export', review)
    monkeypatch.setattr(export, 'execute', lambda *a, **kw: pytest.fail('A substituted alias reached export'))
    if when == 'before':
        substitute()
        run_in(worker, worker.action_export(values)).result(10)
        assert not reached
    else:
        with pytest.raises(Cancelled):
            run_in(worker, worker.action_export(values)).result(10)
        assert reached == (['options'] if when == 'options' else ['options', 'review'])
    assert link.read_bytes() == audio.read_bytes()


def test_selected_alias_still_exports_the_indexed_recording(desktop):
    from dj_digger.rows import Row
    from tests.conftest import make_symlink

    worker, _, audio = desktop
    link = make_symlink(audio.with_name('alias.wav'), audio)
    track = worker.local.register(link)
    worker.record, worker.folder = None, audio.parent
    worker.rows = [Row(0, track, [])]
    values = dict(generation=worker.generation, keys=[track.key], selected=True)
    run_in(worker, worker.action_export(values)).result(10)
    assert (audio.parents[1] / 'out' / 'music' / link.name).read_bytes() == audio.read_bytes()
