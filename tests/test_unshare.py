import json
from threading import Event
from types import SimpleNamespace

import pytest
import requests

from dj_digger.models import Track
from dj_digger.services import unshare as u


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
    state.delete = state.reposts.remove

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
    state.service = u.Unshare(lambda: state.client)
    return state


def test_manual_matches_id_and_url_and_provider(api):
    first = track(1)
    first.permalink_url += "?secret=ignored"
    other = track(2)
    other.provider = "spotify"
    review = api.service.manual(
        [first, first, other, Track("wrong", first.permalink_url, 2)], api.cancel
    )
    assert (review.account_id, review.username) == (7, "DJ")
    assert review.items == (u.Repost(1, "Title 1", "Artist", track(1).permalink_url, "selected"),)
    assert api.service.remove([1, 2], api.cancel, lambda: True).reason == "selection"
    assert not api.deletes


@pytest.mark.parametrize(
    "url",
    [
        "http://soundcloud.com/a/b",
        "https://evil.soundcloud.com/a/b",
        "https://soundcloud.com/a/reposts",
        "https://soundcloud.com/a/b/s-private",
    ],
)
def test_handoff_only_canonical_public_track(url):
    assert not u.browser_url(Track("x", url, 1))


def test_new_reposts_include_concurrent_user_activity_but_never_prove_gate(api):
    api.service.before(api.cancel)
    api.reposts += [3, 4]
    review = api.service.after(api.cancel)
    assert review.existing_count == 2
    assert [(t.id, t.origin) for t in review.items] == [(3, "unknown"), (4, "unknown")]
    assert not api.deletes
    result = api.service.remove([4], api.cancel, lambda: True)
    assert result == u.Result((4,), (), ())
    assert api.reposts == [1, 2, 3]


@pytest.mark.parametrize("ids", [[1], [True], [3, 3], []])
def test_review_does_not_authorize_baseline_or_ambiguous_ids(api, ids):
    api.service.before(api.cancel)
    api.reposts += [3]
    api.service.after(api.cancel)
    assert api.service.remove(ids, api.cancel, lambda: True).reason == "selection"
    assert not api.deletes


def test_complete_pages(api):
    api.page = lambda url: (
        dict(collection=[item(2)], next_href=None, has_more=False, total=2)
        if "cursor" in url
        else dict(collection=[item(1)], next_href=u._LIST + "?cursor=abc%3D", has_more=True, total=2)
    )
    review = api.service.manual([track(2)], api.cancel)
    assert [t.id for t in review.items] == [2]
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
    with pytest.raises(u.UnshareError, match="incomplete"):
        api.service.before(api.cancel)
    assert len(api.calls) == 2
    with pytest.raises(u.UnshareError):
        api.service.after(api.cancel)


def test_cursor_cycle(api):
    pages = iter([1, 2])
    api.page = lambda url: dict(collection=[item(next(pages))], next_href=u._LIST + "?cursor=loop")
    with pytest.raises(u.UnshareError, match="incomplete"):
        api.service.before(api.cancel)


@pytest.mark.parametrize(
    "status,reason", [(401, "session"), (429, "rate_limit"), (302, "unavailable")]
)
def test_public_api_unavailable(api, status, reason):
    api.status = status
    with pytest.raises(u.UnshareError, match=reason):
        api.service.manual([track(1)], api.cancel)
    assert len(api.calls) == 1 and not api.deletes


@pytest.mark.parametrize("change", ["account", "name", "token", "logout", "client", "cancel"])
def test_batch_invalidated(api, change):
    api.service.before(api.cancel)
    if change == "account":
        api.account = 9
    elif change == "name":
        api.me = lambda: dict(urn="soundcloud:users:7", username="Other")
    elif change == "token":
        api.client.oauth_token = "changed"
    elif change == "logout":
        api.client.oauth_token = None
    elif change == "client":
        api.client = SimpleNamespace(oauth_token="different")
    else:
        api.cancel.set()
    with pytest.raises(u.UnshareError):
        api.service.after(api.cancel)
    assert not api.deletes


@pytest.mark.parametrize("applied", [True, False])
def test_lost_reply_readback_stop_and_no_repeat(api, applied):
    def lose(key):
        if applied:
            api.reposts.remove(key)
        raise requests.Timeout("opaque")

    api.delete = lose
    api.service.manual([track(1), track(2)], api.cancel)
    result = api.service.remove([1, 2], api.cancel, lambda: True)
    assert result == u.Result((1,) if applied else (), () if applied else (1,), (2,), "unavailable")
    assert api.service.remove([1], api.cancel, lambda: True).reason == "selection"
    assert api.deletes == [1]


