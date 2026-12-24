"""User-facing handlers and the download job runner."""
from __future__ import annotations

import asyncio
import logging
import shutil
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from pyrogram import Client, StopPropagation, filters
from pyrogram.errors import FloodWait, MessageNotModified
from pyrogram.handlers import CallbackQueryHandler, MessageHandler
from pyrogram.types import (
    CallbackQuery,
    InputMediaPhoto,
    InputMediaVideo,
    Message,
)

from . import keyboards, texts
from .assistant import Assistant
from .config import Config
from .db import Database
from .downloader import (
    QUALITIES,
    Cancelled,
    Downloader,
    DownloadFailed,
    fetch_thumbnail,
    free_disk_bytes,
)
from .formatting import escape_md, human_bytes, truncate
from .queue_manager import DuplicateJob, Job, QueueManager
from .splitter import SplitCancelled, split_file
from .urls import classify_text, extract_url, validate_url

log = logging.getLogger("romigrab.handlers")
VIDEO_EXTS = {".mp4", ".mov", ".m4v"}
AUDIO_EXTS = {".mp3", ".m4a", ".ogg", ".opus", ".wav", ".flac"}
PHOTO_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
PENDING_TTL = 900
STATE_TTL = 900
PAGE_SIZE = 8


@dataclass
class BotContext:
    config: Config
    db: Database
    downloader: Downloader
    queue: QueueManager
    assistant: Assistant = field(default_factory=Assistant)
    states: dict[int, tuple[str, dict]] = field(default_factory=dict)
    pending: dict[str, dict] = field(default_factory=dict)
    retries: dict[str, dict] = field(default_factory=dict)
    extracting: set[int] = field(default_factory=set)

    def daily_limit(self) -> int:
        raw = self.db.get_setting("daily_limit", "")
        if raw.isdigit():
            return int(raw)
        return self.config.per_user_daily_limit

    def welcome_text(self) -> str:
        return self.db.get_setting("welcome_message", "") or texts.WELCOME

    def prune_pending(self) -> None:
        now = time.time()
        for store in (self.pending, self.retries):
            expired = [k for k, v in store.items() if v.get("expires", 0) < now]
            for key in expired:
                store.pop(key, None)


def _is_media_message(message: Message) -> bool:
    return bool(getattr(message, "photo", None) or getattr(message, "video", None)
                or getattr(message, "document", None)
                or getattr(message, "animation", None))


async def safe_edit(message: Message, text: str, **kwargs) -> None:
    """Edit a status message; media messages need caption edits, not text."""
    if _is_media_message(message):
        text = text[:1024]
    for attempt in (1, 2):
        try:
            if _is_media_message(message):
                await message.edit_caption(text, **kwargs)
            else:
                await message.edit_text(text, **kwargs)
            return
        except MessageNotModified:
            return
        except FloodWait as exc:
            if attempt == 2 or exc.value > 120:
                return
            await asyncio.sleep(exc.value + 1)
        except Exception:  # status edits must never kill a job
            log.debug("status edit failed", exc_info=True)
            return


def _touch(ctx: BotContext, user) -> dict:
    return ctx.db.touch_user(user.id, user.username or "", user.first_name or "")


def _parse_int(raw: str) -> int | None:
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


