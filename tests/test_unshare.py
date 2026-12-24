import json
import logging
from threading import Event
from types import SimpleNamespace

import pytest
import requests

from dj_digger.models import Track
from dj_digger.services import unshare as u
from dj_digger.soundcloud_errors import SoundCloudError, SoundCloudTokenRejected


def track(key):
    return Track(f"Title {key}", f"https://soundcloud.com/artist/song-{key}", key)


def item(key):
    t = track(key)
    return dict(
        urn=f"soundcloud:tracks:{key}",
        title=t.title,
        permalink_url=t.permalink_url,
        user={"username": "Artist"},
    )


@pytest.fixture
def api(monkeypatch):
    state = SimpleNamespace(
        account=7,
        reposts=[1, 2],
        calls=[],
        deletes=[],
        cancel=Event(),
        client=SimpleNamespace(oauth_token="fixture"),
        status=200,
    )
    state.me = lambda: dict(urn=f"soundcloud:users:{state.account}", username="DJ")
    state.page = lambda url: dict(collection=[item(i) for i in state.reposts])
    state.delete = lambda key: state.reposts.remove(key)

    def request(session, method, url, **kwargs):
        assert not session.trust_env and not kwargs["allow_redirects"]
        assert kwargs["headers"]["Authorization"] == "OAuth fixture"
        state.calls.append((method, url))
        if method == "DELETE":
            prefix = "https://api.soundcloud.com/reposts/tracks/soundcloud:tracks:"
            assert url.startswith(prefix)
            key = int(url.removeprefix(prefix))
            state.deletes.append(key)
            state.delete(key)
            body = {}
        elif url == "https://api.soundcloud.com/me":
            body = state.me()
        else:
            assert url.startswith("https://api.soundcloud.com/me/reposts/tracks?")
            body = state.page(url)
        reply = requests.Response()
        reply.status_code = state.status
        reply._content_consumed = True
        reply._content = json.dumps(body).encode()
        return reply

    monkeypatch.setattr(requests.Session, "request", request)
    monkeypatch.setattr(u, "account_profile", lambda client: (7, "https://soundcloud.com/dj"))
    clock = [0.0]
    monkeypatch.setattr(u, "time", SimpleNamespace(
        monotonic=lambda: clock[0], sleep=lambda seconds: clock.__setitem__(0, clock[0] + seconds)))
    state.clock = clock
    state.current = lambda: True
    state.progress = []

    def undo(*keys):
        result = u.Unshare(lambda: state.client).undo(
            [k if isinstance(k, Track) else track(k) for k in keys],
            state.cancel, lambda: state.current(), lambda *report: state.progress.append(report))
        ids = [tuple(r.id for r in part) for part in (result.removed, result.unknown, result.remaining)]
        return (*ids, result.reason, result.confirmed)

    state.undo = undo
    return state


def lists(api):
    """Reads of the repost list, by their first page."""
    return api.calls.count(("GET", u._FIRST))




def test_only_selected_tracks_this_account_reposted_are_removed(api):
    first, spotify, local, moved = track(1), track(2), track(2), track(2)
    first.permalink_url += "?secret=ignored"
    spotify.provider = "spotify"
    local.local_id = "file"
    moved.permalink_url = "https://soundcloud.com/artist/another"
    api.reposts = [1, 2, 3]
    result = api.undo(first, first, spotify, local, moved, Track("wrong", first.permalink_url, 2), track(9))
    assert result == ((1,), (), (), "", True)
    assert api.deletes == [1] and api.reposts == [2, 3]


@pytest.mark.parametrize("url", [
    "http://soundcloud.com/a/b", "https://evil.soundcloud.com/a/b", "https://soundcloud.com/a/reposts",
    "https://soundcloud.com/a/b/s-private"])
def test_a_repost_without_a_public_track_link_is_never_removed(api, url):
    api.page = lambda _: dict(collection=[dict(item(1), permalink_url=url)])
    assert api.undo(Track("x", url, 1)) == ((), (), (), "skipped", True)
    assert not api.deletes


def test_a_private_or_unlinked_repost_does_not_block_a_public_one(api):
    api.page = lambda url: dict(collection=[{"urn": "soundcloud:tracks:5"}, *(
        dict(item(i), sharing="private" if i == 1 else "public") for i in api.reposts)])
    assert api.undo(1, 2, 5) == ((2,), (), (), "", True)
    assert api.deletes == [2]


def test_nothing_reposted_reads_once_and_changes_nothing(api):
    assert api.undo(8, 9) == ((), (), (), "", True)
    assert lists(api) == 1 and not api.deletes