@pytest.mark.parametrize(
    "effect,reason",
    [
        ("no_effect", "unconfirmed"),
        ("lost_account", "account"),
        ("cancel", "cancelled"),
        ("partial", "incomplete"),
    ],
)
def test_readback_required(api, effect, reason):
    def delete(key):
        if effect == "lost_account":
            api.account += 1
        if effect == "cancel":
            api.cancel.set()
        if effect == "partial":
            api.page = lambda url: {"collection": [], "partial": True}

    api.delete = delete
    api.service.manual([track(1), track(2)], api.cancel)
    assert api.service.remove([1, 2], api.cancel, lambda: True) == u.Result((), (1,), (2,), reason)
    assert api.deletes == [1]


@pytest.mark.parametrize("allow_second", [True, False])
def test_rate_and_fresh_consent(api, monkeypatch, allow_second):
    clock = [0.0]
    monkeypatch.setattr(
        u,
        "time",
        SimpleNamespace(
            monotonic=lambda: clock[0],
            sleep=lambda seconds: clock.__setitem__(0, clock[0] + seconds),
        ),
    )
    events = []
    api.service.manual([track(1), track(2)], api.cancel)
    result = api.service.remove(
        [1, 2],
        api.cancel,
        lambda: allow_second or not api.deletes,
        lambda done, total: events.append((done, total)),
    )
    assert clock[0] >= 1
    assert events == ([(1, 2), (2, 2)] if allow_second else [(1, 2)])
    assert result == (
        u.Result((1, 2), (), ()) if allow_second else u.Result((1,), (), (2,), "consent")
    )


@pytest.mark.parametrize("change,reason", [
    (lambda api: setattr(api.client, "oauth_token", None), "session"),
    (lambda api: api.cancel.set(), "cancelled"),
    (lambda api: setattr(api, "account", 9), "account"),
], ids=["logout", "cancel", "account"])
def test_a_change_during_consent_prevents_dispatch(api, change, reason):
    api.service.manual([track(1)], api.cancel)

    def consent():
        change(api)
        return True

    assert api.service.remove([1], api.cancel, consent) == u.Result((), (), (1,), reason)
    assert not api.deletes


@pytest.mark.parametrize("answers", [[1], [True, 1]])
def test_only_true_is_consent(api, answers):
    api.service.manual([track(1)], api.cancel)
    assert api.service.remove([1], api.cancel, iter(answers).__next__) == u.Result((), (), (1,), "consent")
    assert not api.deletes


def test_only_a_reviewed_track_still_at_its_address_is_removed(api):
    api.service.manual([track(1)], api.cancel)
    assert api.service.remove([True], api.cancel, lambda: True).reason == "selection"
    api.service = u.Unshare(lambda: api.client)
    api.service.manual([track(1)], api.cancel)
    api.page = lambda url: dict(collection=[dict(item(1), permalink_url="https://soundcloud.com/artist/renamed")])
    assert api.service.remove([1], api.cancel, lambda: True) == u.Result((), (), (1,), "unconfirmed")
    assert not api.deletes


def test_preflight_guards_against_stale_membership(api):
    api.service.manual([track(1)], api.cancel)
    api.reposts.remove(1)
    assert api.service.remove([1], api.cancel, lambda: True) == u.Result(
        (), (), (1,), "unconfirmed"
    )
    assert not api.deletes


def test_session_changes_between_pages(api):
    def first_page(url):
        api.account = 9
        return dict(collection=[item(1)], next_href=u._LIST + "?offset=1")

    api.page = first_page
    with pytest.raises(u.UnshareError, match="account"):
        api.service.before(api.cancel)
    assert len(api.calls) == 3


def test_untrusted_labels_and_urls(api):
    api.service.before(api.cancel)
    api.page = lambda url: dict(
        collection=[
            dict(item(3), title="a\u202eb\n"),
            dict(item(4), permalink_url="https://evil.example"),
            {"urn": "soundcloud:tracks:5"},
            dict(item(6), sharing="private"),
        ]
    )
    review = api.service.after(api.cancel)
    assert [(r.id, r.title) for r in review.items] == [(3, "a b")]
    assert api.service.remove([4], api.cancel, lambda: True).reason == "selection"
    assert not api.deletes