# --------------------------------------------------------------------------
# Download pipeline
# --------------------------------------------------------------------------
async def start_extraction(ctx: BotContext, message: Message, url: str,
                           platform: str, *, quick: bool = False) -> None:
    user = message.from_user
    _touch(ctx, user)
    if user.id in ctx.extracting:
        await message.reply_text("یه لحظه صبر کن، دارم لینک قبلی رو بررسی می‌کنم 🦊")
        return
    limit = ctx.daily_limit()
    if limit and ctx.db.daily_count(user.id) >= limit and not ctx.config.is_admin(user.id):
        await message.reply_text(texts.daily_limit_text(limit))
        return
    status = await message.reply_text(texts.CHECKING)
    ctx.extracting.add(user.id)
    try:
        info = await asyncio.to_thread(ctx.downloader.extract, url, platform)
    except DownloadFailed as exc:
        ctx.db.log_error("extract", f"{url} :: {exc}")
        await safe_edit(status, str(exc))
        return
    finally:
        ctx.extracting.discard(user.id)
    if quick:
        record = ctx.db.get_user(user.id) or {}
        quality = record.get("default_quality") or "best"
        if quality not in QUALITIES or (
                platform == "instagram" and quality not in ("best", "mp3")):
            quality = "best"
        await enqueue(ctx, message, status, url, platform, quality,
                      info.title, info.estimates.get(quality), user=user)
        return
    ctx.prune_pending()
    token = uuid.uuid4().hex[:16]
    ctx.pending[token] = {
        "user_id": user.id, "url": url, "platform": platform,
        "title": info.title, "estimates": info.estimates,
        "expires": time.time() + PENDING_TTL,
    }
    caption = texts.metadata_text(info.title, info.uploader, info.duration, info.entries)
    markup = keyboards.quality_keyboard(token, info.estimates, platform)
    thumb_path = None
    if info.thumbnail:
        thumb_path = await asyncio.to_thread(
            fetch_thumbnail, info.thumbnail,
            ctx.config.download_dir / f"thumb-{token}.jpg")
    if thumb_path:
        try:
            await message.reply_photo(str(thumb_path), caption=caption[:1024],
                                      reply_markup=markup)
            try:
                await status.delete()
            except Exception:
                log.debug("status delete failed", exc_info=True)
        except Exception:  # noqa: BLE001 - fall back to a text status message
            await safe_edit(status, caption, reply_markup=markup)
        finally:
            thumb_path.unlink(missing_ok=True)
    else:
        await safe_edit(status, caption, reply_markup=markup)


async def enqueue(ctx: BotContext, message: Message, status: Message, url: str,
                  platform: str, quality: str, title: str,
                  estimated: int | None, user=None) -> None:
    user = user or message.from_user
    if quality not in QUALITIES:
        await safe_edit(status, "کیفیت نامعتبره؛ لینک رو دوباره بفرست 🦊")
        return
    if estimated:
        free = free_disk_bytes(ctx.config.download_dir)
        headroom = max(100 * 1024 * 1024, int(estimated * 0.1))
        # Splitting a >part file needs the original plus its parts on disk.
        needed = estimated + headroom
        if estimated > ctx.config.max_part_bytes:
            needed = estimated * 2 + headroom
        if needed > free:
            await safe_edit(status, texts.too_big_for_disk(estimated, free))
            return
    is_admin = ctx.config.is_admin(user.id)
    limit = ctx.daily_limit()
    reserved = False
    if limit and not is_admin:
        if not ctx.db.try_reserve_daily(user.id, limit):
            await safe_edit(status, texts.daily_limit_text(limit))
            return
        reserved = True
    job = Job(user_id=user.id, url=url, platform=platform, quality=quality,
              title=title, estimated_bytes=estimated)

    async def on_cancelled(cancelled_job: Job) -> None:
        if reserved:
            ctx.db.refund_daily(user.id)
        ctx.db.record_download(
            user_id=user.id, url=url, platform=platform, title=title,
            quality=quality, status="cancelled")
        await safe_edit(status, texts.CANCELLED_TEXT)

    job.on_cancelled = on_cancelled
    try:
        await ctx.queue.submit(job, lambda j: run_job(ctx, message, status, j))
    except DuplicateJob as exc:
        if reserved:
            ctx.db.refund_daily(user.id)
        await safe_edit(status, str(exc))
        return
    position = ctx.queue.queue_position(job)
    await safe_edit(status, texts.queued_text(max(position, 1), title),
                    reply_markup=keyboards.cancel_keyboard(job.id))


async def _progress_monitor(ctx: BotContext, status: Message, job: Job,
                            progress: dict) -> None:
    last_text = ""
    while job.status in ("queued", "downloading", "uploading"):
        await asyncio.sleep(3)
        if job.status == "downloading":
            text = texts.downloading_text(job.title, job.percent,
                                          progress.get("done", 0), progress.get("total"))
        elif job.status == "uploading":
            text = texts.uploading_text(job.title, job.upload_percent,
                                        progress.get("part", 1), progress.get("parts", 1))
        else:
            continue
        if text != last_text:
            last_text = text
            await safe_edit(status, text,
                            reply_markup=keyboards.cancel_keyboard(job.id))


async def _send_file(ctx: BotContext, message: Message, path: Path, caption: str,
                     job: Job, progress: dict, part: int, parts: int) -> None:
    def on_upload(current: int, total: int) -> None:
        if total:
            job.upload_percent = min(100.0, current / total * 100)
        progress["part"], progress["parts"] = part, parts

    ext = path.suffix.lower()
    kwargs = {"caption": caption[:1024], "progress": on_upload}
    if ext in VIDEO_EXTS:
        await message.reply_video(str(path), supports_streaming=True, **kwargs)
    elif ext in AUDIO_EXTS:
        await message.reply_audio(str(path), **kwargs)
    elif ext in PHOTO_EXTS and path.stat().st_size <= 10 * 1024 * 1024:
        await message.reply_photo(str(path), caption=caption[:1024],
                                  progress=on_upload)
    else:
        await message.reply_document(str(path), **kwargs)


