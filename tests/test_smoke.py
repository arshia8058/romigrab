"""Bot construction smoke test with dummy-format credentials only.
No network call to Telegram is made or claimed."""
from romigrab.app import build_client, build_context, run_check
from romigrab.config import load_config


def test_build_context_and_client(tmp_path, monkeypatch):
    monkeypatch.setenv("DOWNLOAD_DIR", str(tmp_path / "downloads"))
    monkeypatch.setenv("DB_PATH", str(tmp_path / "data" / "romigrab.db"))
    monkeypatch.setenv("WORKDIR", str(tmp_path / "data"))
    config = load_config(env_file="does-not-exist.env")
    assert config.validate() == []
    ctx = build_context(config)
    assert ctx.db.stats()["users_total"] == 0
    client = build_client(config)
    assert client is not None
    ctx.db.close()


def test_check_mode_ok(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("DOWNLOAD_DIR", str(tmp_path / "downloads"))
    monkeypatch.setenv("DB_PATH", str(tmp_path / "data" / "romigrab.db"))
    monkeypatch.setenv("WORKDIR", str(tmp_path / "data"))
    monkeypatch.chdir(tmp_path)
    config = load_config(env_file="does-not-exist.env")
    assert run_check(config) == 0
    out = capsys.readouterr().out
    assert "yt-dlp" in out and "دیتابیس" in out
    assert config.bot_token not in out  # secret never printed