def test_private_repost_does_not_block_public_track(api):
    api.page = lambda url: dict(
        collection=[dict(item(i), sharing="private" if i == 1 else "public") for i in api.reposts]
    )
    review = api.service.manual([track(1), track(2)], api.cancel)
    assert [r.id for r in review.items] == [2]
    assert api.service.remove([2], api.cancel, lambda: True).removed == (2,)
    assert api.deletes == [2]


def test_missing_link_does_not_hide_baseline_membership(api):
    api.page = lambda url: dict(collection=[{"urn": "soundcloud:tracks:1"}])
    api.service.before(api.cancel)
    api.page = lambda url: dict(collection=[item(1), item(2)])
    review = api.service.after(api.cancel)
    assert review.existing_count == 1
    assert [r.id for r in review.items] == [2]


def test_batch_rejects_reassigned_baseline_link(api):
    api.service.before(api.cancel)
    api.page = lambda url: dict(collection=[dict(item(3), permalink_url=track(1).permalink_url)])
    with pytest.raises(u.UnshareError, match="incomplete"):
        api.service.after(api.cancel)
    assert api.service.remove([3], api.cancel, lambda: True).reason == "selection"
    assert not api.deletes


def conflicting_pages(url):
    if "cursor" in url:
        alias = "https://m.soundcloud.com/artist/song-3/?x"
        return dict(collection=[dict(item(4), permalink_url=alias)])
    return dict(collection=[item(1), item(2), item(3)], next_href=u._LIST + "?cursor=next")


def test_conflicting_track_links_across_pages(api):
    api.page = conflicting_pages
    with pytest.raises(u.UnshareError, match="incomplete"):
        api.service.manual([track(3)], api.cancel)


@pytest.mark.parametrize("readback", [False, True])
def test_conflicting_links_stop_removal_and_consume_review(api, readback):
    def delete(key):
        api.page = conflicting_pages

    api.service.manual([track(1), track(2)], api.cancel)
    if readback:
        api.delete = delete
    else:
        api.page = conflicting_pages
    result = api.service.remove([1, 2], api.cancel, lambda: True)
    if readback:
        assert result == u.Result((), (1,), (2,), "incomplete")
    else:
        assert result == u.Result((), (), (1, 2), "incomplete")
    api.page = lambda url: dict(collection=[item(1), item(2)])
    assert api.service.remove([1, 2], api.cancel, lambda: True).reason == "selection"
    assert api.deletes == ([1] if readback else [])


def test_track_route_reassigned_after_delete_is_not_verified_absence(api):
    def delete(key):
        api.page = lambda url: dict(
            collection=[dict(item(3), permalink_url=track(key).permalink_url)]
        )

    api.service.manual([track(1)], api.cancel)
    api.delete = delete
    assert api.service.remove([1], api.cancel, lambda: True) == u.Result((), (1,), (), "incomplete")
    assert api.deletes == [1]


def test_conflicting_json_fields_fail_closed(api, monkeypatch):
    def conflict(*args, **kwargs):
        yield b'{"collection":[{}],"collection":[]}'

    monkeypatch.setattr(requests.Response, "iter_content", conflict)
    with pytest.raises(u.UnshareError, match="incomplete"):
        api.service.before(api.cancel)


@pytest.mark.parametrize(
    "metadata",
    [
        {"next_href": u._LIST + "?cursor=x&offset="},
        {"next_href": u._LIST + "?cursor=x", "has_more": False},
        {"next_href": u._LIST + "?cursor=x", "total": 1},
        {"has_more": 0},
        {"partial": None},
    ],
)
def test_conflicting_preflight_stops_before_following_or_writing(api, metadata):
    api.service.manual([track(1)], api.cancel)
    api.calls.clear()
    api.page = lambda url: (
        dict(collection=[item(1)], **metadata) if url == u._FIRST else dict(collection=[])
    )
    assert api.service.remove([1], api.cancel, lambda: True) == u.Result((), (), (1,), "incomplete")
    assert len(api.calls) == 2 and not api.deletes


def test_consent_revoked_during_final_account_read(api):
    api.service.manual([track(1)], api.cancel)
    api.calls.clear()
    assert api.service.remove([1], api.cancel, lambda: len(api.calls) < 4) == u.Result(
        (), (), (1,), "consent"
    )
    assert len(api.calls) == 4 and not api.deletes