async def _await_thread(awaitable, job: Job):
    """Await a blocking thread job; on cancellation, signal it and WAIT for
    the thread to actually stop before cleanup/semaphore release."""
    task = asyncio.ensure_future(awaitable)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        job.cancel_event.set()
        try:
            await task
        except Exception:
            log.debug("cancelled thread raised", exc_info=True)
        raise


async def run_job(ctx: BotContext, message: Message, status: Message, job: Job) -> None:
    started = time.time()
    job_dir = ctx.config.download_dir / job.id
    progress: dict = {}
    monitor = asyncio.create_task(_progress_monitor(ctx, status, job, progress))
    total_bytes = 0
    parts_sent = 0
    playable = True
    try:
        job.status = "downloading"

        def on_progress(percent: float, done: int, total) -> None:
            job.percent = max(0.0, min(100.0, percent))
            progress["done"], progress["total"] = done, total

        files = await _await_thread(
            asyncio.to_thread(
                ctx.downloader.download, job.url, job.quality, job_dir,
                job.cancel_event, on_progress, job.platform),
            job)
        if job.cancel_event.is_set():
            raise Cancelled()
        total_bytes = sum(p.stat().st_size for p in files)
        job.status = "uploading"

        group_files = [p for p in files
                       if p.suffix.lower() in VIDEO_EXTS | PHOTO_EXTS]
        can_group = (
            len(files) > 1 and len(group_files) == len(files) and len(files) <= 10
            and all(p.stat().st_size <= ctx.config.max_part_bytes for p in files)
            and all(p.stat().st_size <= 10 * 1024 * 1024
                    for p in files if p.suffix.lower() in PHOTO_EXTS))
        if can_group:
            group = []
            for index, path in enumerate(files):
                caption = escape_md(truncate(job.title, 200)) if index == 0 else ""
                if path.suffix.lower() in PHOTO_EXTS:
                    group.append(InputMediaPhoto(str(path), caption=caption))
                else:
                    group.append(InputMediaVideo(str(path), caption=caption,
                                                 supports_streaming=True))
            await message.reply_media_group(group)
            parts_sent = len(files)
        else:
            # Split and send one file at a time so the disk never holds the
            # parts of every file at once.
            for path in files:
                if job.cancel_event.is_set():
                    raise Cancelled()
                parts, is_playable = await _await_thread(
                    asyncio.to_thread(
                        split_file, path, ctx.config.max_part_bytes,
                        job_dir / "parts", job.cancel_event),
                    job)
                playable = playable and is_playable
                for part_no, part_path in enumerate(parts, start=1):
                    if job.cancel_event.is_set():
                        raise Cancelled()
                    caption = escape_md(truncate(job.title, 200))
                    if len(parts) > 1:
                        caption += f"\n🧩 پارت {part_no} از {len(parts)}"
                    await _send_file(ctx, message, part_path, caption, job,
                                     progress, parts_sent + 1,
                                     parts_sent + len(parts))
                    parts_sent += 1
                    if part_path != path:
                        part_path.unlink(missing_ok=True)
                path.unlink(missing_ok=True)
        job.status = "done"
        ctx.db.record_download(
            user_id=job.user_id, url=job.url, platform=job.platform, title=job.title,
            quality=job.quality, status="success", bytes_=total_bytes,
            duration_sec=time.time() - started)
        await safe_edit(status, texts.success_text(job.title, total_bytes,
                                                   parts_sent, playable))
    except (Cancelled, SplitCancelled, asyncio.CancelledError):
        job.status = "cancelled"
        ctx.db.record_download(
            user_id=job.user_id, url=job.url, platform=job.platform, title=job.title,
            quality=job.quality, status="cancelled",
            duration_sec=time.time() - started)
        await safe_edit(status, texts.CANCELLED_TEXT)
        if job.cancel_event.is_set():
            # Re-raise only for real task cancellation so the queue records
            # it; a plain Cancelled from the engine is already handled.
            current = asyncio.current_task()
            if current is not None and current.cancelling():
                raise
    except DownloadFailed as exc:
        job.status = "failed"
        ctx.db.record_download(
            user_id=job.user_id, url=job.url, platform=job.platform, title=job.title,
            quality=job.quality, status="failed", error=str(exc),
            duration_sec=time.time() - started)
        ctx.db.log_error("download", f"{job.url} :: {exc}")
        markup = None
        if exc.transient:
            markup = _retry_markup(ctx, job)
        await safe_edit(status, str(exc), reply_markup=markup)
    except FloodWait as exc:
        job.status = "failed"
        ctx.db.log_error("floodwait", str(exc))
        ctx.db.record_download(
            user_id=job.user_id, url=job.url, platform=job.platform, title=job.title,
            quality=job.quality, status="failed", error=f"FloodWait {exc.value}",
            duration_sec=time.time() - started)
        await safe_edit(
            status,
            f"تلگرام گفت {exc.value} ثانیه صبر کن 🦊 بعد دوباره تلاش کن.",
            reply_markup=_retry_markup(ctx, job))
    except Exception as exc:  # last-resort guard; details go to logs/DB
        job.status = "failed"
        log.exception("job %s failed", job.id)
        ctx.db.log_error("job", repr(exc))
        ctx.db.record_download(
            user_id=job.user_id, url=job.url, platform=job.platform, title=job.title,
            quality=job.quality, status="failed", error=repr(exc),
            duration_sec=time.time() - started)
        await safe_edit(status, "یه خطای غیرمنتظره پیش اومد 🦊 دوباره تلاش کن.",
                        reply_markup=_retry_markup(ctx, job))
    finally:
        monitor.cancel()
        try:
            await monitor
        except asyncio.CancelledError:
            pass
        shutil.rmtree(job_dir, ignore_errors=True)


