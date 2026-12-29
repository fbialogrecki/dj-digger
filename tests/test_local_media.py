import json
import shutil
import sqlite3
import subprocess
from contextlib import contextmanager
from dataclasses import replace
from functools import cache
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from conftest import make_symlink

from dj_digger import export, media
from dj_digger.db import Database
from dj_digger.decks import Profile, compatibility
from dj_digger.export import execute, plan_export, prepare, recover, replace_one, resume_plan
from dj_digger.instance import InstanceLock
from dj_digger.local_audio import LEASE_LOCK, LEASES
from dj_digger.media import MediaError, probe, signature
from dj_digger.models import Track, track_key
from dj_digger.schema import DDL
from dj_digger.services.local_library import LocalLibrary, media_track
from dj_digger.wav import inspect


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / 'library.db')
    yield database
    database.close()


@pytest.fixture
def library(db):
    return LocalLibrary(db)


@cache
def encoded_audio(suffix, codec, rate):
    if not shutil.which('ffmpeg'):
        pytest.skip('FFmpeg is not installed')
    with TemporaryDirectory() as directory:
        path = Path(directory) / ('sample' + suffix)
        subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'sine=frequency=440:duration=0.2',
                        '-ar', str(rate), '-ac', '2', '-c:a', codec, str(path)], check=True)
        return path.read_bytes()


def audio(tmp_path, name='source.wav', codec='pcm_s24le', rate=96000):
    path = tmp_path / name
    path.write_bytes(encoded_audio(path.suffix, codec, rate))
    return path


DECODED = {}


@pytest.fixture(autouse=True)
def decode_once(monkeypatch):
    """Run FFmpeg once for each distinct input; these tests vary the files around it."""
    run, pcm_blocks = media.run, media.pcm_blocks

    def cached_run(args, *, cancel=None, **kwargs):
        media.check_cancelled(cancel)
        source, writes = args.index('-i') + 1, '-n' in args
        key = (*args[:source], media.digest(Path(args[source])), *args[source + 1:len(args) - writes])
        if key not in DECODED:
            output = run(args, cancel=cancel, **kwargs)
            DECODED[key] = Path(args[-1]).read_bytes() if writes else output
        elif writes:
            with open(args[-1], 'xb') as output:
                output.write(DECODED[key])
        return b'' if writes else DECODED[key]

    def cached_blocks(path, *, rate=None, cancel=None):
        media.check_cancelled(cancel)
        key = (path.suffix, media.digest(path), rate)
        if key not in DECODED:
            DECODED[key] = list(pcm_blocks(path, rate=rate, cancel=cancel))
        return iter(DECODED[key])

    monkeypatch.setattr(media, 'run', cached_run)
    monkeypatch.setattr(export, 'run', cached_run)
    monkeypatch.setattr(export, 'pcm_blocks', cached_blocks)


def replacement(db, path, requested_format='auto'):
    """A reviewed replacement of ``path``: its plan item, the verified new file and the library id."""
    item, = plan_export([path], path.parent, mode='replace', requested_format=requested_format).items
    staged = path.with_name('prepared.wav')
    prepare(item, Profile(), staged)
    return item, staged, db.register_media(str(path), signature(path))['id']


def indexed(library, path, data=b'original'):
    path.write_bytes(data)
    return library.register(path)


@contextmanager
def leased(path):
    """The player holds ``path`` open."""
    with LEASE_LOCK:
        LEASES[path] = 1
    try:
        yield
    finally:
        with LEASE_LOCK:
            LEASES.pop(path)


def test_identity_and_central_manual_values(tmp_path, db, library):
    path = audio(tmp_path)
    other = audio(tmp_path, 'other.wav')
    a, b = library.register(path), library.register(other)
    assert a.key != b.key
    assert a.key == track_key({'local_id': a.local_id})
    assert Track('remote', 'url', id=3).key == '3'
    for source in ('local-playlist:a', 'local-playlist:b'):
        db.save_local_playlist(source, source, [a])
    db.save_local_playlist('local-playlist:a', None, [b])
    assert len(db.local_playlist_media('local-playlist:a')) == 2
    db.set_media_manual(a.local_id, {'bpm': 128})
    db.save_analysis(a.local_id, signature(path), 'test', {'bpm': 64})
    assert media_track(db, db.media(a.local_id)).bpm == 128
    assert not db.save_analysis(a.local_id, 'stale', 'test', {'bpm': 180})


def test_delete_preserves_playlist_identity_and_manual_values(tmp_path, db, library):
    path = tmp_path / 'delete.wav'
    path.write_bytes(b'fixture')
    track = library.register(path)
    db.save_local_playlist('local-playlist:test', 'Test', [track])
    db.set_media_manual(track.local_id, {'bpm': 128})
    library.delete_many([(track.local_id, path, signature(path))])
    assert not path.exists()
    assert not db.media(track.local_id)['available']
    assert '128' in db.media_values(track.local_id)['manual_json']
    assert len(db.local_playlist_media('local-playlist:test')) == 1


def test_mixed_playlist_migration_order_deduplication_and_restart(tmp_path):
    from contextlib import closing

    from dj_digger.schema import MEDIA_DDL, WAVEFORM_DDL
    from dj_digger.services.library import LibraryService
    from dj_digger.state import TrackState

    path = tmp_path / 'existing.db'
    source = 'local-playlist:legacy'
    media = tmp_path / 'local.wav'
    media.write_bytes(b'fixture')
    with closing(sqlite3.connect(path)) as conn, conn:
        for sql in DDL + MEDIA_DDL + WAVEFORM_DDL:
            conn.execute(sql)
        conn.execute('PRAGMA user_version=3')
        conn.execute('INSERT INTO crates VALUES (?, ?, ?, ?)',
                     (source, 'Legacy', 'now', '{"source":"local-playlist:legacy","title":"Legacy","tracks":[]}'))
        conn.execute('INSERT INTO media_files (id,path,signature) VALUES (?, ?, ?)', ('media', str(media), signature(media)))
        conn.executemany('INSERT INTO local_playlist_items VALUES (?, ?, ?)', [(source, 0, 'media'), (source, 1, 'media')])
    state = TrackState(path)
    db = state.db
    library = LibraryService(state)
    local = library.load(source).tracks[0]
    other_media = tmp_path / 'other.wav'
    other_media.write_bytes(b'fixture')
    other_local = LocalLibrary(db).register(other_media)
    remote = Track('Remote', 'https://soundcloud.com/owner/track', id=9, purchase_url='https://bandcamp.com/track/remote')
    another = Track('Another', 'https://soundcloud.com/owner/another', id=10)
    state.set(remote.key, 'skip')
    db.save_local_playlist(source, None, [remote, local, remote, other_local, another])
    db.close()

    state = TrackState(path)
    library = LibraryService(state)
    reopened = library.load(source)
    assert [t.key for t in reopened.active_tracks] == [local.key, local.key, remote.key, other_local.key, another.key]
    assert reopened.active_tracks[2].purchase_url == remote.purchase_url
    assert library.headers()[0].count == 5
    assert library.headers()[0].media_count == 3
    generation = state.db.crate_generation(source)
    library.remove_tracks(source, generation, [local.key], removed=True)
    assert [t.key for t in library.load(source).active_tracks] == [remote.key, other_local.key, another.key]
    assert library.headers()[0].count == 3
    assert library.headers()[0].media_count == 1
    assert [m['id'] for m in state.db.local_playlist_media(source)] == [other_local.local_id]
    library.remove_tracks(source, generation, [local.key], removed=False)
    assert library.headers()[0].count == 5
    library.delete(source)
    assert state.get(remote.key) == 'skip'
    assert library.load(source) is None and media.read_bytes() == b'fixture'
    assert not state.db.save_local_playlist(source, None, [remote])
    state.db.close()


def test_delete_rejects_changed_and_leased_files(tmp_path, library):
    path = tmp_path / 'protected.wav'
    path.write_bytes(b'fixture')
    track = library.register(path)
    expected = signature(path)
    path.write_bytes(b'new content')
    with pytest.raises(MediaError, match='changed'):
        library.delete_many([(track.local_id, path, expected)])
    with leased(path), pytest.raises(MediaError, match='Close the player'):
        library.delete_many([(track.local_id, path, signature(path))])
    assert path.read_bytes() == b'new content'


def test_local_names_are_the_file_and_the_artist_comes_from_it(tmp_path, db):
    from dj_digger.services.local_library import filename_artist
    assert filename_artist('PYREZ - Radiohead - Everything') == 'PYREZ'
    assert filename_artist('01 - Intro') == '' and filename_artist('Nico_Stojan_2013') == ''
    path = tmp_path / 'Night Marks - Experience_2013.wav'
    path.write_bytes(b'fixture')
    track = LocalLibrary(db).register(path)
    # The name is the file's name, untouched; the artist is read off it until one is set.
    assert (track.title, track.artist) == ('Night Marks - Experience_2013', 'Night Marks')
    db.set_media_manual(track.local_id, {'artist': 'Karmasound', 'bpm': 120})
    assert media_track(db, db.media(track.local_id)).artist == 'Karmasound'
    # Genre, year and label come from the tags once the file was inspected.
    tags = {'genre': 'Melodic House', 'date': '2013-05-01', 'publisher': 'Watergate'}
    assert db.update_media_metadata(track.local_id, signature(path), {'duration': 1, 'tags': tags})
    tagged = media_track(db, db.media(track.local_id))
    assert (tagged.genre, tagged.release_year, tagged.label_name) == ('Melodic House', 2013, 'Watergate')


def test_a_folder_counts_as_music_only_for_audio_never_video(tmp_path):
    import threading

    pytest.importorskip('PySide6')
    from dj_digger.gui.directories import NESTED, NONE, OWN, has_audio
    stop = threading.Event()
    (tmp_path / 'videos').mkdir()
    (tmp_path / 'videos' / 'clip.mp4').write_bytes(b'')
    assert has_audio(str(tmp_path / 'videos'), stop) == NONE
    (tmp_path / 'set' / 'cd1').mkdir(parents=True)
    (tmp_path / 'set' / 'cd1' / 'a.mp3').write_bytes(b'')
    assert has_audio(str(tmp_path / 'set'), stop) == NESTED
    assert has_audio(str(tmp_path / 'set' / 'cd1'), stop) == OWN


def test_a_rename_keeps_identity_and_values_and_never_replaces_a_file(tmp_path, db, library):
    path = tmp_path / 'Song - Artist.wav'
    path.write_bytes(b'fixture')
    (tmp_path / 'Taken.wav').write_bytes(b'other')
    track = library.register(path)
    db.set_media_manual(track.local_id, {'bpm': 128})
    db.save_analysis(track.local_id, signature(path), 'test', {'key': 'Am'})
    db.save_waveform(track.key, signature(path), [1, 2, 3])
    db.set_track_local_file('sc:1', str(path.resolve()))
    for name in ('', '  ', '../escape', 'a/b', '.hidden', 'x' * 300, 'Taken'):
        with pytest.raises(MediaError):
            library.rename(track, name)
    assert path.read_bytes() == b'fixture' and (tmp_path / 'Taken.wav').read_bytes() == b'other'
    with leased(path), pytest.raises(MediaError, match='Stop playback'):
        library.rename(track, 'Artist - Song')
    renamed = library.rename(track, ' Artist - Song ')
    assert renamed == (tmp_path / 'Artist - Song.wav').resolve() and not path.exists()
    assert renamed.read_bytes() == b'fixture'
    moved = media_track(db, db.media(track.local_id))
    assert (moved.title, moved.artist, moved.bpm, moved.key_signature) == ('Artist - Song', 'Artist', 128, 'Am')
    assert db.waveform(track.key, signature(renamed)) == [1, 2, 3]
    assert db.all_track_local_files()['sc:1'] == str(renamed)
    # The old selection is gone; renaming it again is refused rather than guessed.
    with pytest.raises((MediaError, OSError)):
        library.rename(track, 'Again')