def test_the_list_is_read_once_before_and_once_after_and_removals_are_a_second_apart(api):
    api.reposts, times = list(range(1, 13)), []
    api.delete = lambda key: (times.append(api.clock[0]), api.reposts.remove(key))
    assert api.undo(*range(1, 13)) == (tuple(range(1, 13)), (), (), "", True)
    assert lists(api) == 2
    assert all(b - a >= 1 for a, b in zip(times, times[1:]))
    # The account is read again right before every removal.
    assert all(api.calls[i - 1] == ("GET", u._API + "/me") for i, call in enumerate(api.calls) if call[0] == "DELETE")
    assert api.progress[0] == ("unshare_read",) and ("unshare_remove", 11, 12) in api.progress
    assert api.progress[-1] == ("unshare_read", 12, 12)


def test_cancel_after_12_of_50_still_confirms_the_12(api):
    api.reposts = list(range(1, 51))

    def delete(key):
        api.reposts.remove(key)
        if key == 12:
            api.cancel.set()

    api.delete = delete
    assert api.undo(*range(1, 51)) == (tuple(range(1, 13)), (), tuple(range(13, 51)), "cancelled", True)
    assert lists(api) == 2 and len(api.reposts) == 38


def test_a_failed_final_read_confirms_nothing(api):
    api.reposts = list(range(1, 13))

    def delete(key):
        api.reposts.remove(key)
        if key == 12:
            api.page = lambda url: {"collection": [], "partial": True}

    api.delete = delete
    assert api.undo(*range(1, 13)) == ((), tuple(range(1, 13)), (), "", False)


@pytest.mark.parametrize(("change", "reason"), [
    ("account", "account"), ("name", "account"), ("token", "account"), ("client", "account"),
    ("logout", "session"), ("closing", "cancelled")])
def test_a_change_during_the_run_stops_it_and_reads_no_other_list(api, change, reason):
    api.reposts = [1, 2, 3]

    def delete(key):
        api.reposts.remove(key)
        if change == "account":
            api.account = 9
        elif change == "name":
            api.me = lambda: dict(urn="soundcloud:users:7", username="Other")
        elif change == "token":
            api.client.oauth_token = "changed"
        elif change == "client":
            api.client = SimpleNamespace(oauth_token="fixture", other=True)
        elif change == "logout":
            api.client.oauth_token = None
        else:
            api.current = lambda: False

    api.delete = delete
    assert api.undo(1, 2, 3) == ((), (1,), (2, 3), reason, False)
    assert api.deletes == [1] and lists(api) == 1


def test_a_change_during_the_last_account_read_prevents_the_removal(api):
    reads = []

    def me():
        reads.append(1)
        if len(reads) == 3:  # around the one page, then right before the removal
            api.client.oauth_token = None
        return dict(urn="soundcloud:users:7", username="DJ")

    api.me = me
    assert api.undo(1) == ((), (), (1,), "session", True)
    assert not api.deletes


@pytest.mark.parametrize("applied", [True, False])
def test_a_lost_reply_stops_without_a_retry_and_the_final_read_decides(api, applied):
    def lose(key):
        if applied:
            api.reposts.remove(key)
        raise requests.Timeout("opaque")

    api.delete = lose
    assert api.undo(1, 2) == ((1,) if applied else (), () if applied else (1,), (2,), "unavailable", True)
    assert api.deletes == [1]


def test_a_repost_still_listed_after_its_removal_is_not_reported_undone(api):
    api.delete = lambda key: None if key == 1 else api.reposts.remove(key)
    assert api.undo(1, 2) == ((2,), (1,), (), "", True)


def test_an_unexpected_failure_keeps_what_was_sent_and_logs_no_detail(api, caplog):
    def fail(key):
        raise RuntimeError("private-exception-detail")

    api.delete = fail
    with caplog.at_level(logging.DEBUG):
        assert api.undo(1, 2) == ((), (1,), (2,), "unavailable", True)
    assert "RuntimeError" in caplog.text and "private-exception-detail" not in caplog.text


@pytest.mark.parametrize(("error", "reason"), [
    (ValueError("no account"), "session"), (SoundCloudTokenRejected("expired"), "session"),
    (SoundCloudError("offline"), "unavailable")])
def test_an_unknown_account_changes_nothing(api, monkeypatch, error, reason):
    def fail(client):
        raise error

    monkeypatch.setattr(u, "account_profile", fail)
    assert api.undo(1) == ((), (), (), reason, True)
    assert not api.calls