def _retry_markup(ctx: BotContext, job: Job):
    ctx.prune_pending()
    token = uuid.uuid4().hex[:16]
    ctx.retries[token] = {
        "user_id": job.user_id, "url": job.url, "platform": job.platform,
        "quality": job.quality, "title": job.title,
        "estimated": job.estimated_bytes, "expires": time.time() + PENDING_TTL}
    return keyboards.retry_keyboard(token)


# --------------------------------------------------------------------------
# Registration
# --------------------------------------------------------------------------
def register_user_handlers(app: Client, ctx: BotContext) -> None:
    async def ban_guard(_client: Client, update) -> None:
        user = getattr(update, "from_user", None)
        if user and not ctx.config.is_admin(user.id) and ctx.db.is_banned(user.id):
            if isinstance(update, CallbackQuery):
                await update.answer(texts.BANNED, show_alert=True)
            raise StopPropagation

    app.add_handler(MessageHandler(ban_guard, filters.private), group=-2)
    app.add_handler(CallbackQueryHandler(ban_guard), group=-2)

    async def start(_client: Client, message: Message) -> None:
        _touch(ctx, message.from_user)
        ctx.states.pop(message.from_user.id, None)
        await message.reply_text(
            ctx.welcome_text(),
            reply_markup=keyboards.main_menu(ctx.config.is_admin(message.from_user.id)))

    async def help_cmd(_client: Client, message: Message) -> None:
        _touch(ctx, message.from_user)
        await message.reply_text(texts.HELP)

    app.add_handler(MessageHandler(start, filters.private & filters.command("start")))
    app.add_handler(MessageHandler(help_cmd, filters.private & filters.command("help")))

    async def history_view(message_or_query, page: int, favorites_only: bool) -> None:
        user = message_or_query.from_user
        page = max(0, page)
        # Fetch one extra row to know whether a next page really exists.
        items = ctx.db.history(user.id, limit=PAGE_SIZE + 1, offset=page * PAGE_SIZE,
                               favorites_only=favorites_only)
        has_next = len(items) > PAGE_SIZE
        items = items[:PAGE_SIZE]
        if not items and page > 0:
            await history_view(message_or_query, page - 1, favorites_only)
            return
        title = "⭐ علاقه‌مندی‌هات" if favorites_only else "🕘 تاریخچه دانلودهات"
        if not items:
            text = f"{title}\n\nهنوز چیزی اینجا نیست 🦊 یه لینک بفرست تا شکار کنیم!"
            markup = None
        else:
            lines = [title, ""]
            for item in items:
                star = "⭐" if item["favorite"] else "▫️"
                lines.append(f"{star} [{item['id']}] "
                             f"{escape_md(truncate(item['title'], 55))} "
                             f"• {human_bytes(item['bytes'])}")
            lines.append("\n⬇️ دانلود مجدد • ☆ علاقه‌مندی")
            text = "\n".join(lines)
            markup = keyboards.history_keyboard(items, page, favorites_only,
                                                has_next=has_next)
        if isinstance(message_or_query, CallbackQuery) or hasattr(
                message_or_query, "answer"):
            await safe_edit(message_or_query.message, text, reply_markup=markup)
            await message_or_query.answer()
        else:
            await message_or_query.reply_text(text, reply_markup=markup)

    async def text_handler(_client: Client, message: Message) -> None:
        user = message.from_user
        if user is None:
            return
        _touch(ctx, user)
        text = (message.text or message.caption or "").strip()

        # Admin FSM states are handled in admin.py (group -1 runs first).
        state = ctx.states.get(user.id)
        if state and state[0].startswith("admin:"):
            return
        if state and state[1].get("expires", 0) < time.time():
            ctx.states.pop(user.id, None)
            state = None

        def set_state(platform, quick=False):
            ctx.states[user.id] = ("await_link", {
                "platform": platform, "quick": quick,
                "expires": time.time() + STATE_TTL})

        if text == texts.MENU_YOUTUBE:
            set_state("youtube")
            await message.reply_text(texts.ASK_YOUTUBE)
            return
        if text == texts.MENU_INSTAGRAM:
            set_state("instagram")
            await message.reply_text(texts.ASK_INSTAGRAM)
            return
        if text == texts.MENU_QUICK:
            set_state(None, quick=True)
            await message.reply_text(texts.ASK_QUICK)
            return
        if text == texts.MENU_HISTORY:
            await history_view(message, 0, False)
            return
        if text == texts.MENU_FAVORITES:
            await history_view(message, 0, True)
            return
        if text == texts.MENU_HELP:
            await message.reply_text(texts.HELP)
            return
        if text == texts.MENU_SETTINGS:
            record = ctx.db.get_user(user.id) or {}
            await message.reply_text(
                "⚙️ تنظیمات رُمی‌گراب\nکیفیت پیش‌فرض برای «دانلود سریع» رو انتخاب کن:",
                reply_markup=keyboards.settings_keyboard(
                    record.get("default_quality") or "best"))
            return
        if text == texts.MENU_SUPPORT:
            if ctx.config.support_username:
                await message.reply_text(
                    f"پشتیبانی رُمی‌گراب 🦊\n@{ctx.config.support_username}")
            else:
                await message.reply_text("پشتیبانی هنوز تنظیم نشده؛ به مدیر ربات خبر بده 🦊")
            return
        if text == "🛠 پنل مدیریت":
            return  # handled by admin.py
        if text.startswith("/"):
            await message.reply_text(
                "این دستور رو نمی‌شناسم 🦊 /start رو بزن یا لینک بفرست.")
            return

        link = classify_text(text)
        if link:
            state_data = state[1] if state and state[0] == "await_link" else {}
            ctx.states.pop(user.id, None)
            wanted = state_data.get("platform")
            if wanted and wanted != link.platform:
                await message.reply_text(texts.WRONG_PLATFORM.format(
                    got="یوتیوب" if link.platform == "youtube" else "اینستاگرام",
                    want="یوتیوب" if wanted == "youtube" else "اینستاگرام"))
            await start_extraction(ctx, message, link.url, link.platform,
                                   quick=bool(state_data.get("quick")))
            return
        if extract_url(text):
            await message.reply_text(texts.BAD_LINK)
            return
        await message.reply_text(ctx.assistant.reply(text))

    app.add_handler(MessageHandler(
        text_handler,
        filters.private & (filters.text | filters.caption)
        & ~filters.command(["start", "help", "admin"])))

    async def callback_handler(_client: Client, query: CallbackQuery) -> None:
        data = query.data or ""
        user = query.from_user
        if user is None:
            await query.answer()
            return
        _touch(ctx, user)
        if data.startswith(("adm:", "admin:")):
            return  # admin.py
        # The bot is private-chat only; ignore callbacks from groups.
        chat = getattr(query.message, "chat", None)
        chat_type = getattr(getattr(chat, "type", None), "value", None)
        if chat is not None and chat_type is not None and chat_type != "private":
            await query.answer("رُمی فقط توی چت خصوصی کار می‌کنه 🦊", show_alert=True)
            return
        if data.startswith("dl:"):
            parts = data.split(":", 2)
            if len(parts) != 3:
                await query.answer("این انتخاب معتبر نیست 🦊", show_alert=True)
                return
            _, token, quality = parts
            pending = ctx.pending.get(token)
            if not pending or pending["user_id"] != user.id \
                    or pending["expires"] < time.time():
                if pending and pending["expires"] < time.time():
                    ctx.pending.pop(token, None)
                await query.answer("این انتخاب منقضی شده؛ لینک رو دوباره بفرست 🦊",
                                   show_alert=True)
                return
            allowed = QUALITIES if pending["platform"] == "youtube" else ("best", "mp3")
            if quality not in allowed:
                await query.answer("این کیفیت معتبر نیست 🦊", show_alert=True)
                return
            ctx.pending.pop(token, None)
            await query.answer("بزن بریم شکار! 🦊")
            await enqueue(ctx, query.message, query.message, pending["url"],
                          pending["platform"], quality, pending["title"],
                          pending["estimates"].get(quality), user=user)
        elif data.startswith("dlx:"):
            token = data.split(":", 1)[1]
            pending = ctx.pending.get(token)
            if pending and pending["user_id"] == user.id:
                ctx.pending.pop(token, None)
                await safe_edit(query.message, "لغو شد 🦊 لینک بعدی رو بفرست.")
            await query.answer("بی‌خیال شدیم 🦊")
        elif data.startswith("cancel:"):
            job_id = data.split(":", 1)[1]
            job = ctx.queue.jobs.get(job_id)
            if job and (job.user_id == user.id or ctx.config.is_admin(user.id)):
                ctx.queue.cancel(job_id)
                await query.answer("در حال لغو… 🦊")
            else:
                await query.answer("این دانلود پیدا نشد.", show_alert=True)
        elif data.startswith("retry:"):
            token = data.split(":", 1)[1]
            retry = ctx.retries.get(token)
            if not retry or retry["user_id"] != user.id \
                    or retry.get("expires", 0) < time.time():
                if retry and retry.get("expires", 0) < time.time():
                    ctx.retries.pop(token, None)
                await query.answer("تلاش مجدد منقضی شده؛ لینک رو دوباره بفرست 🦊",
                                   show_alert=True)
                return
            ctx.retries.pop(token, None)
            await query.answer("دوباره شکار می‌کنم! 🦊")
            await enqueue(ctx, query.message, query.message, retry["url"],
                          retry["platform"], retry["quality"], retry["title"],
                          retry["estimated"], user=user)
        elif data.startswith("re:"):
            download_id = _parse_int(data.split(":", 1)[1])
            item = ctx.db.get_download(download_id) if download_id else None
            if not item or item["user_id"] != user.id:
                await query.answer("پیدا نشد 🦊", show_alert=True)
                return
            link = validate_url(item["url"])
            if not link:
                await query.answer("لینک این مورد معتبر نیست.", show_alert=True)
                return
            await query.answer("دوباره میارمش 🦊")
            await start_extraction(ctx, query.message, link.url, link.platform)
        elif data.startswith("favt:"):
            download_id = _parse_int(data.split(":", 1)[1])
            result = (ctx.db.toggle_favorite(download_id, user.id)
                      if download_id else None)
            if result is None:
                await query.answer("پیدا نشد 🦊", show_alert=True)
            else:
                await query.answer("⭐ به علاقه‌مندی‌ها اضافه شد" if result
                                   else "از علاقه‌مندی‌ها برداشته شد")
        elif data.startswith("hist:"):
            page = _parse_int(data.split(":", 1)[1])
            if page is None:
                await query.answer()
                return
            await history_view(query, page, False)
        elif data.startswith("fav:"):
            page = _parse_int(data.split(":", 1)[1])
            if page is None:
                await query.answer()
                return
            await history_view(query, page, True)
        elif data.startswith("setq:"):
            quality = data.split(":", 1)[1]
            if quality not in QUALITIES or not ctx.db.set_default_quality(user.id, quality):
                await query.answer("این کیفیت معتبر نیست 🦊", show_alert=True)
                return
            await query.answer("ذخیره شد ✅")
            await safe_edit(query.message,
                            "⚙️ تنظیمات رُمی‌گراب\nکیفیت پیش‌فرض برای «دانلود سریع» رو انتخاب کن:",
                            reply_markup=keyboards.settings_keyboard(quality))
        else:
            await query.answer()

    app.add_handler(CallbackQueryHandler(callback_handler))
