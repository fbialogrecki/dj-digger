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


def test_the_retired_default_address_is_not_kept(tmp_path):
    """Nobody chose it, and it belongs to a stranger, so it does not survive a load."""

    path = tmp_path / "config.json"
    path.write_text(json.dumps({"user_email": "music.listener@yahoo.com"}), encoding="utf-8")

    assert AppConfig(path).user_email == DEFAULT_EMAIL


def test_an_address_the_user_chose_is_left_alone(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"user_email": "dj@example.com"}), encoding="utf-8")

    config = AppConfig(path)
    assert config.user_email == "dj@example.com"
    assert config.has_real_email() is True


def test_gate_email_rejects_whitespace_and_malformed_addresses(tmp_path):
    config = AppConfig(tmp_path / "config.json")

    for address in ("listener", "listener @example.com", "@example.com", "listener@"):
        config.user_email = address
        assert config.has_real_email() is False

    config.user_email = "listener+gates@example.com"
    assert config.has_real_email() is True


def test_an_older_config_without_a_download_directory_still_gets_one(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"user_name": "DJ Test"}), encoding="utf-8")

    config = AppConfig(path)

    assert config.user_name == "DJ Test"
    assert config.download_directory.endswith("Downloads")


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


def test_nyp_price_is_minimum_unless_a_known_choice_was_saved(tmp_path):
    path = tmp_path / "config.json"
    assert AppConfig(path).nyp_price == "minimum"
    config = AppConfig(path)
    config.nyp_price = "suggested"
    config.save()
    assert AppConfig(path).nyp_price == "suggested"
    path.write_text('{"nyp_price": "everything"}')
    assert AppConfig(path).nyp_price == "minimum"


def test_cart_version_round_trips_and_invalid_values_read_as_extended(tmp_path):
    path = tmp_path / "config.json"
    config = AppConfig(path)
    assert config.cart_version == "extended"
    for version in ("original", "extended"):
        config.cart_version = version
        assert config.save()
        assert AppConfig(path).cart_version == version
    path.write_text('{"cart_version": "remix"}')
    assert AppConfig(path).cart_version == "extended"


def test_playlist_sync_requires_a_recognized_explicit_choice(tmp_path):
    path = tmp_path / 'config.json'
    cfg = AppConfig(path)
    assert cfg.playlist_sync == ''
    for mode in ('off', 'auto', 'ask'):
        cfg.playlist_sync = mode
        cfg.save()
        assert AppConfig(path).playlist_sync == mode
    path.write_text('{"playlist_sync": ["auto"]}')
    assert AppConfig(path).playlist_sync == ''


def test_analysis_preferences_are_validated_before_commit(tmp_path):
    from contextlib import nullcontext

    from dj_digger.services.accounts import AccountService

    path = tmp_path / "config.json"
    path.write_text('{"analysis_bpm_min": 90, "analysis_bpm_max": 80, "ask_before_analysis": 0}')
    config = AppConfig(path)
    assert (config.analysis_bpm_min, config.analysis_bpm_max, config.ask_before_analysis) == (60, 200, True)
    accounts = AccountService(config, None, nullcontext)
    assert accounts.save_preferences(dict(analysis_bpm_min=95.5, analysis_bpm_max=170, ask_before_analysis=False))
    saved = path.read_bytes()
    for bad in (0, -1, True, "90", None, float("nan"), 170, 201):
        assert not accounts.save_preferences(dict(analysis_bpm_min=bad))
    for bad in (float("inf"), 10**400):
        assert not accounts.save_preferences(dict(analysis_bpm_max=bad))
    assert not accounts.save_preferences(dict(ask_before_analysis="yes"))
    assert path.read_bytes() == saved
    for current in (config, AppConfig(path)):
        assert (current.analysis_bpm_min, current.analysis_bpm_max) == (95.5, 170)
        assert current.ask_before_analysis is False
    assert accounts.save_preferences(dict(ask_before_analysis=True))
    assert AppConfig(path).ask_before_analysis is True


@pytest.mark.parametrize('flag', ['gate_social_actions', 'mutual_pause'])
def test_automatic_actions_require_boolean_preferences(tmp_path, flag):
    from contextlib import nullcontext

    from dj_digger.services.accounts import AccountService

    path = tmp_path / 'config.json'
    path.write_text('{}')
    config = AppConfig(path)
    assert getattr(config, flag) is True
    accounts = AccountService(config, None, nullcontext)
    assert accounts.save_preferences({flag: False})
    saved = path.read_bytes()
    for bad in ('false', 'true', 1, 0, None, [True], {'enabled': True}):
        assert not accounts.save_preferences({flag: bad, 'volume': 0.1})
        assert path.read_bytes() == saved
        assert getattr(config, flag) is False and config.volume == 0.8
        malformed = tmp_path / 'malformed.json'
        malformed.write_text(json.dumps({flag: bad}))
        assert getattr(AppConfig(malformed), flag) is False
    assert accounts.save_preferences({flag: True})
    assert getattr(AppConfig(path), flag) is True


@pytest.mark.parametrize(('volume', 'expected'), [(10**400, 1.0), (-10**400, 0.0)], ids=['high', 'low'])
def test_extreme_volume_does_not_block_preference_loading(tmp_path, volume, expected):
    path = tmp_path / 'config.json'
    path.write_text(json.dumps(dict(volume=volume, gate_social_actions=False, mutual_pause=False,
                                    check_updates=False, playlist_sync='off')))
    config = AppConfig(path)
    assert config.volume == expected
    assert config.gate_social_actions is False and config.mutual_pause is False
    assert config.check_updates is False and config.playlist_sync == 'off'
