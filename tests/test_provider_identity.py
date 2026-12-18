from types import SimpleNamespace

import pytest

from dj_digger import links
from dj_digger.models import Crate, Track, track_key
from dj_digger.services.collection import CollectionService
from dj_digger.services.downloads import acquisition_download_link, downloadable
from dj_digger.services.library import LibraryService
from dj_digger.services.soundcloud_playlists import pending_sync
from dj_digger.state import TrackState


def remote(provider, identifier="1"):
    return Track("Song", f"https://example.org/{identifier}", provider=provider,
                 provider_track_id=identifier, isrc="same", album="Album", version="Edit")


def test_provider_keys_capabilities_and_summary(tmp_path):
    track = remote("spotify")
    assert track.key == "spotify:1" != remote("tidal").key
    assert remote("youtube_music").key == remote("youtube").key == "youtube:1"
    assert Track("SC", "", id=1).key == "1"
    assert Track("Local", "", local_id="1").key == "local:1"
    with pytest.raises(ValueError):
        remote("spotify", "")
    with pytest.raises(ValueError):
        Track("Song", "", id=1, provider="spotify", provider_track_id="1")
    track.downloadable = track.has_downloads_left = True
    assert not track.capabilities.playback and not track.capabilities.download
    assert not downloadable(track, "https://example.org/gate")
    assert not acquisition_download_link(track, [])
    track.local_path = "file.wav"
    assert track.capabilities.playback and track.capabilities.analysis and track.capabilities.export
    identifier = "a" * 22
    track = Track("Song", f"https://open.spotify.com/track/{identifier}",
                  provider="spotify", provider_track_id=identifier, local_path="file.wav")
    path = links.export_records(links.categorise(track), "json", tmp_path / "summary.json")
    assert links.load_summary(path)[0].track.key == track.key


def test_namespaced_aliases_duplicates_mixed_members_and_partial_refresh(tmp_path):
    state = TrackState(tmp_path / "db")
    db = state.db
    library = LibraryService(state)
    service = CollectionService(lambda: db)
    sc = Track("SC", "https://soundcloud.com/a/track", id=1)
    service.remember(Crate("sc", [sc], provider_id=1))
    first = remote("youtube")
    other = remote("youtube", "2")
    record = service.remember(Crate("yt", [first, other, first], provider="youtube", provider_id="1"))
    assert record.scope == "youtube:1" and not record.capabilities.sync
    assert db.playlist_aliases() == {"1": "sc"}
    assert db.rename_crate("yt", "Mine")
    db.set_removed_tracks("yt", "initial", [other.key], True)
    assert service.remember(Crate("music", [], provider="youtube_music", provider_id="1", partial=True)).partial
    assert library.load("yt").tracks == [first, other, first]
    updated = service.remember(Crate("music", [first, other, remote("youtube", "3"), first],
                                     provider="youtube_music", provider_id="1"))
    assert updated.title == "Mine" and updated.scope == record.scope and updated.source == "yt"
    assert [t.key for t in updated.active_tracks] == ["youtube:1", "youtube:3", "youtube:1"]
    header = next(h for h in library.headers() if h.source == "yt")
    assert header.count == 3 and header.scope == record.scope
    assert db.save_local_playlist("sc", None, [first]) == (1, 0)
    assert pending_sync(db, "sc") == ([], [])
    assert library.load("sc").tracks == [sc, first]
    db.save_local_playlist("local-playlist:id", "Mine", [first, sc, first], preserve_duplicates=True)
    local = library.load("local-playlist:id")
    assert local.provider == "local" and local.tracks == [first, sc, first]
    assert not local.capabilities.sync and not local.capabilities.refresh
    assert service.remember(Crate("sc", [first], provider="youtube", provider_id="2")) is None


@pytest.mark.parametrize("source, provider, owner, expected", [
    ("sc", "soundcloud", 7, (True, True)),
    ("sc", "soundcloud", None, (True, False)),
    ("sc-snapshot:1", "soundcloud", 7, (False, False)),
    ("https://www.youtube.com/playlist?list=1", "youtube", None, (True, False)),
    ("yt", "youtube", None, (False, False)),
])
def test_playlist_actions_do_not_read_tracks(source, provider, owner, expected):
    crate = Crate(source, [object()], provider=provider, provider_id="1", owner_id=owner)
    assert crate.playlist_actions() == expected
    crate.tracks = [Track("SC", "", id=1)]
    caps = crate.capabilities
    assert caps.playback and (caps.refresh, caps.sync) == expected


def test_track_key_follows_identity_changes_and_snapshot_defaults():
    track = Track("SC", "https://soundcloud.com/a/track")
    for fields, expected in [
        ({}, track.permalink_url),
        ({"id": 3}, "3"),
        ({"id": None, "provider": "youtube_music", "provider_track_id": "abc"}, "youtube:abc"),
        ({"local_id": "file"}, "local:file"),
    ]:
        vars(track).update(fields)
        assert track.key == track_key(track) == track_key(vars(track)) == expected
    assert track_key({"id": 3}) == track_key(SimpleNamespace(id=3)) == "3"
    track.local_id = track.provider_track_id = ""
    for value in (track, vars(track)):
        with pytest.raises(ValueError):
            track_key(value)
    with pytest.raises(ValueError):
        _ = track.key
