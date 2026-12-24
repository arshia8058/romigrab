from romigrab.config import Config, load_config, mask
from romigrab.db import Database


def test_config_validation():
    good = Config(bot_token="123456789:" + "A" * 35, api_id=123,
                  api_hash="b" * 32, admin_ids=(111,))
    assert good.validate() == []
    bad = Config(bot_token="nope", api_id=0, api_hash="xyz", admin_ids=(),
                 max_part_mb=5000, max_concurrent=99)
    problems = bad.validate()
    assert len(problems) >= 5
    # 2GB cap is a hard MTProto ceiling
    assert Config(max_part_mb=2000).validate(require_secrets=False) == []
    assert Config(max_part_mb=2001).validate(require_secrets=False)


def test_config_from_env_and_masking():
    cfg = load_config(env_file="does-not-exist.env")
    assert cfg.api_id == 1234567
    assert cfg.admin_ids == (111, 222)
    assert cfg.is_admin(111) and not cfg.is_admin(999)
    assert "A" * 10 not in cfg.summary()  # token masked
    assert mask("") == "(خالی)"


def test_db_users_history_favorites_ban_settings(tmp_path):
    db = Database(tmp_path / "test.db")
    user = db.touch_user(42, "arshia", "عرشیا")
    assert user["user_id"] == 42 and not user["banned"]
    assert not db.is_banned(42)
    db.set_banned(42, True)
    assert db.is_banned(42)
    db.set_banned(42, False)
    assert not db.is_banned(42)

    dl_id = db.record_download(user_id=42, url="https://youtu.be/x", platform="youtube",
                               title="تست", quality="720", status="success",
                               bytes_=12345, duration_sec=3.5)
    history = db.history(42)
    assert len(history) == 1 and history[0]["id"] == dl_id
    assert db.toggle_favorite(dl_id, 42) is True
    assert len(db.history(42, favorites_only=True)) == 1
    assert db.toggle_favorite(dl_id, 999) is None  # other user cannot toggle

    assert db.daily_count(42) == 0
    assert db.bump_daily(42) == 1
    assert db.daily_count(42) == 1

    db.set_setting("daily_limit", "5")
    assert db.get_setting("daily_limit") == "5"
    db.set_default_quality(42, "480")
    assert db.get_user(42)["default_quality"] == "480"

    db.log_error("test", "boom")
    assert db.recent_errors(1)[0]["message"] == "boom"

    stats = db.stats()
    assert stats["users_total"] == 1
    assert stats["downloads_total"] == 1
    assert stats["bytes_total"] == 12345
    db.close()
