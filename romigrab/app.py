"""RomiGrab entry point: build the MTProto bot client, --check mode, run."""
from __future__ import annotations

import argparse
import asyncio
import logging
import shutil
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

import yt_dlp
from pyrogram import Client, idle

from . import __version__
from .admin import register_admin_handlers
from .config import Config, load_config, mask
from .db import Database
from .downloader import Downloader
from .formatting import human_bytes
from .handlers import BotContext, register_user_handlers
from .queue_manager import QueueManager
from .splitter import ffmpeg_available

log = logging.getLogger("romigrab")


class SecretMaskFilter(logging.Filter):
    def __init__(self, secrets: list[str]):
        super().__init__()
        self.secrets = [s for s in secrets if s]

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        for secret in self.secrets:
            if secret in message:
                record.msg = message.replace(secret, mask(secret))
                record.args = ()
        return True


def setup_logging(config: Config) -> None:
    log_dir = Path("logs")
    log_dir.mkdir(exist_ok=True)
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    console = logging.StreamHandler()
    console.setFormatter(formatter)
    file_handler = RotatingFileHandler(
        log_dir / "romigrab.log", maxBytes=2 * 1024 * 1024, backupCount=3,
        encoding="utf-8")
    file_handler.setFormatter(formatter)
    secret_filter = SecretMaskFilter([config.bot_token, config.api_hash])
    for handler in (console, file_handler):
        handler.addFilter(secret_filter)
    logging.basicConfig(level=logging.INFO, handlers=[console, file_handler])


def build_context(config: Config) -> BotContext:
    config.download_dir.mkdir(parents=True, exist_ok=True)
    config.workdir.mkdir(parents=True, exist_ok=True)
    db = Database(config.db_path)
    return BotContext(
        config=config,
        db=db,
        downloader=Downloader(config.download_dir),
        queue=QueueManager(max_concurrent=config.max_concurrent),
    )


def build_client(config: Config) -> Client:
    """MTProto client authorized with the BOT token (not a user session)."""
    return Client(
        config.session_name,
        api_id=config.api_id,
        api_hash=config.api_hash,
        bot_token=config.bot_token,
        workdir=str(config.workdir),
        max_concurrent_transmissions=4,
        sleep_threshold=60,
    )


def run_check(config: Config) -> int:
    print(f"RomiGrab v{__version__} — بررسی تنظیمات 🦊")
    print(config.summary())
    problems = config.validate(require_secrets=True)
    for problem in problems:
        print(f"❌ {problem}")
    print(f"{'✅' if ffmpeg_available() else '⚠️'} FFmpeg: "
          f"{shutil.which('ffmpeg') or 'پیدا نشد (MP3 و ادغام کیفیت بالا کار نمی‌کند)'}")
    print(f"✅ yt-dlp: {yt_dlp.version.__version__}")
    try:
        import pyrogram
        print(f"✅ Kurigram/Pyrogram: {pyrogram.__version__}")
    except Exception as exc:  # noqa: BLE001
        print(f"❌ Pyrogram import: {exc}")
        problems.append("pyrogram")
    config.download_dir.mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(config.download_dir).free
    print(f"💾 دیسک خالی پوشه دانلود: {human_bytes(free)}")
    if free < config.max_part_bytes:
        print("⚠️ دیسک خالی از سقف یک پارت کمتر است؛ فایل‌های بزرگ روی این هاست جا نمی‌شوند.")
    try:
        ctx = build_context(config)
        stats = ctx.db.stats()
        print(f"✅ دیتابیس آماده است: {config.db_path} (کاربران: {stats['users_total']})")
        ctx.db.close()
    except Exception as exc:  # noqa: BLE001
        print(f"❌ دیتابیس: {exc}")
        problems.append("db")
    if problems:
        print("نتیجه: تنظیمات کامل نیست؛ موارد بالا را در پنل هاست اصلاح کن.")
        return 1
    print("نتیجه: همه‌چیز آماده اجراست 🦊")
    return 0


async def run_bot(config: Config) -> None:
    setup_logging(config)
    problems = config.validate(require_secrets=True)
    if problems:
        for problem in problems:
            log.error(problem)
        raise SystemExit(1)
    ctx = build_context(config)
    app = build_client(config)
    register_admin_handlers(app, ctx)
    register_user_handlers(app, ctx)
    log.info("RomiGrab v%s starting (%s)", __version__, config.summary())
    await app.start()
    me = await app.get_me()
    log.info("Online as @%s (id=%s)", me.username, me.id)
    print(f"🦊 RomiGrab online as @{me.username}")
    try:
        await idle()
    finally:
        log.info("Shutting down…")
        await app.stop()
        ctx.db.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="romigrab", description="رُمی‌گراب 🦊")
    parser.add_argument("--check", action="store_true",
                        help="فقط تنظیمات و محیط را بررسی کن و خارج شو")
    parser.add_argument("--version", action="store_true")
    args = parser.parse_args(argv)
    if args.version:
        print(__version__)
        return 0
    config = load_config()
    if args.check:
        return run_check(config)
    try:
        asyncio.run(run_bot(config))
    except KeyboardInterrupt:
        print("\nخداحافظ 🦊")
    return 0


if __name__ == "__main__":
    sys.exit(main())