@pytest.mark.parametrize("status,reason", [(401, "session"), (429, "rate_limit"), (302, "unavailable")])
def test_public_api_unavailable(api, status, reason):
    api.status = status
    assert api.undo(1) == ((), (), (), reason, True)
    assert len(api.calls) == 1 and not api.deletes


def test_complete_pages(api):
    api.page = lambda url: (
        dict(collection=[item(i) for i in api.reposts if i == 2], next_href=None, has_more=False)
        if "cursor" in url
        else dict(collection=[item(1)], next_href=u._LIST + "?cursor=abc%3D", has_more=True)
    )
    assert api.undo(2) == ((2,), (), (), "", True)
    assert ("GET", u._FIRST + "&cursor=abc%3D") in api.calls


@pytest.mark.parametrize(
    "page",
    [
        [],
        {},
        {"collection": [], "total": 1},
        {"collection": [], "has_more": True},
        {"collection": [item(1), item(1)]},
        {"collection": [{"id": 1}]},
        {"collection": [dict(item(1), id=2)]},
        {"collection": [dict(item(1), kind="playlist")]},
        {"collection": [], "next_href": u._LIST + "?cursor=1"},
        {
            "collection": [item(1)],
            "next_href": "https://api.soundcloud.com@evil.example/me/reposts/tracks?cursor=abc",
        },
        {"collection": [item(1)], "next_href": u._LIST + "?cursor=1&access=playable"},
        {"collection": [item(1)], "next_href": u._LIST.replace("tracks", "albums") + "?cursor=abc"},
        {"collection": [item(1)], "next_href": u._LIST + "?offset=2"},
        {"collection": [item(1)], "next_href": u._LIST + "?cursor=a&cursor=b"},
        {"collection": [item(1)], "next_href": False},
        {"collection": [], "padding": "x" * 8_000_000},
    ],
)
def test_incomplete_or_hostile_page(api, page):
    api.page = lambda url: page
    assert api.undo(1) == ((), (), (), "incomplete", True)
    assert len(api.calls) == 2


@pytest.mark.parametrize("metadata", [
    {"next_href": u._LIST + "?cursor=x&offset="},
    {"next_href": u._LIST + "?cursor=x", "has_more": False},
    {"next_href": u._LIST + "?cursor=x", "total": 1},
    {"has_more": 0},
    {"partial": None},
])
def test_conflicting_metadata_stops_before_following_or_writing(api, metadata):
    api.page = lambda url: dict(collection=[item(1)], **metadata) if url == u._FIRST else dict(collection=[])
    assert api.undo(1) == ((), (), (), "incomplete", True)
    assert len(api.calls) == 2


def test_cursor_cycle(api):
    pages = iter([1, 2])
    api.page = lambda url: dict(collection=[item(next(pages))], next_href=u._LIST + "?cursor=loop")
    assert api.undo(1) == ((), (), (), "incomplete", True)


def test_the_account_changes_between_pages(api):
    def first_page(url):
        api.account = 9
        return dict(collection=[item(1)], next_href=u._LIST + "?offset=1")

    api.page = first_page
    assert api.undo(1) == ((), (), (), "account", True)
    assert len(api.calls) == 3


def test_labels_are_plain_printable_text(api):
    api.page = lambda url: dict(collection=[dict(item(1), title="a\u202eb\n")])
    result = u.Unshare(lambda: api.client).undo([track(1)], api.cancel, lambda: True, lambda *report: None)
    assert result.unknown == (u.Repost(1, "a b", "Artist", track(1).permalink_url),)


def conflicting_pages(url):
    if "cursor" in url:
        alias = "https://m.soundcloud.com/artist/song-3/?x"
        return dict(collection=[dict(item(4), permalink_url=alias)])
    return dict(collection=[item(1), item(2), item(3)], next_href=u._LIST + "?cursor=next")


def test_one_link_on_two_tracks_invalidates_the_read(api):
    api.page = conflicting_pages
    assert api.undo(1, 3) == ((), (), (), "incomplete", True)
    assert not api.deletes


def test_a_link_reassigned_after_the_removal_confirms_nothing(api):
    def delete(key):
        api.page = lambda url: dict(collection=[dict(item(3), permalink_url=track(key).permalink_url)])

    api.delete = delete
    assert api.undo(1) == ((), (1,), (), "", False)


def test_conflicting_json_fields_fail_closed(api, monkeypatch):
    def conflict(*args, **kwargs):
        yield b'{"collection":[{}],"collection":[]}'

    monkeypatch.setattr(requests.Response, "iter_content", conflict)
    assert api.undo(1) == ((), (), (), "incomplete", True)
