import json

import pytest

from dj_digger.config import DEFAULT_COMMENTS, DEFAULT_EMAIL, DEFAULT_NAME, AppConfig


def test_new_profile_defaults_and_first_run(tmp_path):
    path = tmp_path / "fresh-profile.json"
    config = AppConfig(path)
    assert config.first_run is True
    assert config.user_name == DEFAULT_NAME
    assert config.user_email == DEFAULT_EMAIL and DEFAULT_EMAIL.endswith(".invalid")
    assert not config.has_real_email()
    assert config.custom_comments and config.random_comment() in DEFAULT_COMMENTS
    assert config.browser == ""
    assert config.download_directory.endswith("Downloads")
    assert AppConfig(path).first_run is False


def test_app_config_save_load(tmp_path):
    path = tmp_path / "config.json"
    config = AppConfig(path)
    config.user_name = "DJ Test"
    config.user_email = "test@dj.com"
    config.custom_comments = ["Super tune!", "Mega banger!"]
    config.browser = "firefox"
    incoming = str(tmp_path / "crates" / "incoming")
    config.download_directory = incoming
    config.save()

    loaded = AppConfig(path)
    assert loaded.user_name == "DJ Test"
    assert loaded.user_email == "test@dj.com"
    assert loaded.custom_comments == ["Super tune!", "Mega banger!"]
    assert loaded.random_comment() in loaded.custom_comments
    assert loaded.browser == "firefox" and loaded.download_directory == incoming


def test_an_older_config_loses_the_retired_address_and_gets_a_download_directory(tmp_path):
    """Nobody chose the address, and it belongs to a stranger, so it does not survive a load."""

    path = tmp_path / "config.json"
    path.write_text(json.dumps({"user_name": "DJ Test", "user_email": "music.listener@yahoo.com"}), encoding="utf-8")

    config = AppConfig(path)
    assert (config.user_name, config.user_email) == ("DJ Test", DEFAULT_EMAIL)
    assert config.download_directory.endswith("Downloads")


def test_gate_email_rejects_whitespace_and_malformed_addresses(tmp_path):
    config = AppConfig(tmp_path / "config.json")

    for address in ("listener", "listener @example.com", "@example.com", "listener@"):
        config.user_email = address
        assert config.has_real_email() is False

    config.user_email = "listener+gates@example.com"
    assert config.has_real_email() is True


def test_public_json_is_atomic_and_ordinarily_readable(tmp_path):
    import os

    from dj_digger.private_json import write_json_atomic

    (tmp_path / "out").mkdir()
    path = tmp_path / "out" / "summary.json"
    write_json_atomic(path, {"a": 1}, private=False, durable=True)
    assert json.loads(path.read_text(encoding="utf-8")) == {"a": 1}
    if os.name != "nt":
        assert path.stat().st_mode & 0o777 == 0o644
    with pytest.raises(TypeError):
        write_json_atomic(path, {"a": object()}, private=False)
    assert json.loads(path.read_text(encoding="utf-8")) == {"a": 1}, "a failed write keeps the old file"
    assert [p.name for p in path.parent.iterdir()] == ["summary.json"]


@pytest.mark.parametrize("name,default,choices,unknown", [
    ("nyp_price", "minimum", ["suggested"], "everything"),
    ("cart_version", "extended", ["original", "extended"], "remix"),
    ("playlist_sync", "", ["off", "auto", "ask"], ["auto"]),
])
def test_a_known_choice_is_kept_and_anything_else_reads_as_the_default(tmp_path, name, default, choices, unknown):
    path = tmp_path / "config.json"
    config = AppConfig(path)
    assert getattr(config, name) == default
    for choice in choices:
        setattr(config, name, choice)
        assert config.save()
        assert getattr(AppConfig(path), name) == choice
    path.write_text(json.dumps({name: unknown}), encoding="utf-8")
    assert getattr(AppConfig(path), name) == default


def test_analysis_preferences_are_validated_before_commit(tmp_path):
    from contextlib import nullcontext

    from dj_digger.services.accounts import AccountService

    path = tmp_path / "config.json"
    path.write_text('{"analysis_bpm_min": 90, "analysis_bpm_max": 80, "ask_before_analysis": false}', encoding="utf-8")
    config = AppConfig(path)
    assert (config.analysis_bpm_min, config.analysis_bpm_max) == (60, 200)
    accounts = AccountService(config, None, nullcontext)
    assert accounts.save_preferences(dict(analysis_bpm_min=95.5, analysis_bpm_max=170))
    saved = path.read_bytes()
    assert b'ask_before' not in saved, 'the setting older versions saved is ignored and dropped'
    for bad in (0, -1, True, "90", None, float("nan"), 170, 201):
        assert not accounts.save_preferences(dict(analysis_bpm_min=bad))
    for bad in (float("inf"), 10**400):
        assert not accounts.save_preferences(dict(analysis_bpm_max=bad))
    assert path.read_bytes() == saved
    for current in (config, AppConfig(path)):
        assert (current.analysis_bpm_min, current.analysis_bpm_max) == (95.5, 170)


@pytest.mark.parametrize('flag', ['gate_social_actions', 'mutual_pause', 'soundcloud_badges'])
def test_automatic_actions_require_boolean_preferences(tmp_path, flag):
    from contextlib import nullcontext

    from dj_digger.services.accounts import AccountService

    path = tmp_path / 'config.json'
    path.write_text('{}', encoding="utf-8")
    config = AppConfig(path)
    assert getattr(config, flag) is (flag != 'soundcloud_badges')  # a page could read the marks
    accounts = AccountService(config, None, nullcontext)
    assert accounts.save_preferences({flag: False})
    saved = path.read_bytes()
    for bad in ('false', 'true', 1, 0, None, [True], {'enabled': True}):
        assert not accounts.save_preferences({flag: bad, 'volume': 0.1})
        assert path.read_bytes() == saved
        assert getattr(config, flag) is False and config.volume == 0.8
        malformed = tmp_path / 'malformed.json'
        malformed.write_text(json.dumps({flag: bad}), encoding="utf-8")
        assert getattr(AppConfig(malformed), flag) is False
    assert accounts.save_preferences({flag: True})
    assert getattr(AppConfig(path), flag) is True


@pytest.mark.parametrize(('volume', 'expected'), [(10**400, 1.0), (-10**400, 0.0)], ids=['high', 'low'])
def test_extreme_volume_does_not_block_preference_loading(tmp_path, volume, expected):
    path = tmp_path / 'config.json'
    path.write_text(json.dumps(dict(volume=volume, gate_social_actions=False, mutual_pause=False,
                                    check_updates=False, playlist_sync='off')), encoding="utf-8")
    config = AppConfig(path)
    assert config.volume == expected
    assert config.gate_social_actions is False and config.mutual_pause is False
    assert config.check_updates is False and config.playlist_sync == 'off'


def test_the_removed_repost_setting_is_ignored_and_leaves_the_file_alone(tmp_path):
    path = tmp_path / "config.json"
    path.write_text('{"unshare": "always", "user_name": "DJ", "store_search": "never"}')
    before = path.read_bytes()
    config = AppConfig(path)
    assert (config.user_name, config.store_search) == ("DJ", "never") and not hasattr(config, "unshare")
    assert path.read_bytes() == before
    assert config.save() and AppConfig(path).user_name == "DJ"