def test_a_link_beside_its_file_is_one_row(tmp_path, db):
    (tmp_path / 'b.wav').write_bytes(b'fixture')
    make_symlink(tmp_path / 'a-link.wav', tmp_path / 'b.wav')
    tracks, _, total, _ = LocalLibrary(db).page(tmp_path)
    assert total == 2
    assert [Path(t.local_path).name for t in tracks] == ['b.wav']


@pytest.mark.parametrize('fingerprint', [{}, {'raw': 'YWJj'}])
def test_register_owned_refreshes_probe_but_keeps_same_file_fingerprint(tmp_path, monkeypatch, fingerprint):
    from dj_digger.services.library import LibraryService
    from dj_digger.state import TrackState

    state = TrackState(tmp_path / 'state.db')
    service = LibraryService(state)
    path = tmp_path / 'owned.wav'
    path.touch()
    track = LocalLibrary(state.db).register(path)
    mark = signature(path)
    assert state.db.update_media_metadata(track.local_id, mark, {'duration': 1, 'chromaprint': fingerprint})
    monkeypatch.setattr('dj_digger.services.library.probe', lambda p, cancel: {'duration': 2, 'signature': signature(p)})
    service.register_owned({'key': (path, mark)})
    assert json.loads(state.db.media(track.local_id)['metadata_json']) == {
        'duration': 2, 'signature': mark, 'chromaprint': fingerprint}
    refreshed = {'duration': 2, 'chromaprint': {'raw': 'ZGVm'}}
    assert state.db.update_media_metadata(track.local_id, mark, refreshed)
    assert json.loads(state.db.media(track.local_id)['metadata_json']) == refreshed

    path.write_bytes(b'changed')
    service.register_owned({'key': (path, signature(path))})
    assert 'chromaprint' not in json.loads(state.db.media(track.local_id)['metadata_json'])
    assert not state.db.update_media_metadata(track.local_id, mark, {'chromaprint': fingerprint})
    state.db.close()


def test_reopening_a_folder_loads_cached_values_and_rechecks_changed_files(tmp_path, db, library, monkeypatch):
    stable, changed = tmp_path / 'a.wav', tmp_path / 'b.wav'
    stable.touch()
    changed.touch()
    (first, second), _, _, _ = library.page(tmp_path)
    db.set_media_manual(first.local_id, {'artist': 'Hand edited'})
    db.save_analysis(first.local_id, signature(stable), 'test', {'bpm': 128})
    db.save_analysis(second.local_id, signature(changed), 'test', {'bpm': 140})
    changed.write_bytes(b'updated')

    registered = []
    register = library.register
    def record(path):
        registered.append(path)
        return register(path)
    monkeypatch.setattr(library, 'register', record)
    (cached, refreshed), _, _, failures = library.page(tmp_path)
    assert not failures and registered == [changed]
    assert (cached.local_id, cached.artist, cached.bpm) == (first.local_id, 'Hand edited', 128)
    assert refreshed.local_id == second.local_id and refreshed.bpm is None


def test_a_selected_link_is_refused_before_anything_is_deleted(tmp_path, library):
    folder = tmp_path / 'links'
    folder.mkdir()
    target = tmp_path / 'target.wav'
    target.write_bytes(b'fixture')
    link = library.register(make_symlink(folder / 'link.wav', target))
    with pytest.raises(MediaError, match='symbolic link'):
        library.delete_targets([link])
    assert target.exists()


def test_delete_many_deletes_nothing_unless_every_file_is_safe(tmp_path, library):
    paths = [tmp_path / name for name in ('one.wav', 'two.wav')]
    for path in paths:
        path.write_bytes(b'fixture')
    tracks = [library.register(path) for path in paths]
    files = library.delete_targets(tracks + tracks)
    assert len(files) == 2
    paths[1].write_bytes(b'changed after confirmation')
    with pytest.raises(MediaError, match='changed'):
        library.delete_many(files)
    assert all(path.exists() for path in paths)


def test_lock_rejects_second_instance(tmp_path):
    first = InstanceLock(tmp_path / 'lock')
    try:
        with pytest.raises(RuntimeError):
            InstanceLock(tmp_path / 'lock')
    finally:
        first.close()
    InstanceLock(tmp_path / 'lock').close()


def test_mixed_export_keeps_mp3_bytes_and_canonicalises_wav(tmp_path, db):
    wav = audio(tmp_path)
    mp3 = audio(tmp_path, 'lossy.mp3', 'libmp3lame', 44100)
    flac = audio(tmp_path, 'source.flac', 'flac')
    plan = plan_export([wav, mp3, flac], tmp_path / 'exports')
    assert [item.action for item in plan.items] == ['convert', 'copy', 'convert']
    report = execute(plan, db)
    assert report['status'] == 'complete', report
    assert Path(plan.items[1].destination).read_bytes() == mp3.read_bytes()
    for item in (plan.items[0], plan.items[2]):
        info = inspect(Path(item.destination))
        assert (info['code'], info['bits'], info['rate']) == (1, item.bits, 48000)
    assert all(value == 'compatible' for value in report['compatibility'].values())
    assert wav.exists() and flac.exists()


@pytest.mark.parametrize('stage', ['prepared', 'original_saved', 'installed', 'committed', 'done'])
def test_replacement_recovers_every_commit_boundary(tmp_path, db, stage):
    path = audio(tmp_path)
    item, staged, media_id = replacement(db, path)

    def failpoint(current):
        if current == stage:
            raise RuntimeError('power failure')

    with pytest.raises(RuntimeError):
        replace_one(db, media_id, item, staged, failpoint=failpoint)
    assert recover(db) == []
    assert path.is_file()
    assert not list(tmp_path.glob('*.original'))
    assert probe(path)['rate'] in (48000, 96000)
    assert db.media(media_id) is not None


def test_changed_source_refused_and_lossy_32khz_shows_actual_compatibility(tmp_path, db):
    path = audio(tmp_path)
    plan = plan_export([path], tmp_path / 'out')
    path.write_bytes(path.read_bytes() + b'changed')
    assert execute(plan, db)['status'] == 'partial'
    mp3 = audio(tmp_path, '32.mp3', 'libmp3lame', 32000)
    # Kept as it is only for decks that all play it; a CDJ-3000 does not play 32 kHz MP3,
    # so its export copy uses PCM at a supported rate.
    assert plan_export([mp3], tmp_path / 'out2', decks=['CDJ-2000NXS2', 'CDJ-350']).items[0].action == 'copy'
    plan = plan_export([mp3], tmp_path / 'out3', decks=['CDJ-3000', 'CDJ-350'], requested_format='mp3')
    item = plan.items[0]
    assert (item.action, item.output_format, item.rate) == ('convert', 'wav', 48000)
    assert set(plan.compatibility().values()) == {'compatible'}
    assert execute(plan, db)['status'] == 'complete'
    assert Path(item.destination).suffix == '.wav' and mp3.is_file()
    assert plan_export([mp3], tmp_path, mode='replace').items[0].action == 'exception'
    states = compatibility([probe(mp3)])
    assert states['CDJ-3000'] == 'incompatible'


def test_a_conversion_is_refused_when_the_audio_is_not_the_reviewed_one(tmp_path):
    path = audio(tmp_path, rate=48000)
    item, = plan_export([path], tmp_path / 'out', requested_format='aiff').items
    target = tmp_path / 'out.aiff'
    # Same size and signature, other bytes: only the reviewed checksum tells.
    with pytest.raises(MediaError, match='Source changed since'):
        prepare(replace(item, sha256='0' * 64), Profile(), target)
    assert not target.exists()
    metadata = json.loads(item.metadata_json)
    metadata['source_pcm'][0] = 'other samples'
    with pytest.raises(MediaError, match='changed audio samples'):
        prepare(replace(item, metadata_json=json.dumps(metadata)), Profile(), target)


def test_a_conversion_keeps_the_descriptive_tags(tmp_path):
    tags = dict(title='Night', artist='Ola', album='Sets', date='2020', genre='Techno', track='3', comment='late', copyright='me')
    path = tmp_path / 'tagged.flac'
    subprocess.run(['ffmpeg', '-v', 'error', '-i', str(audio(tmp_path, 'source.flac', 'flac')), '-c', 'copy',
                    *(part for item in {**tags, 'private': 'x'}.items() for part in ('-metadata', '='.join(item))), str(path)], check=True)
    item, = plan_export([path], tmp_path / 'out', requested_format='mp3').items
    prepare(item, Profile(), target := tmp_path / 'out.mp3')
    kept = probe(target)['tags']
    assert {key: kept.get(key) for key in tags} == tags and 'private' not in kept


def test_symbolic_link_inplace_refused(tmp_path):
    path = audio(tmp_path)
    link = make_symlink(tmp_path / 'link.wav', path)
    assert plan_export([link], tmp_path, mode='replace').items[0].action == 'exception'


def test_unavailable_folder_retains_records(tmp_path, db):
    path = audio(tmp_path)
    local = LocalLibrary(db)
    track = local.register(path)
    with pytest.raises(FileNotFoundError):
        local.page(tmp_path / 'unmounted')
    assert db.media(track.local_id)['available'] == 1


@pytest.mark.parametrize('folder', [Path.cwd().anchor, '//server/share/', '音楽 %_🎧'])
def test_directory_missing_only_marks_direct_children_on_same_volume(tmp_path, db, folder):
    folder = tmp_path / folder
    device = (1 << 64) - 1
    files = [folder / 'missing.wav', folder / 'seen.wav', folder / 'sub' / 'nested.wav', folder / 'foreign.wav']
    ids = [db.register_media(str(path), json.dumps([volume, i]))['id']
           for i, (path, volume) in enumerate(zip(files, [device, device, device, 1]))]
    before = db._executor.submit(lambda: db._conn.total_changes).result()
    for _ in range(2):
        db.mark_directory_missing(str(folder), {str(files[1])}, device)
    assert db._executor.submit(lambda: db._conn.total_changes).result() == before + 1
    assert [db.media(i)['available'] for i in ids] == [0, 1, 1, 1]


