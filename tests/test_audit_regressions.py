"""Regression tests from the v1.0.1 deep-debug audit. No live Telegram."""
import asyncio
import logging
import sqlite3
import threading
import time
from types import SimpleNamespace

import pytest
from pyrogram.errors import FloodWait

from romigrab.admin import register_admin_handlers
from romigrab.app import _MaskingFormatter
from romigrab.assistant import Assistant
from romigrab.config import Config, load_config
from romigrab.db import Database
from romigrab.downloader import (
    _FORMATS,
    Cancelled,
    Downloader,
    _estimate,
    classify_error,
    fetch_thumbnail,
)
from romigrab.formatting import escape_md
from romigrab.handlers import (
    BotContext,
    enqueue,
    register_user_handlers,
    run_job,
    safe_edit,
)
from romigrab.queue_manager import Job, QueueManager
from romigrab.splitter import SplitCancelled, binary_split, split_file
from romigrab.urls import classify_text, validate_url

# ---------------------------------------------------------------- config ---

def test_dotenv_bom_export_quotes_comments_duplicates(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_bytes(
        b"\xef\xbb\xbfexport BOT_TOKEN='111111:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA'\r\n"
        b"API_ID=42 # comment\r\n"
        b"API_HASH=" + b"a" * 32 + b"\r\n"
        b"ADMIN_IDS=111,111,222\r\n"
        b"MAX_PART_MB=100\r\nMAX_PART_MB=200\r\n")
    for key in ("BOT_TOKEN", "API_ID", "API_HASH", "ADMIN_IDS", "MAX_PART_MB"):
        monkeypatch.delenv(key, raising=False)
    cfg = load_config(env)
    assert cfg.api_id == 42
    assert cfg.admin_ids == (111, 222)
    assert cfg.max_part_mb == 200  # duplicate: last wins
    assert cfg.validate() == []


def test_dotenv_empty_panel_var_does_not_shadow(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("API_ID=777\n")
    monkeypatch.setenv("API_ID", "")  # hosts often create empty panel vars
    assert load_config(env).api_id == 777
    monkeypatch.setenv("API_ID", "888")  # non-empty panel var still wins
    assert load_config(env).api_id == 888


def test_config_invalid_int_and_session_traversal(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("API_ID=abc\nSESSION_NAME=../../evil\nADMIN_IDS=111,nope\n")
    for key in ("API_ID", "SESSION_NAME", "ADMIN_IDS"):
        monkeypatch.delenv(key, raising=False)
    problems = load_config(env).validate(require_secrets=False)
    assert any("API_ID" in p for p in problems)
    assert any("SESSION_NAME" in p for p in problems)
    assert any("ADMIN_IDS" in p for p in problems)
    assert Config(session_name="../x").validate(require_secrets=False)


# ------------------------------------------------------------------ urls ---

def test_url_hardening():
    assert validate_url("https://www.youtube.com:8443/watch?v=abc123") is None
    assert validate_url("https://www.youtube.com./watch?v=abc123") is not None
    assert validate_url("https://www.youtube.com/watch") is None
    assert validate_url("https://www.youtube.com/playlist?list=PLabc123") is None
    assert validate_url("https://www.instagram.com/some.user/reel/Cabc123/") is not None
    assert validate_url("https://www.youtube.com\\@evil.com/watch?v=abc123") is None
    info = classify_text("bad https://example.com/x good https://youtu.be/abc123XYZ")
    assert info and info.platform == "youtube"


def test_assistant_word_boundaries():
    assert Assistant().detect("this video is great") is None
    assert Assistant().detect("hi there") == "greeting"


def test_escape_md_neutralises_delimiters():
    out = escape_md("**x** `y` [a](https://e.com) <b>z</b>")
    assert "**" not in out and "`" not in out and "](" not in out
    assert "<b>" not in out


# -------------------------------------------------------------------- db ---

def test_db_migration_from_old_schema(tmp_path):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE users (user_id INTEGER PRIMARY KEY);"
        "CREATE TABLE downloads (id INTEGER PRIMARY KEY, user_id INTEGER,"
        " url TEXT, platform TEXT);"
        "INSERT INTO users VALUES (42);")
    conn.commit()
    conn.close()
    db = Database(path)
    user = db.touch_user(42, "arshia", "عرشیا")
    assert user["username"] == "arshia"
    db.touch_user(42, "", "")  # must not blank known values
    assert db.get_user(42)["username"] == "arshia"
    db.close()
    db.close()  # idempotent


def test_db_daily_reserve_refund_and_clamps(tmp_path):
    db = Database(tmp_path / "t.db")
    assert db.try_reserve_daily(1, 2)
    assert db.try_reserve_daily(1, 2)
    assert not db.try_reserve_daily(1, 2)
    db.refund_daily(1)
    assert db.try_reserve_daily(1, 2)
    assert db.history(1, limit=-5, offset=-10) == []
    assert db.set_default_quality(1, "bogus") is False
    db.close()


# ----------------------------------------------------------------- queue ---

@pytest.mark.asyncio
async def test_queue_cancel_while_queued_notifies():
    queue = QueueManager(max_concurrent=1)
    started = asyncio.Event()
    notified = []

    async def blocker(job):
        job.status = "downloading"
        started.set()
        await asyncio.sleep(30)

    async def never(job):  # pragma: no cover - must not run
        raise AssertionError("cancelled queued job ran")

    first = Job(user_id=1, url="https://youtu.be/a", platform="youtube", quality="best")
    second = Job(user_id=2, url="https://youtu.be/b", platform="youtube", quality="best")

    async def on_cancelled(job):
        notified.append(job.id)

    second.on_cancelled = on_cancelled
    await queue.submit(first, blocker)
    await asyncio.wait_for(started.wait(), timeout=5)
    await queue.submit(second, never)
    assert queue.cancel(second.id)
    await asyncio.sleep(0.2)
    assert notified == [second.id]
    assert second.status == "cancelled"
    await queue.shutdown()
    assert first.status == "cancelled"


@pytest.mark.asyncio
async def test_queue_runner_crash_is_recorded():
    queue = QueueManager(max_concurrent=1)

    async def boom(job):
        raise RuntimeError("boom")

    job = Job(user_id=1, url="https://youtu.be/a", platform="youtube", quality="best")
    await queue.submit(job, boom)
    await asyncio.wait_for(job.task, timeout=5)
    assert job.status == "failed"


# -------------------------------------------------------------- splitter ---

def test_splitter_validation_and_cancel(tmp_path):
    source = tmp_path / "f.bin"
    source.write_bytes(b"x" * 100)
    with pytest.raises(ValueError):
        binary_split(source, 0, tmp_path / "p")
    with pytest.raises(ValueError):
        split_file(source, -1, tmp_path / "p")
    event = threading.Event()
    event.set()
    with pytest.raises(SplitCancelled):
        binary_split(source, 10, tmp_path / "p2", event)


# ------------------------------------------------------------ downloader ---

def test_classify_botcheck_before_private():
    err = classify_error(Exception("Sign in to confirm you're not a bot"))
    assert err.kind == "botcheck" and err.transient
    err = classify_error(Exception("Requested format is not available"))
    assert err.kind == "format" and not err.transient


def test_quality_format_never_exceeds_choice():
    assert "bv*+ba/b" not in _FORMATS["720"].split("/")[-1]
    assert _FORMATS["720"].endswith("b[height<=720]")
    assert _FORMATS["480"].endswith("b[height<=480]")


def test_estimate_does_not_double_count_combined():
    info = {"duration": 100, "formats": [
        {"vcodec": "avc", "acodec": "aac", "height": 720, "filesize": 1000},
        {"vcodec": "none", "acodec": "aac", "filesize": 500},
    ]}
    assert _estimate(info, "720") == 1000


def test_thumbnail_rejects_http_and_private(tmp_path, monkeypatch):
    assert fetch_thumbnail("http://example.com/x.jpg", tmp_path / "t.jpg") is None
    import romigrab.downloader as dl
    monkeypatch.setattr(
        dl.socket, "getaddrinfo",
        lambda *a, **k: [(2, 1, 6, "", ("127.0.0.1", 443))])
    assert fetch_thumbnail("https://evil.example/x.jpg", tmp_path / "t.jpg") is None


def test_download_invalid_quality(tmp_path):
    downloader = Downloader(tmp_path)
    with pytest.raises(Exception) as excinfo:
        downloader.download("https://youtu.be/abc123", "bogus", tmp_path / "j",
                            threading.Event(), lambda *a: None)
    assert "کیفیت" in str(excinfo.value)


# -------------------------------------------------------------- handlers ---

class FakeUser:
    def __init__(self, user_id=42, username="arshia", first_name="عرشیا"):
        self.id = user_id
        self.username = username
        self.first_name = first_name


class FakeMessage:
    def __init__(self, user=None, text="", photo=None):
        self.from_user = user or FakeUser()
        self.text = text
        self.caption = None
        self.photo = photo
        self.video = None
        self.document = None
        self.animation = None
        self.chat = SimpleNamespace(type=SimpleNamespace(value="private"))
        self.replies = []
        self.edits = []
        self.caption_edits = []
        self.sent = []

    async def reply_text(self, text, **kwargs):
        msg = FakeMessage(self.from_user, text)
        self.replies.append((text, kwargs))
        return msg

    async def reply_photo(self, path, caption="", **kwargs):
        self.sent.append(("photo", path, caption))
        return FakeMessage(self.from_user)

    async def reply_video(self, path, caption="", **kwargs):
        self.sent.append(("video", path, caption))
        return FakeMessage(self.from_user)

    async def reply_audio(self, path, caption="", **kwargs):
        self.sent.append(("audio", path, caption))
        return FakeMessage(self.from_user)

    async def reply_document(self, path, caption="", **kwargs):
        self.sent.append(("document", path, caption))
        return FakeMessage(self.from_user)

    async def reply_media_group(self, group, **kwargs):
        self.sent.append(("group", group, ""))
        return [FakeMessage(self.from_user)]

    async def edit_text(self, text, **kwargs):
        self.edits.append((text, kwargs))
        return self

    async def edit_caption(self, text, **kwargs):
        self.caption_edits.append((text, kwargs))
        return self

    async def delete(self):
        return True


class FakeQuery:
    def __init__(self, data, user=None, message=None):
        self.data = data
        self.from_user = user or FakeUser()
        self.message = message or FakeMessage(self.from_user)
        self.answers = []

    async def answer(self, text=None, show_alert=False):
        self.answers.append((text, show_alert))


class FakeApp:
    def __init__(self):
        self.handlers = []  # (group, handler)

    def add_handler(self, handler, group=0):
        self.handlers.append((group, handler))

    async def send_message(self, target, text):
        return FakeMessage()


def make_ctx(tmp_path, **config_kwargs):
    config = Config(bot_token="1" * 9 + ":" + "A" * 35, api_id=1,
                    api_hash="a" * 32, admin_ids=(999,),
                    download_dir=tmp_path / "downloads",
                    db_path=tmp_path / "data" / "db.sqlite",
                    workdir=tmp_path / "data", **config_kwargs)
    config.download_dir.mkdir(parents=True, exist_ok=True)
    return BotContext(config=config, db=Database(config.db_path),
                      downloader=Downloader(config.download_dir),
                      queue=QueueManager(max_concurrent=1))


def registered(ctx):
    app = FakeApp()
    register_admin_handlers(app, ctx)
    register_user_handlers(app, ctx)
    return app


def callback_of(app):
    # User callback handler is the last CallbackQueryHandler in group 0.
    handlers = [h for g, h in app.handlers
                if g == 0 and h.__class__.__name__ == "CallbackQueryHandler"]
    return handlers[-1].callback


@pytest.mark.asyncio
async def test_safe_edit_photo_message_uses_caption():
    message = FakeMessage(photo=object())
    await safe_edit(message, "وضعیت")
    assert message.caption_edits and not message.edits


@pytest.mark.asyncio
async def test_safe_edit_floodwait_retries(monkeypatch):
    message = FakeMessage()
    calls = {"n": 0}
    original = message.edit_text

    async def flaky(text, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise FloodWait(value=0)
        return await original(text, **kwargs)

    message.edit_text = flaky
    await safe_edit(message, "سلام")
    assert calls["n"] == 2 and message.edits


@pytest.mark.asyncio
async def test_callback_forged_data_does_not_crash(tmp_path):
    ctx = make_ctx(tmp_path)
    app = registered(ctx)
    callback = callback_of(app)
    for data in ("re:abc", "hist:xyz", "fav:-3", "setq:bogus", "dl:onlyone",
                 "favt:notanumber", "unknown:thing"):
        query = FakeQuery(data)
        await callback(app, query)  # must answer, not raise
        assert query.answers, data
    ctx.db.close()


@pytest.mark.asyncio
async def test_callback_foreign_pending_not_destroyed(tmp_path):
    ctx = make_ctx(tmp_path)
    app = registered(ctx)
    callback = callback_of(app)
    ctx.pending["tok123"] = {
        "user_id": 42, "url": "https://youtu.be/abc123", "platform": "youtube",
        "title": "t", "estimates": {"best": 1}, "expires": time.time() + 600}
    foreign = FakeQuery("dl:tok123:best", user=FakeUser(777))
    await callback(app, foreign)
    assert "tok123" in ctx.pending  # owner's choice survives
    foreign_cancel = FakeQuery("dlx:tok123", user=FakeUser(777))
    await callback(app, foreign_cancel)
    assert "tok123" in ctx.pending
    ctx.db.close()


@pytest.mark.asyncio
async def test_enqueue_daily_reserve_and_duplicate_refund(tmp_path):
    ctx = make_ctx(tmp_path, per_user_daily_limit=1)
    message = FakeMessage()
    status = FakeMessage()
    await enqueue(ctx, message, status, "https://youtu.be/abc123", "youtube",
                  "best", "t", None)
    assert ctx.db.daily_count(42) == 1
    # Same job again: daily limit hit before duplicate check, no extra burn.
    await enqueue(ctx, message, FakeMessage(), "https://youtu.be/abc123",
                  "youtube", "best", "t", None)
    assert ctx.db.daily_count(42) == 1
    await ctx.queue.shutdown()
    ctx.db.close()


@pytest.mark.asyncio
async def test_run_job_cancel_waits_for_download_thread(tmp_path):
    ctx = make_ctx(tmp_path)
    stopped = threading.Event()

    def slow_download(url, quality, job_dir, cancel_event, on_progress,
                      platform="youtube"):
        job_dir.mkdir(parents=True, exist_ok=True)
        (job_dir / "partial.part").write_bytes(b"x")
        cancel_event.wait(timeout=10)
        stopped.set()
        raise Cancelled()

    ctx.downloader.download = slow_download
    message, status = FakeMessage(), FakeMessage()
    job = Job(user_id=42, url="https://youtu.be/abc123", platform="youtube",
              quality="best", title="t")
    task = asyncio.create_task(run_job(ctx, message, status, job))
    await asyncio.sleep(0.3)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert stopped.is_set()  # thread finished before cleanup returned
    assert not (ctx.config.download_dir / job.id).exists()
    assert job.status == "cancelled"
    ctx.db.close()


@pytest.mark.asyncio
async def test_run_job_audio_not_sent_as_media_group(tmp_path):
    ctx = make_ctx(tmp_path)

    def fake_download(url, quality, job_dir, cancel_event, on_progress,
                      platform="youtube"):
        job_dir.mkdir(parents=True, exist_ok=True)
        files = []
        for name in ("001-a.mp4", "002-b.mp3"):
            path = job_dir / name
            path.write_bytes(b"x" * 100)
            files.append(path)
        return files

    ctx.downloader.download = fake_download
    message, status = FakeMessage(), FakeMessage()
    job = Job(user_id=42, url="https://youtu.be/abc123", platform="youtube",
              quality="best", title="t")
    await run_job(ctx, message, status, job)
    kinds = [kind for kind, _path, _cap in message.sent]
    assert kinds == ["video", "audio"]
    assert job.status == "done"
    ctx.db.close()


# ----------------------------------------------------------------- admin ---

@pytest.mark.asyncio
async def test_admin_ban_admin_and_broadcast_length(tmp_path):
    ctx = make_ctx(tmp_path)
    app = registered(ctx)
    admin_text = [h for g, h in app.handlers
                  if g == -1 and h.__class__.__name__ == "MessageHandler"][-1].callback
    admin = FakeUser(999)
    ctx.states[999] = ("admin:ban", {})
    from pyrogram import StopPropagation
    with pytest.raises(StopPropagation):
        await admin_text(app, FakeMessage(admin, "999"))
    assert not ctx.db.is_banned(999)
    ctx.states[999] = ("admin:broadcast", {})
    with pytest.raises(StopPropagation):
        await admin_text(app, FakeMessage(admin, "x" * 5000))
    assert ctx.states[999][0] == "admin:broadcast"  # not advanced
    ctx.db.close()


def test_secret_masking_formatter_scrubs_traceback():
    formatter = _MaskingFormatter("%(message)s", ["supersecrettoken"])
    try:
        raise RuntimeError("leaked supersecrettoken here")
    except RuntimeError:
        import sys
        record = logging.LogRecord("t", logging.ERROR, __file__, 1,
                                   "failed", (), sys.exc_info())
    out = formatter.format(record)
    assert "supersecrettoken" not in out
