import json
import tempfile
from pathlib import Path

import pytest

from dj_digger.config import DEFAULT_COMMENTS, DEFAULT_EMAIL, DEFAULT_NAME, AppConfig


def test_app_config_defaults():
    with tempfile.TemporaryDirectory() as tmpdir:
        path = Path(tmpdir) / "config.json"
        config = AppConfig(path)
        assert config.user_name == DEFAULT_NAME
        assert config.user_email == DEFAULT_EMAIL
        assert len(config.custom_comments) > 0
        assert config.random_comment() in DEFAULT_COMMENTS

def test_app_config_save_load():
    with tempfile.TemporaryDirectory() as tmpdir:
        path = Path(tmpdir) / "config.json"
        config = AppConfig(path)
        config.user_name = "DJ Test"
        config.user_email = "test@dj.com"
        config.custom_comments = ["Super tune!", "Mega banger!"]
        config.save()

        loaded = AppConfig(path)
        assert loaded.user_name == "DJ Test"
        assert loaded.user_email == "test@dj.com"
        assert loaded.custom_comments == ["Super tune!", "Mega banger!"]
        assert loaded.random_comment() in ["Super tune!", "Mega banger!"]


def test_first_run_is_flagged_only_when_there_was_no_config_file(tmp_path):
    """The desktop opens Settings on the strength of this flag."""

    # Not config.json: conftest already wrote one there to isolate user data.
    path = tmp_path / "fresh-profile.json"
    assert AppConfig(path).first_run is True
    assert AppConfig(path).first_run is False, "the first load wrote the file"


def test_the_default_email_is_not_deliverable_to_anybody():
    """gates.py posts this to third parties; RFC 2606 reserves .invalid for it."""

    assert DEFAULT_EMAIL.endswith(".invalid")


def test_a_fresh_profile_does_not_claim_to_have_a_real_email(tmp_path):
    assert AppConfig(tmp_path / "config.json").has_real_email() is False


def test_the_retired_default_address_is_not_kept(tmp_path):
    """Nobody chose it, and it belongs to a stranger, so it does not survive a load."""

    import json

    path = tmp_path / "config.json"
    path.write_text(json.dumps({"user_email": "music.listener@yahoo.com"}), encoding="utf-8")

    assert AppConfig(path).user_email == DEFAULT_EMAIL


def test_an_address_the_user_chose_is_left_alone(tmp_path):
    import json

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


def test_the_browser_choice_round_trips(tmp_path):
    path = tmp_path / "config.json"
    config = AppConfig(path)
    assert config.browser == "", "empty means the system default"

    config.browser = "firefox"
    config.save()

    assert AppConfig(path).browser == "firefox"


def test_the_download_directory_round_trips(tmp_path):
    """It was ~/Downloads written into the download code in two places."""

    path = tmp_path / "config.json"
    config = AppConfig(path)
    assert config.download_directory.endswith("Downloads")

    config.download_directory = str(tmp_path / "crates" / "incoming")
    config.save()

    assert AppConfig(path).download_directory == str(tmp_path / "crates" / "incoming")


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