def test_copy_resume_verifies_finished_files(tmp_path, db):
    from threading import Event
    first = audio(tmp_path)
    second = audio(tmp_path, 'second.wav')
    plan = plan_export([first, second], tmp_path / 'out')
    stopped = Event()
    counts = []
    def progress(stage, done, total, unit):
        if done:
            counts.append((done, total))
            stopped.set()
    report = execute(plan, db, cancel=stopped, report_progress=progress)
    assert counts == [(1, 2)]
    assert report['status'] == 'cancelled'
    assert len(report['missing']) == 1
    output = Path(plan.items[0].destination)
    before = output.read_bytes()
    assert execute(plan, db, resume=True)['status'] == 'complete'
    assert output.read_bytes() == before
    assert len(list(Path(plan.folder).glob('*.wav'))) == 2


def test_exclusive_install_never_overwrites_foreign_file(tmp_path):
    source, target = tmp_path / 'new', tmp_path / 'foreign'
    source.write_bytes(b'new')
    target.write_bytes(b'owned by someone else')
    with pytest.raises(FileExistsError):
        media.install_new(source, target)
    assert target.read_bytes() == b'owned by someone else'
    assert source.read_bytes() == b'new'


def test_a_file_the_player_holds_is_never_replaced(tmp_path, db):
    path = audio(tmp_path)
    item, staged, media_id = replacement(db, path)
    before = path.read_bytes()
    with leased(path), pytest.raises(MediaError, match='Stop playback'):
        replace_one(db, media_id, item, staged)
    assert path.read_bytes() == before and staged.exists() and not db.media_operations(unfinished=True)


def test_a_file_added_after_the_review_is_not_replaced(tmp_path, db):
    source = audio(tmp_path, 'source.flac', 'flac')
    item, staged, media_id = replacement(db, source, 'wav')
    Path(item.destination).write_bytes(b'foreign')
    with pytest.raises(MediaError, match='already exists'):
        replace_one(db, media_id, item, staged)
    assert Path(item.destination).read_bytes() == b'foreign' and source.exists() and staged.exists()
    assert not db.media_operations(unfinished=True)


@pytest.mark.parametrize('stage', ['original_saved', 'installed'])
def test_recovery_preserves_an_original_whose_content_changed(tmp_path, db, stage):
    path = audio(tmp_path)
    item, staged, media_id = replacement(db, path)

    def change(current):
        if current == stage:
            original, = tmp_path.glob('*.original')
            original.write_bytes(b'damaged')  # the same file, so only the checksum tells
            raise InterruptedError

    with pytest.raises(InterruptedError):
        replace_one(db, media_id, item, staged, failpoint=change)
    assert recover(db) and db.media_operations(unfinished=True)
    original, = tmp_path.glob('*.original')
    assert original.read_bytes() == b'damaged' and path.exists() == (stage == 'installed')


@pytest.mark.parametrize('swapped', ['original', 'result'])
def test_recovery_refuses_an_equal_file_that_is_not_its_own(tmp_path, db, swapped):
    path = audio(tmp_path)
    item, staged, media_id = replacement(db, path)

    def swap(stage):
        if stage == 'installed':
            file = next(tmp_path.glob('*.original')) if swapped == 'original' else path
            kept = file.rename(tmp_path / 'kept')
            shutil.copyfile(kept, file)
            raise InterruptedError

    with pytest.raises(InterruptedError):
        replace_one(db, media_id, item, staged, failpoint=swap)
    assert recover(db) and list(tmp_path.glob('*.original'))


def test_recovery_reports_a_finished_file_that_changed(tmp_path, db):
    path = audio(tmp_path)
    item, staged, media_id = replacement(db, path)

    def stop(stage):
        if stage == 'committed':
            raise InterruptedError

    with pytest.raises(InterruptedError):
        replace_one(db, media_id, item, staged, failpoint=stop)
    next(tmp_path.glob('*.original')).unlink()
    data = path.read_bytes()
    path.write_bytes(b'changed')
    assert 'ambiguous' in recover(db)[0] and db.media_operations(unfinished=True)
    path.write_bytes(data)
    assert recover(db) == [] and not db.media_operations(unfinished=True)


def test_missing_media_identity_preserves_recovery_original(tmp_path, db):
    item, staged, _ = replacement(db, audio(tmp_path))
    with pytest.raises(ValueError, match='identity'):
        replace_one(db, 'missing-record', item, staged)
    assert list(tmp_path.glob('*.original'))
    assert recover(db)
    assert list(tmp_path.glob('*.original'))


@pytest.mark.parametrize('invalid', [0, '16', pytest.param(10**400, id='overflow')])
def test_invalid_local_bpm_falls_through_to_next_source(tmp_path, db, invalid):
    from dj_digger.services.local_library import media_analysis_values, resolved_bpm

    path = audio(tmp_path)
    media_id = LocalLibrary(db).register(path).local_id
    sig = signature(path)
    db.set_media_manual(media_id, {'bpm': invalid, 'key': 'C'})
    db.update_media_metadata(media_id, sig, {'tags': {'bpm': '-127.5', 'tbpm': '1e1000'}})
    record = db.media(media_id)
    assert media_analysis_values(db, record) == {'bpm': (None, 'Not available'), 'key': ('C', 'Manual')}
    db.update_media_metadata(media_id, sig, {'tags': {'bpm': 'nan', 'tbpm': '238.25'}})
    record = db.media(media_id)
    assert media_analysis_values(db, record)['bpm'] == (238.25, 'File tag')
    assert resolved_bpm(media_track(db, record), None) == 238.25
    db.save_analysis(media_id, sig, 'test', {'bpm': 16})
    assert media_analysis_values(db, record)['bpm'] == (16, 'Analysis (estimate)')
    assert resolved_bpm(media_track(db, record), None) == 64


def test_each_analysis_field_comes_from_manual_then_analysis_then_tag(tmp_path, db):
    from dj_digger.services.local_library import media_analysis_values

    path = audio(tmp_path)
    track = LocalLibrary(db).register(path, inspect=True)
    db.update_media_metadata(track.local_id, signature(path), {'tags': {'bpm': '126', 'initialkey': 'Am'}})
    record = db.media(track.local_id)

    def values(manual, analysis):
        db.set_media_manual(track.local_id, manual)
        db.save_analysis(track.local_id, record['signature'], 'test', analysis)
        return media_analysis_values(db, record)

    assert values({}, {'bpm': None, 'key': ''}) == {'bpm': (126, 'File tag'), 'key': ('Am', 'File tag')}
    assert values({'bpm': 130, 'key': 'C'}, {'bpm': None, 'key': ''}) == {'bpm': (130, 'Manual'), 'key': ('C', 'Manual')}
    assert values({'bpm': 128}, {'bpm': 64, 'key': 'Dm'}) == {
        'bpm': (128, 'Manual'), 'key': ('Dm', 'Analysis (estimate)')}
    loaded = media_track(db, db.media(track.local_id))
    assert (loaded.bpm, loaded.key_signature) == (128, 'Dm')
    db.set_media_manual(track.local_id, {})
    assert media_analysis_values(db, record)['bpm'] == (64, 'Analysis (estimate)')
    stale = {**record, 'signature': 'changed', 'metadata_json': '{}'}
    assert media_analysis_values(db, stale)['key'] == ('', 'Not available')


def test_rename_does_not_reuse_identity_from_changed_mount(tmp_path, db, library):
    path = audio(tmp_path)
    before = library.register(path)
    root_stat = tmp_path.stat()
    db.observe_root(str(tmp_path), root_stat.st_dev, root_stat.st_ino + 1)
    renamed = tmp_path / 'renamed.wav'
    path.rename(renamed)
    after = library.register(renamed)
    assert after.local_id != before.local_id
    assert db.media(before.local_id)['path'] == str(path)


def test_the_chosen_decks_pick_the_format(tmp_path):
    from dj_digger.decks import best_profile

    assert best_profile(['CDJ-3000', 'CDJ-2000NXS2']) == Profile('flac', 24, 96000)
    assert best_profile(['CDJ-3000', 'CDJ-350']) == Profile('wav', 24, 48000)
    with pytest.raises(ValueError, match='at least one deck'):
        best_profile([])
    hires = audio(tmp_path, 'hires.flac', 'flac')  # 96 kHz FLAC
    # Every high-resolution deck plays it as it is; an older one in the set needs 48 kHz.
    modern = plan_export([hires], tmp_path / 'modern', decks=['CDJ-3000', 'CDJ-2000NXS2'])
    assert modern.items[0].action == 'copy' and modern.profile.format == 'flac'
    mixed = plan_export([hires], tmp_path / 'mixed', decks=['CDJ-3000', 'CDJ-2000'])
    assert (mixed.items[0].action, mixed.items[0].rate, mixed.profile.format) == ('convert', 48000, 'wav')
    assert mixed.items[0].destination.endswith('.wav')
    assert set(mixed.compatibility()) == {'CDJ-2000', 'CDJ-3000'}
    record = {'plan': {**__import__('dataclasses').asdict(mixed)}}
    assert resume_plan(record).decks == ('CDJ-2000', 'CDJ-3000')
    del record['plan']['decks']  # Saved before decks could be chosen.
    assert len(resume_plan(record).decks) == 7


def test_the_review_warns_about_a_drive_the_decks_cannot_read(tmp_path, monkeypatch):
    from dj_digger.volumes import linux_mounts

    mount, = linux_mounts('36 1 8:17 / /run/media/me/MY\\040USB rw - vfat /dev/sdb1 rw\n', lambda *_: ('', ''), ('/home/me',))
    assert (mount.path, mount.kind) == ('/run/media/me/MY USB', 'vfat')
    source = audio(tmp_path, 'deep.wav', 'pcm_s16le', 48000)
    nested = tmp_path.joinpath(*'abcdefghij')
    nested.mkdir(parents=True)
    deep = nested / 'deep.wav'
    source.rename(deep)
    usb = tmp_path / 'usb'
    usb.mkdir()
    monkeypatch.setattr(export, 'destination_drive', lambda folder: (usb, 'exfat'))
    plan = plan_export([deep], usb, decks=['CDJ-3000', 'CDJ-3000X'])
    assert plan.notes == ('The destination drive uses exFAT, which CDJ-3000 cannot read; FAT32 works on every deck.',)
    shallow = plan_export([deep], usb, decks=['CDJ-3000X'])
    assert shallow.notes == ()  # One file, one folder deep in the new export folder, on a drive it reads.
    monkeypatch.setattr(export, 'destination_drive', lambda folder: (tmp_path, 'fat'))
    replacing = plan_export([deep], usb, decks=['CDJ-3000'], mode='replace')
    assert replacing.notes == ('1 file sits more than 8 folders below the drive root, where decks do not show them.',)
    monkeypatch.setattr(export, 'destination_drive', lambda folder: (tmp_path, None))
    assert plan_export([deep], usb, decks=['CDJ-3000'], mode='replace').notes == ()


def test_waveform_peaks_match_the_frame_by_frame_fold():
    import array as array_module
    import random

    import numpy as np

    from dj_digger.local_audio import _fold_peaks

    rng = random.Random(1)
    blocks = []
    for size in (0, 7, 3001, 64):
        samples = array_module.array('h', [rng.randint(-32768, 32767) for _ in range(size * 2)])
        if size:
            samples[0] = -32768
        blocks.append(samples.tobytes())
    expected, frame = [0] * 1024, 0
    for block in blocks:
        values = array_module.array('h')
        values.frombytes(block)
        for index in range(0, len(values), 2):
            bucket = min(1023, frame // 3)
            expected[bucket] = max(expected[bucket], abs(values[index]), abs(values[index + 1]))
            frame += 1
    peaks, frame = np.zeros(1024, dtype=np.int32), 0
    for block in blocks:
        frame = _fold_peaks(peaks, block, frame, 3)
    assert peaks.tolist() == expected


@pytest.mark.parametrize('codec', ['libmp3lame', 'aac'])
def test_streamed_waveform_matches_full_decode_across_blocks(codec):
    import miniaudio
    import numpy as np

    from dj_digger.local_audio import _fold_peaks, encoded_waveform

    if not shutil.which('ffmpeg'):
        pytest.skip('FFmpeg is not installed')
    options = ['-movflags', 'empty_moov+frag_keyframe', '-f', 'mp4'] if codec == 'aac' else ['-f', 'mp3']
    data = subprocess.check_output(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                                    'sine=frequency=427:duration=5.13', '-af', 'tremolo=f=3:d=0.99',
                                    '-ac', '2', '-c:a', codec, *options, 'pipe:1'])
    if codec == 'aac':
        pcm = b''.join(media.pcm_blocks(None, rate=4000, channels=2, sample_format='s16le', feed=[data]))
    else:
        pcm = miniaudio.decode(data, nchannels=2, sample_rate=4000).samples.tobytes()
    frames = len(pcm) // 4
    assert 16384 < frames < 32768
    expected = np.zeros(1024, dtype=np.int32)
    _fold_peaks(expected, pcm, 0, (frames + 1023) // 1024)
    assert encoded_waveform(data) == expected.tolist()


@pytest.mark.parametrize('second_pass', [b'', b'abc', bytes(4), b'\x01\0\x02\0\x03\0\x04\0', bytes(9)])
def test_streamed_waveform_only_stores_matching_complete_frames(db, monkeypatch, second_pass):
    from types import SimpleNamespace

    from dj_digger import local_audio
    from dj_digger.services.playback import track_waveform

    data = b'1234ftyp'
    passes = iter([bytes(8), second_pass])
    def blocks(path, **options):
        assert options['feed'] == [data]
        pcm = next(passes)
        yield pcm[:3]
        yield pcm[3:]
    monkeypatch.setattr(local_audio, 'pcm_blocks', blocks)
    track = Track('Remote', 'Artist', id=7)
    result = track_waveform(db, track, SimpleNamespace(whole=lambda cancel: data))
    assert result == ([2, 4] + [0] * 1022 if len(second_pass) == 8 else [])
    assert db.waveform(track.key, '') == (result or None)


def test_a_played_waveform_is_kept_in_the_library(tmp_path, db, monkeypatch):
    import io
    import wave
    from types import SimpleNamespace

    from dj_digger import local_audio
    from dj_digger.models import Track
    from dj_digger.services.playback import track_waveform

    audio = io.BytesIO()
    with wave.open(audio, 'wb') as output:
        output.setparams((2, 2, 8000, 0, 'NONE', 'not compressed'))
        output.writeframes(b'\x00\x40' * 2 * 8000)
    whole = []
    source = SimpleNamespace(whole=lambda cancel: whole.append(1) or audio.getvalue())
    remote = Track('Remote', 'Artist', id=7)
    first = track_waveform(db, remote, source)
    assert len(first) == 1024 and max(first) > 0, 'computed here from the streamed audio'
    assert track_waveform(db, remote, source) == first
    assert len(whole) == 1, 'the second play reads the library'
    unfinished = Track('Unfinished', 'Artist', id=8)
    assert track_waveform(db, unfinished, SimpleNamespace(whole=lambda cancel: None)) == []
    assert db.waveform(unfinished.key, '') is None, 'nothing is kept for a stream that never completed'

    path = tmp_path / 'local.wav'
    path.write_bytes(b'one')
    decoded = []
    envelope = [5, 6]
    monkeypatch.setattr(local_audio, 'waveform', lambda source, cancel, **kw: decoded.append(source) or envelope)
    local = Track('Local', '', local_path=str(path), local_id='x')
    assert track_waveform(db, local, '', None) == envelope
    assert track_waveform(db, local, '', None) == envelope and len(decoded) == 1
    path.write_bytes(b'changed')
    track_waveform(db, local, '', None)
    assert len(decoded) == 2, 'a changed file is decoded again'
    # A row kept by 1.4.0-1.5.0 with colour bands gives its peaks without a new decode.
    db.save_waveform(local.key, signature(path), dict(peaks=[7, 8], bands=[[1, 2, 3], [4, 5, 6]]))
    assert track_waveform(db, local, '', None) == [7, 8] and len(decoded) == 2


def test_local_artwork_is_the_embedded_picture_else_a_cover_beside_the_file(tmp_path):
    from dj_digger.local_audio import artwork

    path = audio(tmp_path, 'plain.wav', 'pcm_s16le', 44100)
    assert artwork(path) is None
    (tmp_path / 'Cover.JPG').write_bytes(b'folder picture')
    assert artwork(path) == b'folder picture'
    picture = tmp_path / 'embedded.png'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=red:size=8x8', '-frames:v', '1', str(picture)], check=True)
    tagged = tmp_path / 'tagged.flac'
    made = subprocess.run(['ffmpeg', '-v', 'error', '-i', str(path), '-i', str(picture), '-map', '0', '-map', '1',
                           '-c:a', 'flac', '-c:v', 'copy', '-disposition:v', 'attached_pic', str(tagged)])
    if made.returncode:
        pytest.skip('FFmpeg cannot embed a picture here')
    assert artwork(tagged) == picture.read_bytes()


def test_the_label_is_the_picture_cut_to_a_circle_with_its_colours_untouched():
    pytest.importorskip('PySide6')
    from PySide6.QtCore import QBuffer, QByteArray
    from PySide6.QtGui import QColor, QImage

    from dj_digger.gui.artwork import label_image

    source = QImage(40, 20, QImage.Format_RGB32)
    source.fill(QColor(200, 30, 60))
    encoded = QByteArray()
    buffer = QBuffer(encoded)
    buffer.open(QBuffer.WriteOnly)
    source.save(buffer, 'PNG')
    url = label_image(bytes(encoded), 64)
    assert url.startswith('data:image/png;base64,')
    import base64
    label = QImage.fromData(base64.b64decode(url.split(',', 1)[1]))
    assert (label.width(), label.height()) == (64, 64)
    assert label.pixelColor(32, 32) == QColor(200, 30, 60)
    assert label.pixelColor(1, 1).alpha() == 0, 'outside the circle stays transparent'
    assert label_image(b'not a picture') == ''
    # The browser panel's cover: a small square JPEG, well under link.MAX_ARTWORK.
    from dj_digger.gui.artwork import BROWSER_PIXELS
    from dj_digger.webext.link import MAX_ARTWORK
    small = label_image(bytes(encoded), BROWSER_PIXELS, circle=False, jpeg=True)
    assert small.startswith('data:image/jpeg;base64,') and len(small) < MAX_ARTWORK
    square = QImage.fromData(base64.b64decode(small.split(',', 1)[1]))
    assert (square.width(), square.height()) == (BROWSER_PIXELS, BROWSER_PIXELS)


@pytest.mark.parametrize('fmt,codec', [('wav', 'pcm_s16le'), ('aiff', 'pcm_s16be'),
                                       ('flac', 'flac'), ('mp3', 'mp3')])
def test_explicit_format_keeps_playable_lossy_and_converts_lossless(tmp_path, db, fmt, codec):
    from dataclasses import asdict

    source = audio(tmp_path, 'source.aiff', 'pcm_s16be', 44100)
    mp3 = audio(tmp_path, 'original.mp3', 'libmp3lame', 44100)
    aac = audio(tmp_path, 'original.m4a', 'aac', 44100)
    plan = plan_export([source, mp3, aac], tmp_path, decks=['CDJ-3000'], requested_format=fmt)
    assert resume_plan({'plan': asdict(plan)}) == plan
    assert [i.action for i in plan.items] == ['copy' if fmt == 'aiff' else 'convert', 'copy', 'copy']
    assert set(plan.compatibility().values()) == {'compatible'}
    report = execute(plan, db)
    assert report['status'] == 'complete', report['results']
    target = probe(Path(plan.items[0].destination))
    assert (target['codec'], target['rate']) == (codec, 44100)
    for item in plan.items[1:]:
        assert Path(item.destination).read_bytes() == Path(item.source).read_bytes()
    if fmt == 'mp3':
        assert target['bit_rate'] == 320000
        assert plan_export([source], tmp_path, requested_format=fmt, mode='replace').items[0].action == 'exception'
    with pytest.raises(ValueError, match='CDJ-2000'):
        plan_export([source], tmp_path, decks=['CDJ-2000'], requested_format='flac')


def test_resuming_old_copy_journal_survives_repeat_cancellation(tmp_path, db):
    from threading import Event

    paths = [audio(tmp_path, name, 'pcm_s16le', 44100) for name in ('one.wav', 'two.wav')]
    plan = plan_export(paths, tmp_path)
    cancel = Event()
    execute(plan, db, cancel=cancel, report_progress=lambda stage, done, *_: done and cancel.set())
    record = db.media_operations()[plan.id]
    del record['plan']['requested_format']
    for item in record['plan']['items']:
        del item['output_format']
    db.record_media_operation(plan.id, record)
    legacy_plan = resume_plan(record)
    report = execute(legacy_plan, db, resume=True, cancel=cancel)
    assert report['status'] == 'cancelled' and report['missing'] == [str(paths[1])]
    assert execute(legacy_plan, db, resume=True)['status'] == 'complete'


@pytest.mark.parametrize(('fmt', 'codec', 'bits'), [('aiff', 'pcm_s24be', 24), ('mp3', 'flac', 24)])
def test_incompatible_mpeg2_copy_keeps_sample_count_after_upsampling(tmp_path, db, fmt, codec, bits):
    source = audio(tmp_path, 'mpeg2.mp3', 'libmp3lame', 22050)
    original = source.read_bytes()
    assert plan_export([source], tmp_path, decks=['CDJ-2000']).items[0].action == 'copy'
    plan = plan_export([source], tmp_path, decks=['CDJ-3000'], requested_format=fmt)
    assert plan.compatibility() == {'CDJ-3000': 'compatible'}
    report = execute(plan, db)
    assert report['status'] == 'complete', report['results']
    out = Path(plan.items[0].destination)
    params = probe(out)
    assert (params['codec'], params['rate'], params['bits']) == (codec, 44100, bits)
    assert export.pcm_summary(out)[1] == 2 * export.pcm_summary(source)[1]
    assert source.read_bytes() == original


def test_pcm_summary_measures_every_block_and_refuses_bad_samples(monkeypatch):
    import hashlib
    from array import array

    def summary(*blocks):
        data = [array('d', block).tobytes() for block in blocks]
        monkeypatch.setattr(export, 'pcm_blocks', lambda *args, **kwargs: iter(data))
        return export.pcm_summary('x'), hashlib.sha256(b''.join(data)).hexdigest()

    for blocks, samples, peak in [(([.25, -.5, .1], [.3]), 4, .5), (([-1.25], [1.5, 0]), 3, 1.5), (([0, 0],), 2, 0.0)]:
        result, digest = summary(*blocks)
        assert result == (digest, samples, peak) and type(result[2]) is float  # it is stored as JSON
    for bad, message in [(([0, float('nan')],), 'Non-finite'), (([.1], [float('-inf')]), 'Non-finite'), ((), 'Empty')]:
        with pytest.raises(MediaError, match=message):
            summary(*bad)


@pytest.mark.parametrize('failure', ['before_install', 'after_install', 'report'])
def test_copy_resumes_across_publication_boundaries(tmp_path, db, monkeypatch, failure):
    path = audio(tmp_path)
    plan = plan_export([path], tmp_path / 'out')
    target = Path(plan.items[0].destination)
    def fail(*args, **kwargs):
        raise OSError('interrupted')
    with monkeypatch.context() as patch:
        if failure == 'report':
            patch.setattr(export, 'write_json_atomic', fail)
            with pytest.raises(OSError, match='interrupted'):
                execute(plan, db)
        else:
            if failure == 'before_install':
                patch.setattr(export, 'install_new', fail)
            else:
                patch.setattr(db, 'finish_copy_item', fail)
            assert execute(plan, db)['status'] == 'partial'
    assert plan.id in db.media_operations(unfinished=True)
    record = db.copy_results(plan.id)[str(path)]
    assert record['status'] == ('complete' if failure == 'report' else 'prepared')
    if failure == 'after_install':
        data = target.read_bytes()
        target.write_bytes(b'foreign')
        assert execute(plan, db, resume=True)['status'] == 'partial'
        assert target.read_bytes() == b'foreign'
        target.write_bytes(data)
    assert execute(plan, db, resume=True)['status'] == 'complete'
    assert plan.id not in db.media_operations(unfinished=True)
    assert list(target.parent.glob('*.wav')) == [target]


def test_v4_journal_survives_backup_disconnect_and_repeated_resume(tmp_path):
    import json
    from contextlib import closing
    from dataclasses import asdict

    from dj_digger import schema
    from dj_digger.media import digest

    source = audio(tmp_path)
    plan = plan_export([source], tmp_path / 'drive')
    target = Path(plan.items[0].destination)
    target.parent.mkdir(parents=True)
    shutil.copyfile(source, target)
    report = dict(plan=asdict(plan), stage='copy', kind='copy',
                  results=[dict(source=str(source), status='complete', sha256=digest(target))])
    path = tmp_path / 'v4.db'
    with closing(sqlite3.connect(path)) as old:
        for sql in schema.DDL + schema.MEDIA_DDL + schema.WAVEFORM_DDL + schema.PLAYLIST_DDL:
            old.execute(sql)
        old.execute('PRAGMA user_version=4')
        old.execute('INSERT INTO media_operations VALUES(?,?)', (plan.id, json.dumps(report)))
        old.commit()
    db = Database(path)
    try:
        backup, = (tmp_path / 'backups').glob('*.db')
        with closing(sqlite3.connect(backup)) as old:
            assert old.execute('PRAGMA user_version').fetchone()[0] == 4
        missing = target.parent.with_name('disconnected')
        target.parent.rename(missing)
        with pytest.raises(MediaError, match='reconnect'):
            execute(plan, db, resume=True)
        assert not target.parent.exists()
        missing.rename(target.parent)
        assert execute(plan, db, resume=True)['results'] == report['results']
        assert 'results' not in db.media_operations()[plan.id]
    finally:
        db.close()


def test_bad_audio_link_leaves_other_folder_rows_available(tmp_path, db):
    (tmp_path / 'ok.wav').write_bytes(b'audio')
    (tmp_path / 'other.txt').write_bytes(b'text')
    make_symlink(tmp_path / 'bad.wav', Path('other.txt'))
    tracks, _, _, failures = LocalLibrary(db).page(tmp_path)
    assert [track.title for track in tracks] == ['ok'] and 'bad.wav' in failures[0]


def test_bulk_local_tracks_join_analysis_once_per_500_ids(tmp_path, db):
    from dj_digger.services.local_library import media_tracks
    sig = '[1,2,3,4,5]'
    ids = [db.register_media(str(tmp_path / f'{i}.wav'), sig)['id'] for i in range(501)]
    db.save_analysis(ids[0], sig, 'test', {'bpm': 60})
    db.set_media_manual(ids[0], {'bpm': 120})
    statements = []
    db._executor.submit(db._conn.set_trace_callback, statements.append).result()
    try:
        tracks = media_tracks(db, ids)
    finally:
        db._executor.submit(db._conn.set_trace_callback, None).result()
    reads = [sql for sql in statements if sql.startswith('SELECT')]
    assert len(tracks) == 501 and tracks[ids[0]].bpm == 120 and len(reads) == 2


def test_copy_journal_write_volume_scales_with_file_count(tmp_path, db, monkeypatch):
    import hashlib

    # Isolate the journal from decoder speed. Keep real publication, SQLite transactions and report I/O.
    def prepare_fixture(item, profile, target, cancel=None):
        target.write_bytes(b'audio')
        return {}
    monkeypatch.setattr(export, 'prepare', prepare_fixture)

    def measure(count):
        folder = tmp_path / str(count)
        checksum = hashlib.sha256(b'audio').hexdigest()
        items = tuple(export.Item(str(tmp_path / f'{i}.wav'), '[1,2,3,4,5]', checksum, str(folder / f'{i}.wav'),
                                  'copy', 16, 44100, '{}') for i in range(count))
        plan = export.ExportPlan(str(count), items, Profile(), 'copy', str(folder))
        size = 0
        def trace(sql):
            nonlocal size
            if ('copy_results' in sql or 'media_operations' in sql) and sql.startswith(('INSERT', 'UPDATE')):
                size += len(sql.encode())
        db._executor.submit(db._conn.set_trace_callback, trace).result()
        try:
            assert execute(plan, db)['status'] == 'complete'
        finally:
            db._executor.submit(db._conn.set_trace_callback, None).result()
        return size + (folder / 'dj-digger-report.json').stat().st_size

    # Count bytes, not time: doubling a small batch already distinguishes linear
    # writes from serializing all previous results after every file.
    small, large = measure(32), measure(64)
    assert 1.9 < large / small < 2.1, (small, large)


def test_playback_artwork_and_waveform_share_probe_until_file_changes(tmp_path, db, monkeypatch):
    import json

    from dj_digger import local_audio
    path = audio(tmp_path)
    track = LocalLibrary(db).register(path, inspect=True)
    cached = json.loads(db.media(track.local_id)['metadata_json'])
    probes = []
    def count(path, cancel=None):
        probes.append(path)
        return probe(path, cancel)
    monkeypatch.setattr(local_audio, 'probe', count)
    loaded = local_audio.prepare_local(track, cached)
    try:
        assert not local_audio.artwork(path, metadata=loaded.source.metadata)
        assert local_audio.waveform(path, metadata=loaded.source.metadata)
        assert probes == []
    finally:
        loaded.source.join()
    audio(tmp_path, 'new.wav', rate=44100).replace(path)
    loaded = local_audio.prepare_local(track, cached)
    try:
        assert probes == [path] and loaded.source.metadata['rate'] == 44100
    finally:
        loaded.source.join()


def test_analysis_octaves_follow_preferences_on_mixed_playlists(tmp_path, monkeypatch):
    from copy import deepcopy
    from dataclasses import replace

    from dj_digger.config import AppConfig
    from dj_digger.services.library import LibraryService
    from dj_digger.services.local_library import resolved_bpm
    from dj_digger.state import TrackState

    config = AppConfig(tmp_path / 'config.json')
    state = TrackState(tmp_path / 'mixed.db')
    db = state.db
    path = tmp_path / 'audio.wav'
    path.write_bytes(b'fixture')
    local = LocalLibrary(db).register(path)
    remote = Track('assigned', '', id=1, bpm=16)
    other = Track('provider', '', id=2, bpm=16)
    source = 'local-playlist:mixed'
    db.save_local_playlist(source, 'Mixed', [local, remote, other])
    state.set_local_file(remote.key, path)
    db.update_media_metadata(local.local_id, signature(path), {'tags': {'bpm': '16'}})
    library = LibraryService(state)
    monkeypatch.setattr(db, 'media_values', lambda *_: pytest.fail('per-row query'))

    def tempos():
        return [resolved_bpm(t, config) for t in library.load(source).tracks]

    assert tempos() == [16, 16, 16]  # tag
    db.save_analysis(local.local_id, signature(path), 'test', {'bpm': 16})
    assert tempos() == [64, 64, 16]
    tracks = library.load(source).tracks
    for track in (deepcopy(tracks[0]), replace(tracks[1], title='renamed')):
        for low, high, expected in ((128, 150, 128), (3, 4, 4), (90, 100, 16), (10, 20, 16)):
            config.analysis_bpm_min, config.analysis_bpm_max = low, high
            assert resolved_bpm(track, config) == expected
            assert track.bpm == 16
    config.analysis_bpm_min, config.analysis_bpm_max = 120, 150
    db.set_media_manual(local.local_id, {'bpm': 16})
    assert tempos() == [16, 16, 16]
    db.set_media_manual(local.local_id, {})
    assert tempos() == [128, 128, 16]
    for invalid in (-16, float('inf'), float('nan'), True, '16'):
        db.save_analysis(local.local_id, signature(path), 'test', {'bpm': invalid})
        assert tempos() == [16, 16, 16]  # invalid estimates fall back to the file tag
    db.close()


def test_export_source_names_collisions_stages_and_summary(tmp_path, db):
    from dj_digger.services.operations import OperationHandle

    folder = tmp_path / 'converted'
    folder.mkdir()
    (folder / 'CAFE\u0301').mkdir()
    (folder / 'café (2)').touch()
    source = audio(tmp_path, 'one.wav', 'pcm_s16le', 44100)
    converted = audio(tmp_path, 'two.flac', 'flac')
    missing = tmp_path / 'missing.wav'
    handle = OperationHandle('export')
    stages = []

    def report(*args):
        handle.report(*args)
        stages.append((handle.detail, handle.done, handle.total, handle.unit))

    plan = plan_export([source, source, converted, missing], folder, source_name='Cafe\u0301. ',
                       skipped=2, report_progress=report)
    assert Path(plan.folder) == folder / 'Café (3)'
    assert not Path(plan.folder).exists()
    assert plan.summary() == dict(copied=1, converted=1, formats={'wav': 1}, skipped=4,
                                  issues=[dict(source=str(missing), error=plan.items[-1].reason)])
    result = execute(plan, db, report_progress=report)
    assert result['status'] == 'partial'
    assert result['summary'] == plan.summary()
    assert stages == [(stage, i, 3, 'files') for stage in ('checking', 'writing') for i in range(4)]
    assert Path(plan_export([source], folder, source_name='Café').folder) == folder / 'Café (4)'
    assert Path(plan_export([source], folder).folder).name == tmp_path.name


@pytest.mark.parametrize('name', ['../a:b?*\\c\0.', '..', 'AUX .test', 'LPT²', '🎶' * 100],
                         ids=['separators', 'parent', 'reserved', 'reserved-unicode', 'long'])
def test_export_portable_folder_names(tmp_path, name):
    leaf = export.portable(name)
    assert leaf not in ('', '.', '..', 'AUX .test', 'LPT²')
    assert leaf == leaf.rstrip('. ') and len(leaf.encode()) <= 180
    assert not set('/\\:?*\0') & set(leaf)


def test_export_never_follows_ancestor_or_occupied_destination(tmp_path, db):
    source = audio(tmp_path)
    outside = tmp_path / 'outside'
    outside.mkdir()
    alias = make_symlink(tmp_path / 'alias', outside, target_is_directory=True)
    with pytest.raises(MediaError):
        plan_export([source], alias / 'converted')
    plan = plan_export([source], tmp_path, source_name='alias')
    assert Path(plan.folder).name == 'alias (2)'
    make_symlink(Path(plan.folder), outside, target_is_directory=True)
    with pytest.raises(FileExistsError):
        execute(plan, db)
    assert not list(outside.iterdir())
    assert plan.id not in db.media_operations()


def test_export_resume_requires_original_folder_even_when_empty(tmp_path, db):
    from threading import Event

    source = audio(tmp_path)
    base = tmp_path / 'converted'
    plan = plan_export([source], base, source_name='Techno')
    cancel = Event()
    cancel.set()
    assert execute(plan, db, cancel=cancel)['status'] == 'cancelled'
    saved = resume_plan(db.media_operations()[plan.id])
    with pytest.raises(MediaError, match='No matching trusted journal'):
        execute(replace(saved, folder=str(tmp_path / 'elsewhere')), db, resume=True)
    folder = Path(saved.folder)
    moved = folder.rename(base / 'moved')
    folder.mkdir()
    with pytest.raises(MediaError, match='reconnect'):
        execute(saved, db, resume=True)
    assert not list(folder.iterdir())
    folder.rmdir()
    moved.rename(folder)
    original = base.rename(tmp_path / 'mounted')
    make_symlink(base, original, target_is_directory=True)
    with pytest.raises(MediaError, match='reconnect'):
        execute(saved, db, resume=True)
    base.unlink()
    original.rename(base)
    assert execute(saved, db, resume=True)['status'] == 'complete'
    assert list(base.iterdir()) == [folder]


def test_export_detects_destination_detached_after_review(tmp_path, db):
    mount = tmp_path / 'usb'
    mount.mkdir()
    plan = plan_export([audio(tmp_path)], mount / 'converted')
    mount.rename(tmp_path / 'detached')
    with pytest.raises(MediaError, match='reconnect'):
        execute(plan, db)
    assert not mount.exists()


def test_export_legacy_uuid_folder_resumes_without_new_name_or_identity(tmp_path, db):
    from dataclasses import asdict, replace

    source = audio(tmp_path)
    folder = tmp_path / 'dj-digger-abcd1234abcd'
    folder.mkdir()
    plan = plan_export([source], tmp_path)
    raw = asdict(replace(plan, folder=str(folder), items=(replace(plan.items[0], destination=str(folder / source.name)),)))
    del raw['skipped'], raw['destination_identity']
    db.record_media_operation(plan.id, dict(plan=raw, stage='copy', kind='copy'))
    legacy = resume_plan(db.media_operations()[plan.id])
    assert execute(legacy, db, resume=True)['status'] == 'complete'
    assert (folder / source.name).is_file()
    assert not Path(plan.folder).exists()


def test_export_resume_refuses_nested_link_and_report_link(tmp_path, db):
    from threading import Event

    nested = tmp_path / 'nested'
    nested.mkdir()
    source = audio(nested, 'a.wav', 'pcm_s16le', 44100)
    other = audio(tmp_path, 'b.wav', 'pcm_s16le', 44100)
    plan = plan_export([source, other], tmp_path / 'converted')
    folder = Path(plan.folder)
    cancel = Event()
    cancel.set()
    execute(plan, db, cancel=cancel)
    outside = tmp_path / 'outside'
    outside.mkdir()
    make_symlink(folder / 'nested', outside, target_is_directory=True)
    result = execute(plan, db, resume=True)
    assert result['status'] == 'partial'
    assert result['missing'] == [str(source)]
    assert not list(outside.iterdir())
    report = folder / 'dj-digger-report.json'
    report.unlink()
    make_symlink(report, other)
    original = other.read_bytes()
    with pytest.raises(MediaError):
        execute(plan, db, resume=True)
    assert report.is_symlink() and other.read_bytes() == original


@pytest.mark.parametrize('kind', ['file-first', 'directory-first', 'occupied-hash'])
def test_export_reserves_portable_names(tmp_path, db, kind):
    import hashlib

    first = audio(tmp_path, 'a.wav', 'pcm_s16le', 44100)
    if kind == 'occupied-hash':
        other = audio(tmp_path, ' a.wav', 'pcm_s16le', 44100)
        suffix = hashlib.sha256(str(other).encode()).hexdigest()[:12]
        paths = [first, audio(tmp_path, f'a-{suffix}.wav', 'pcm_s16le', 44100), other]
    else:
        folder = tmp_path / ' a.wav'
        folder.mkdir()
        paths = [first, audio(folder, 'b.wav', 'pcm_s16le', 44100)]
        if kind == 'directory-first':
            paths.reverse()
    plan = plan_export(paths, tmp_path / 'out')
    assert execute(plan, db)['status'] == 'complete'
    for item in plan.items:
        assert Path(item.destination).read_bytes() == first.read_bytes()


@pytest.mark.parametrize('mutation', ['target-link', 'original-link', 'hard-link', 'directory', 'third-file', 'content'])
def test_replacement_preserves_ambiguous_files(tmp_path, db, mutation):
    folder = tmp_path / 'album'
    folder.mkdir()
    source = audio(folder, 'source.flac', 'flac')
    item, staged, media_id = replacement(db, source, 'wav')
    target = Path(item.destination)
    assert source != target
    backup = tmp_path / 'moved'

    def change():
        original, = folder.glob('*.original')
        if mutation.endswith('-link') and mutation != 'hard-link':
            path = original if mutation == 'original-link' else target
            path.rename(backup)
            make_symlink(path, backup)
        elif mutation == 'hard-link':
            backup.hardlink_to(target)
        elif mutation == 'directory':
            folder.rename(backup)
            folder.mkdir()
            for path in backup.iterdir():
                path.rename(folder / path.name)
        elif mutation == 'third-file':
            source.write_bytes(b'foreign')
        else:
            target.write_bytes(b'foreign')

    def at_stage(stage):
        if stage == 'installed':
            change()

    with pytest.raises(MediaError):
        replace_one(db, media_id, item, staged, failpoint=at_stage)
    assert recover(db)
    assert list(folder.glob('*.original'))
    assert db.media(media_id)['path'] == str(source)
    if mutation == 'third-file':
        assert source.read_bytes() == b'foreign'


@pytest.mark.parametrize('legacy', [False, True])
def test_replacement_restart_after_sqlite_commit(tmp_path, db, monkeypatch, legacy):
    source = audio(tmp_path, 'source.flac', 'flac')
    item, staged, media_id = replacement(db, source, 'wav')
    target = Path(item.destination)
    write = db.record_media_operation

    def interrupt(operation, record):
        if record['stage'] == 'committed':
            raise InterruptedError
        if legacy:
            record = {k: v for k, v in record.items() if k not in ('folder_identity', 'original_id', 'result_id')}
        write(operation, record)

    with monkeypatch.context() as patch:
        patch.setattr(db, 'record_media_operation', interrupt)
        with pytest.raises(InterruptedError):
            replace_one(db, media_id, item, staged)
    assert db.media(media_id)['path'] == str(target)
    assert list(tmp_path.glob('*.original'))
    assert recover(db) == []
    assert not db.media_operations(unfinished=True)
    assert not list(tmp_path.glob('*.original'))
    assert target.is_file() and not source.exists()


def test_replacement_refuses_linked_parent_and_swapped_review_folder(tmp_path, db):
    folder = tmp_path / 'album'
    folder.mkdir()
    source = audio(folder)
    alias = make_symlink(tmp_path / 'alias', folder, target_is_directory=True)
    with pytest.raises(MediaError):
        plan_export([alias / source.name], tmp_path, mode='replace')
    plan = plan_export([source], folder, mode='replace')
    folder.rename(tmp_path / 'saved')
    folder.mkdir()
    (tmp_path / 'saved' / source.name).rename(source)
    assert execute(plan, db)['status'] == 'partial'
    assert list(folder.iterdir()) == [source]
    assert not db.media_operations()


@pytest.mark.parametrize('change', ['none', 'substitute', 'database'])
def test_replacement_restart_after_restoring_name(tmp_path, db, monkeypatch, change):
    source = audio(tmp_path)
    item, staged, media_id = replacement(db, source)
    db.set_media_manual(media_id, {'key': 'D'})
    db.save_analysis(media_id, item.signature, 'test', {'bpm': 128})
    db.save_waveform('local:' + media_id, item.signature, [1, 2])

    def stop(stage):
        if stage == 'original_saved':
            raise InterruptedError

    with pytest.raises(InterruptedError):
        replace_one(db, media_id, item, staged, failpoint=stop)

    def interrupted(folder):
        raise SystemExit

    with monkeypatch.context() as patch:
        patch.setattr(export, 'fsync_directory', interrupted)
        with pytest.raises(SystemExit):
            recover(db)
    if change == 'substitute':
        source.rename(tmp_path / 'kept.wav')
        shutil.copyfile(tmp_path / 'kept.wav', source)
    elif change == 'database':
        db.relocate_media(media_id, str(source), str(tmp_path / 'other.wav'), item.signature, item.signature)
    if change != 'none':
        assert recover(db) and db.media_operations(unfinished=True)
        assert db.media(media_id)['signature'] == item.signature
    else:
        assert recover(db) == recover(db) == []
        assert db.media(media_id)['signature'] == signature(source)
        assert db.media_values(media_id)['signature'] == signature(source)
        assert 'D' in db.media_values(media_id)['manual_json']
        assert db.waveform('local:' + media_id, signature(source)) == [1, 2]
    assert staged.is_file()


@pytest.mark.parametrize('case', ['prepared', 'installed', 'before-prepared', 'legacy', 'extra',
                                  'substitute', 'changed', 'folder', 'link', 'hardlink', 'foreign-target', 'redirect', 'folder-link',
                                  'source-during-cleanup'])
def test_replacement_scratch_ownership(tmp_path, db, monkeypatch, case):
    source = audio(tmp_path)
    plan = plan_export([source], tmp_path, mode='replace')
    write = db.record_media_operation

    def stop(operation, record):
        if case == 'before-prepared' and record['stage'] == 'prepared':
            raise SystemExit
        write(operation, record)
        if record['stage'] == ('installed' if case in ('installed', 'foreign-target') else 'prepared'):
            raise SystemExit

    with monkeypatch.context() as patch:
        patch.setattr(db, 'record_media_operation', stop)
        with pytest.raises(SystemExit):
            execute(plan, db)
    (operation, record), = db.media_operations().items()
    result = Path(record['result'])
    folder = result.parent
    if case == 'legacy':
        record.pop('working_identity', None)
        write(operation, record)
    elif case == 'extra':
        (folder / 'other').write_bytes(b'other')
    elif case in ('substitute', 'link'):
        kept = result.rename(tmp_path / 'kept.wav')
        if case == 'link':
            make_symlink(result, kept)
        else:
            shutil.copyfile(kept, result)
    elif case == 'hardlink':
        (tmp_path / 'kept.wav').hardlink_to(result)
    elif case == 'changed':
        result.write_bytes(b'foreign')
    elif case == 'redirect':
        other = tmp_path / 'other'
        other.mkdir()
        record['result'] = str(other / result.name)
        record['working_identity'] = [str(other), other.stat().st_dev, other.stat().st_ino]
        write(operation, record)
    elif case in ('folder', 'folder-link'):
        moved = folder.rename(tmp_path / 'moved')
        if case == 'folder-link':
            make_symlink(folder, moved, target_is_directory=True)
        else:
            folder.mkdir()
    elif case == 'foreign-target':
        source.write_bytes(b'foreign')
    elif case == 'source-during-cleanup':
        digest = export.digest

        def change_during_hash(path):
            if path == result:
                source.rename(tmp_path / 'saved.wav')
            return digest(path)

        monkeypatch.setattr(export, 'digest', change_during_hash)
        assert recover(db)
        assert result.is_file()
        return
    if case in ('prepared', 'installed'):
        assert recover(db) == []
        assert not folder.exists()
    elif case == 'legacy':
        assert recover(db) == []
        assert result.is_file()
    else:
        before = {p: p.read_bytes() for p in tmp_path.rglob('*') if p.is_file() and not p.name.startswith('library.db')}
        assert recover(db)
        assert folder.is_dir()
        if case == 'redirect':
            assert other.is_dir()
        assert all(p.read_bytes() == data for p, data in before.items())


@pytest.mark.parametrize('case', ['extra', 'extra-cancel', 'cancel', 'substitute', 'same', 'hardlink', 'link',
                                  'legacy', 'resume-swap', 'resume-hardlink', 'resume-folder', 'resume-link'])
def test_copy_checkpoints_protect_foreign_entries(tmp_path, db, monkeypatch, case):
    from threading import Event

    from dj_digger.media import digest

    source = audio(tmp_path, 'track.wav', 'pcm_s16le', 44100)
    plan = plan_export([source], tmp_path / 'out')
    item, = plan.items
    assert item.action == 'copy'
    target = Path(item.destination)
    stop = Event()
    checkpoint = db.record_copy_result

    def intercept(operation, row):
        if row['status'] != 'prepared':
            return checkpoint(operation, row)
        if case == 'legacy':
            row = {k: v for k, v in row.items() if k not in ('working_identity', 'result_signature')}
        checkpoint(operation, row)
        path = Path(row['temporary'])
        if case.startswith('extra'):
            (path.parent / 'extra').write_bytes(b'other')
        if case in ('substitute', 'same', 'link'):
            moved = path.rename(tmp_path / 'kept.wav')
            if case == 'link':
                make_symlink(path, moved)
            else:
                path.write_bytes(b'other' if case == 'substitute' else moved.read_bytes())
        if case == 'hardlink':
            (tmp_path / 'alias').hardlink_to(path)
        if case in ('cancel', 'extra-cancel', 'legacy') or case.startswith('resume-'):
            stop.set()

    with monkeypatch.context() as patch:
        patch.setattr(db, 'record_copy_result', intercept)
        first = execute(plan, db, cancel=stop)
    row = db.copy_results(plan.id)[str(source)]
    if case.startswith('extra'):
        extra, = target.parent.glob('.dj-digger-*/extra')
        assert extra.read_bytes() == b'other'
    if stop.is_set():
        assert first['status'] == 'cancelled' and not target.exists()
        path = Path(row['temporary'])
        assert digest(path) == item.sha256
        if case == 'resume-folder':
            moved = path.parent.rename(tmp_path / 'moved')
            path.parent.mkdir()
            (moved / path.name).rename(path)
        elif case == 'resume-swap':
            kept = path.rename(tmp_path / 'kept.wav')
            shutil.copyfile(kept, path)
        elif case == 'resume-hardlink':
            (tmp_path / 'alias').hardlink_to(path)
        elif case == 'resume-link':
            kept = path.rename(tmp_path / 'kept.wav')
            make_symlink(path, kept)
        source.rename(tmp_path / 'offline.wav')
        first = execute(plan, db, resume=True)
    if case in ('cancel', 'extra', 'extra-cancel', 'legacy'):
        assert first['status'] == 'complete' and digest(target) == item.sha256
        assert not db.media_operations(unfinished=True)
        assert not set(first['results'][0]) & {'temporary', 'result_signature', 'working_identity', 'parent_id'}
        if case.startswith('extra'):
            assert extra.read_bytes() == b'other'
    else:
        assert first['status'] == 'partial'
        assert db.media_operations(unfinished=True) and not target.exists() and not target.is_symlink()
        assert Path(row['temporary']).exists()


@pytest.mark.parametrize('mode', ['copy', 'replace'])
@pytest.mark.parametrize('when', ['before', 'after', 'swap', 'extra'])
def test_cancel_before_prepared_keeps_original_and_foreign_files(tmp_path, db, monkeypatch, mode, when):
    from threading import Event

    source = audio(tmp_path)
    plan = plan_export([source], tmp_path / 'out', mode=mode)
    item, = plan.items
    stop = Event()
    original = export.prepare
    paths = []

    def interrupted(item, profile, target, *, cancel):
        paths.append(target)
        if when == 'before':
            stop.set()
        result = original(item, profile, target, cancel=cancel)
        if when == 'swap':
            target.rename(tmp_path / 'kept.wav')
            target.write_bytes(b'other')
        if when == 'extra':
            (target.parent / 'extra').write_bytes(b'other')
        stop.set()
        return result

    monkeypatch.setattr(export, 'prepare', interrupted)
    report = execute(plan, db, cancel=stop)
    assert report['status'] == 'cancelled'
    assert signature(source) == item.signature
    path, = paths
    if when == 'swap':
        assert path.read_bytes() == b'other'
    elif when == 'extra':
        assert (path.parent / 'extra').read_bytes() == b'other'
        if mode == 'replace':
            assert path.is_file() and db.media_operations(unfinished=True)
    else:
        assert not path.parent.exists()
        if mode == 'replace':
            assert not db.media_operations(unfinished=True)
            assert recover(db) == []
    if mode == 'copy':
        assert not Path(item.destination).exists()


def test_cancel_partial_copy_keeps_neighbour(tmp_path, db, monkeypatch):
    from threading import Event

    source = audio(tmp_path, 'track.wav', 'pcm_s16le', 44100)
    plan = plan_export([source], tmp_path / 'out')
    stop = Event()
    prepare_copy = export._prepare_copy

    def stop_after_create(item, source, target, cancel):
        (target.parent / 'extra').write_bytes(b'other')
        stop.set()
        return prepare_copy(item, source, target, cancel)

    monkeypatch.setattr(export, '_prepare_copy', stop_after_create)
    assert execute(plan, db, cancel=stop)['status'] == 'cancelled'
    folder, = Path(plan.folder).glob('.dj-digger-*')
    assert list(folder.iterdir()) == [folder / 'extra']
    assert (folder / 'extra').read_bytes() == b'other'


@pytest.mark.parametrize('external', [False, True])
def test_rename_keeps_live_file_decisions_and_rejects_stale_matches(tmp_path, external):
    from dj_digger.models import GOT, PLAYED, SKIP
    from dj_digger.state import FileMatch, TrackState

    state = TrackState(tmp_path / 'state.db')
    library = LocalLibrary(state.db, state=state)
    old = tmp_path / 'song.wav'
    old.write_bytes(b'fixture')
    track = library.register(old)
    state.set_many([('42', GOT)], 'A', files={'42': str(old)})
    state.set_local_file('43', old)
    state.set('42', SKIP, 'B')
    before = {key: state.observe_file(key) for key in ('42', '43')}
    if external:
        new = old.rename(tmp_path / 'new.wav')
        assert library.register(new).local_id == track.local_id
    else:
        new = library.rename(track, 'new')
    for key, observed in before.items():
        current = state.observe_file(key)
        assert current.path == str(new) and current.revision > observed.revision
        assert current.manual == observed.manual
    state.apply_file_matches([FileMatch('43', str(old), True, False, before['43'].revision)])
    changed = state.set('42', PLAYED, 'A')
    assert state.get('42', 'A') == PLAYED
    assert state.db.all_track_local_files() == {'42': str(new), '43': str(new)}
    assert state.undo(changed)
    state.db.close()
    reopened = TrackState(tmp_path / 'state.db')
    assert reopened.get('42', 'A') == GOT and reopened.get('42', 'B') == SKIP
    assert reopened.is_manual('42') and not reopened.is_manual('43')
    assert reopened.db.all_track_local_files() == {'42': str(new), '43': str(new)}


@pytest.mark.parametrize('conflict', ['missing-indexed', 'hardlink', 'symlink'])
def test_rename_refuses_another_identity_or_directory_entry(tmp_path, db, library, conflict):
    old, new = tmp_path / 'old.wav', tmp_path / 'new.wav'
    track = indexed(library, old, b'old')
    if conflict == 'missing-indexed':
        other = indexed(library, new, b'other')
        db.set_media_manual(other.local_id, {'bpm': 128})
        library.delete_many([(other.local_id, new, signature(new))])
    elif conflict == 'symlink':
        make_symlink(new, old)
    else:
        new.hardlink_to(old)
        track = library.register(old)  # Link creation changes ctime.
    with pytest.raises(MediaError, match='already exists'):
        library.rename(track, 'new')
    assert old.read_bytes() == b'old' and db.media(track.local_id)['path'] == str(old)
    if conflict == 'missing-indexed':
        assert not new.exists() and not db.media(other.local_id)['available']
        assert media_track(db, db.media(other.local_id)).bpm == 128
    else:
        assert new.samefile(old) and new.is_symlink() == (conflict == 'symlink')


def test_rename_never_overwrites_a_concurrent_destination(tmp_path, db, library, monkeypatch):
    import os

    old, new = tmp_path / 'old.wav', tmp_path / 'new.wav'
    track = indexed(library, old, b'old')

    def unsupported(*args):
        new.write_bytes(b'other')
        raise OSError('no hardlinks')

    monkeypatch.setattr(os, 'link', unsupported)
    with pytest.raises(MediaError, match='already exists'):
        library.rename(track, 'new')
    assert old.read_bytes() == b'old' and new.read_bytes() == b'other'
    assert db.media(track.local_id)['path'] == str(old)


def test_rename_can_change_only_letter_case(tmp_path, db, library):
    old = tmp_path / 'song.wav'
    track = indexed(library, old, b'old')
    new = library.rename(track, 'Song')
    assert new.name == 'Song.wav' and new.read_bytes() == b'old'
    assert db.media(track.local_id)['path'] == str(new)


def test_local_header_work_does_not_multiply_members_by_removed_keys(db, tmp_path):
    ids = [db.register_media(str(tmp_path / f'{i}.wav'), '[1,2]')['id'] for i in range(256)]

    def steps(size):
        source = 'local-playlist:many'
        db.save_local_playlist(source, 'Many', ids[:size] * 2, preserve_duplicates=True)
        db.set_removed_tracks(source, db.crate_generation(source),
                              ['local:' + key for key in ids[:size // 2]], True)
        ticks = 0

        def tick():
            nonlocal ticks
            ticks += 1
            return 0

        db._executor.submit(db._conn.set_progress_handler, tick, 100).result()
        try:
            header, = db.list_crate_headers()
        finally:
            db._executor.submit(db._conn.set_progress_handler, None, 0).result()
        assert header['media_count'] == header['count'] == size
        db.delete_crate(source)
        return ticks

    # Count VM work, not wall time. A fourfold input permits ample margin for sorting.
    assert steps(256) < 8 * steps(64)


def test_hydrating_a_media_track_decodes_metadata_once(db, tmp_path, monkeypatch):
    import json

    record = db.register_media(str(tmp_path / 'song.wav'), '[1,2]')
    metadata = {'tags': {'artist': 'Artist', 'bpm': '128', 'genre': 'House'}}
    assert db.update_media_metadata(record['id'], record['signature'], metadata)
    row = db.media_many([record['id']])[record['id']]
    loads = json.loads
    decoded = []

    def observe(data):
        if data == row['metadata_json']:
            decoded.append(data)
        return loads(data)

    monkeypatch.setattr(json, 'loads', observe)
    track = media_track(db, row)
    assert (track.artist, track.bpm, track.genre) == ('Artist', 128, 'House')
    assert len(decoded) == 1


def test_external_move_to_another_indexed_path_is_a_single_folder_error(tmp_path):
    from dj_digger.models import GOT
    from dj_digger.state import TrackState

    state = TrackState(tmp_path / 'state.db')
    db = state.db
    library = LocalLibrary(db, state=state)
    first, second, remaining = (tmp_path / name for name in ('a.wav', 'b.wav', 'z.wav'))
    a, b = indexed(library, first), indexed(library, second, b'another file')
    remaining.write_bytes(b'unrelated')
    db.set_media_manual(a.local_id, {'bpm': 127})
    db.set_media_manual(b.local_id, {'bpm': 137})
    state.set_many([('42', GOT), ('43', GOT)], 'A', files={'42': str(first), '43': str(second)})
    before = [state.observe_file(k) for k in ('42', '43')]
    saved = first.rename(tmp_path / 'original.saved')
    second.rename(first)
    tracks, _, total, failures = library.page(tmp_path)
    assert total == 2 and [t.local_path for t in tracks] == [str(remaining)]
    assert len(failures) == 1 and failures[0].startswith('a.wav:') and 'already exists' in failures[0]
    assert [state.observe_file(k) for k in ('42', '43')] == before
    assert db.all_track_local_files() == {'42': str(first), '43': str(second)}
    assert db.manual_files() == {'42', '43'}
    for track, path, bpm in ((a, first, 127), (b, second, 137)):
        row = db.media(track.local_id)
        assert row['path'] == str(path) and media_track(db, row).bpm == bpm
    assert saved.read_bytes() == b'original' and first.read_bytes() == b'another file'
    assert remaining.read_bytes() == b'unrelated'


@pytest.mark.parametrize('fault', [
    'media_files', 'track_local_files', 'commit', 'reuse', 'reuse_live', 'reuse_offline', 'reuse_second', 'links',
])
def test_rename_database_failure_preserves_the_file_and_manual_assignment(tmp_path, fault):
    from contextlib import closing

    from dj_digger.models import GOT, NEW, SKIP
    from dj_digger.state import TrackState

    late = fault not in ('media_files', 'track_local_files')
    # In the current session encounter the substitute before seeing the moved file.
    old = tmp_path / ('first.wav' if fault == 'reuse_live' else 'old.wav')
    new = tmp_path / 'new.wav'
    old.write_bytes(b'original')
    state = TrackState(tmp_path / 'state.db')
    db = state.db
    library = LocalLibrary(db, state=state)
    track = library.register(old)
    db.set_media_manual(track.local_id, {'bpm': 127, 'artist': 'Original', 'key': 'Am'})
    db.save_local_playlist('local-playlist:L', 'L', [track])
    state.set_many([('42', GOT)], 'A', files={'42': str(old)})
    state.set('42', SKIP, 'B')
    state.set(track.key, SKIP, 'local-playlist:L')
    before = state.observe_file('42')
    with closing(sqlite3.connect(db.path)) as conn:
        if late:
            conn.executescript("""
                CREATE TABLE deferred (id TEXT REFERENCES media_files(id) DEFERRABLE INITIALLY DEFERRED);
                CREATE TRIGGER blocked AFTER UPDATE OF path ON media_files
                BEGIN INSERT INTO deferred VALUES ('missing'); END;
            """)
        else:
            conn.execute(f"""CREATE TRIGGER blocked BEFORE UPDATE ON {fault}
                             BEGIN SELECT RAISE(ABORT, 'fixture'); END""")
        with pytest.raises(sqlite3.IntegrityError, match='FOREIGN KEY' if late else 'fixture'):
            library.rename(track, 'new')
        conn.execute('DROP TRIGGER blocked')
        if late:
            conn.execute('DROP TABLE deferred')
    assert db.media(track.local_id)['path'] == str(old)
    if late:
        from dj_digger.services.local_library import media_tracks
        from dj_digger.state import FileMatch
        assert not db.all_track_local_files()
        if fault == 'reuse':
            assert media_track(db, db.media(track.local_id)).local_path is None
        assert state.observe_file('42').path is None
        assert media_tracks(db, [track.local_id])[track.local_id].local_path is None
        matches = [FileMatch('42', str(old), True, False, before.revision),
                   FileMatch('candidate', str(old), True, False, 0)]
        assert state.apply_file_matches(matches) == {'42': None, 'candidate': None}
        assert db.all_track_local_files(include_pending=True) == {'42': str(old)}
    else:
        assert db.all_track_local_files() == {'42': str(old)}
        assert state.observe_file('42') == before
    if late:
        # The file already moved. Do not risk overwriting a third party's file by undoing it.
        assert not old.exists() and new.read_bytes() == b'original'
        if fault.startswith('reuse'):
            old.write_bytes(b'unrelated')
        if fault == 'reuse_offline':
            new.rename(tmp_path / 'offline')
        if fault == 'reuse_second':
            with closing(Database(db.path)) as second:
                assert second.all_track_local_files()['42'] == str(new)
            assert library.register(old).local_id != track.local_id
            assert state.local_file('42') == str(new)
            assert state.observe_file('42').revision > before.revision
        elif fault == 'links':
            alias = tmp_path / 'alias.wav'
            alias.hardlink_to(new)
            for path in (new, alias):
                with pytest.raises(MediaError):
                    library.register(path)
                assert not db.media_many([str(path)], by_path=True)
                assert state.local_file('42') is None
            assert new.read_bytes() == alias.read_bytes() == b'original'
            alias.unlink()
        elif fault != 'reuse_live':
            db.close()
            state = TrackState(tmp_path / 'state.db')
            library = LocalLibrary(state.db, state=state)
            state.observe_file('42')
    else:
        assert old.read_bytes() == b'original' and not new.exists()
        new.write_bytes(b'other')
    if fault == 'reuse_offline':
        assert recover(state.db) == []
        assert not state.local_file('42')
        assert not state.db.load_local_playlist('local-playlist:L', as_record=True).tracks[0].local_path
        assert state.is_manual('42') and state.get('42', 'A') == GOT
        assert state.db.media(track.local_id)['signature'] != signature(old)
        assert library.page(tmp_path)[3]
        assert old.read_bytes() == b'unrelated'
        (tmp_path / 'offline').rename(new)
    tracks, _, _, failures = library.page(tmp_path)
    assert not failures
    same, = [t for t in tracks if t.local_id == track.local_id]
    assert same.bpm == 127 and Path(same.local_path).read_bytes() == b'original'
    assert state.is_manual('42') and state.local_file('42') == same.local_path
    assert state.db.all_track_local_files() == {'42': same.local_path}
    if fault.startswith('reuse'):
        other, = [t for t in tracks if t.local_path == str(old)]
        assert other.local_id != same.local_id and not other.bpm
        assert old.read_bytes() == b'unrelated'
        assert (same.artist, same.key_signature) == ('Original', 'Am')
        assert state.db.load_local_playlist('local-playlist:L', as_record=True).tracks[0].local_path == str(new)
        assert state.get(track.key, 'local-playlist:L') == SKIP
        assert state.get(other.key, 'local-playlist:L') == NEW
        assert state.get('42', 'A') == GOT and state.get('42', 'B') == SKIP
        cleared = state.set('42', NEW, 'B')
        assert state.get('42', 'B') == GOT and state.undo(cleared)
        assert state.undo(state.detach(['42']))
        assert state.get('42', 'B') == SKIP and state.local_file('42') == str(new)
        assert recover(state.db) == []
    if not late:
        assert new.read_bytes() == b'other'
        assert library.rename(track, 'retry').read_bytes() == b'original'


def test_rename_does_not_unlink_a_substitute_after_link_creation(tmp_path, db, library, monkeypatch):
    import os

    old, new = tmp_path / 'old.wav', tmp_path / 'new.wav'
    track = indexed(library, old)
    db.set_track_local_file('42', str(old))
    link = os.link

    def substitute(source, target):
        link(source, target)
        source.rename(tmp_path / 'saved.wav')
        source.write_bytes(b'substitute')

    monkeypatch.setattr(os, 'link', substitute)
    with pytest.raises(MediaError, match='changed since selection'):
        library.rename(track, 'new')
    assert old.read_bytes() == b'substitute'
    assert new.read_bytes() == (tmp_path / 'saved.wav').read_bytes() == b'original'
    assert db.media(track.local_id)['path'] == str(old)
    assert not db.all_track_local_files()
    assert db.all_track_local_files(include_pending=True) == {'42': str(old)}


def test_rename_rechecks_its_journal_after_another_database_opens(tmp_path, db, library, monkeypatch):
    old = tmp_path / 'old.wav'
    track = indexed(library, old)
    finish = db._finish_rename

    def concurrent_open(*args):
        Database(db.path).close()
        return finish(*args)

    monkeypatch.setattr(db, '_finish_rename', concurrent_open)
    with pytest.raises(MediaError):
        library.rename(track, 'new')
    assert old.read_bytes() == b'original'
    assert not (tmp_path / 'new.wav').exists()


@pytest.mark.parametrize('bad', [{'target': None}, {'target': 'old', 'source': 'stale'}])
def test_broken_rename_journal_fails_closed_for_that_file_only(tmp_path, db, bad):
    old = tmp_path / 'old.wav'
    track = indexed(LocalLibrary(db), old)
    db.record_media_operation('rename:' + track.local_id, bad)
    old.write_bytes(b'new')
    other = Database(db.path)
    try:
        with pytest.raises(MediaError):
            other.register_media(str(old), signature(old))
        assert other.register_media('other', '[1,2]')
        assert recover(other) == []
    finally:
        other.close()
