"""Admin panel (inline). ADMIN_IDS is re-checked on every callback/message."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime

from pyrogram import Client, StopPropagation, filters
from pyrogram.errors import FloodWait
from pyrogram.handlers import CallbackQueryHandler, MessageHandler
from pyrogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from . import system_stats
from .formatting import escape_md, human_bytes, human_duration, truncate
from .handlers import BotContext, safe_edit

log = logging.getLogger("romigrab.admin")


def _is_admin(ctx: BotContext, user_id: int | None) -> bool:
    return ctx.config.is_admin(user_id)


def admin_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📊 آمار", callback_data="adm:stats"),
         InlineKeyboardButton("⬇️ دانلودهای فعال", callback_data="adm:active")],
        [InlineKeyboardButton("👥 کاربران اخیر", callback_data="adm:users"),
         InlineKeyboardButton("🚫 بن / رفع بن", callback_data="adm:banmenu")],
        [InlineKeyboardButton("📣 پیام همگانی", callback_data="adm:broadcast"),
         InlineKeyboardButton("⚙️ تنظیمات", callback_data="adm:settings")],
        [InlineKeyboardButton("🧾 خطاهای اخیر", callback_data="adm:errors"),
         InlineKeyboardButton("🖥 وضعیت سیستم", callback_data="adm:system")],
        [InlineKeyboardButton("📈 گزارش عملکرد", callback_data="adm:perf")],
    ])


def _back() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton("⬅️ برگشت به پنل", callback_data="adm:menu")]])


def register_admin_handlers(app: Client, ctx: BotContext) -> None:
    async def open_panel(_client: Client, message: Message) -> None:
        if not _is_admin(ctx, message.from_user.id):
            return
        ctx.states.pop(message.from_user.id, None)
        await message.reply_text("🛠 پنل مدیریت رُمی‌گراب 🦊", reply_markup=admin_menu())

    app.add_handler(MessageHandler(
        open_panel, filters.private & (filters.command("admin")
                                       | filters.regex(r"^🛠 پنل مدیریت$"))), group=-1)

    async def admin_text(_client: Client, message: Message) -> None:
        """FSM inputs for admin flows. Runs in group 0 before user text handler
        only when an admin state is active; otherwise it must not swallow text."""
        user = message.from_user
        if not _is_admin(ctx, user.id):
            return
        state = ctx.states.get(user.id)
        if not state or not state[0].startswith("admin:"):
            return
        kind, _data = state
        text = (message.text or "").strip()
        if text in ("لغو", "/cancel"):
            ctx.states.pop(user.id, None)
            await message.reply_text("لغو شد.", reply_markup=admin_menu())
            raise StopPropagation
        if kind in ("admin:ban", "admin:unban"):
            if not text.isdigit() or len(text) > 15 or int(text) <= 0:
                await message.reply_text("آیدی عددی معتبر بفرست (فقط عدد) یا «لغو».")
                raise StopPropagation
            target = int(text)
            if kind == "admin:ban" and ctx.config.is_admin(target):
                await message.reply_text("مدیر رو نمی‌تونی بن کنی 🦊")
                raise StopPropagation
            ctx.db.set_banned(target, kind == "admin:ban")
            ctx.states.pop(user.id, None)
            await message.reply_text(
                f"{'🚫 بن شد' if kind == 'admin:ban' else '✅ رفع بن شد'}: `{target}`",
                reply_markup=admin_menu())
        elif kind == "admin:broadcast":
            if not text or len(text) > 4000:
                await message.reply_text(
                    "متن پیام همگانی باید بین ۱ تا ۴۰۰۰ کاراکتر باشه یا «لغو».")
                raise StopPropagation
            ctx.states[user.id] = ("admin:broadcast_confirm", {"text": text})
            await message.reply_text(
                f"پیش‌نمایش پیام همگانی:\n\n{escape_md(text)}\n\nارسال کنم؟",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("✅ ارسال", callback_data="adm:broadcast_send"),
                    InlineKeyboardButton("❌ لغو", callback_data="adm:menu"),
                ]]))
        elif kind == "admin:set_daily":
            if not text.isdigit() or len(text) > 6 or int(text) > 100000:
                await message.reply_text(
                    "عدد معتبر بفرست (0 یعنی نامحدود، حداکثر 100000) یا «لغو».")
                raise StopPropagation
            ctx.db.set_setting("daily_limit", str(int(text)))
            ctx.states.pop(user.id, None)
            await message.reply_text(f"سقف روزانه شد: {text}", reply_markup=admin_menu())
        elif kind == "admin:set_welcome":
            if not text or len(text) > 3500:
                await message.reply_text(
                    "پیام خوش‌آمد باید بین ۱ تا ۳۵۰۰ کاراکتر باشه یا «لغو».")
                raise StopPropagation
            ctx.db.set_setting("welcome_message", text)
            ctx.states.pop(user.id, None)
            await message.reply_text("پیام خوش‌آمد ذخیره شد ✅", reply_markup=admin_menu())
        elif kind == "admin:set_channel":
            if not text or len(text) > 200 or any(ch.isspace() for ch in text):
                await message.reply_text(
                    "آیدی یا لینک کانال رو بدون فاصله بفرست یا «لغو».")
                raise StopPropagation
            ctx.db.set_setting("announce_channel", text)
            ctx.states.pop(user.id, None)
            await message.reply_text("کانال اطلاع‌رسانی ذخیره شد ✅", reply_markup=admin_menu())
        raise StopPropagation

    # Group -2 would run before ban guard; use group 0 but register BEFORE the
    # user text handler is not guaranteed, so user handler skips admin states.
    app.add_handler(MessageHandler(admin_text, filters.private & filters.text), group=-1)

    async def admin_callback(_client: Client, query: CallbackQuery) -> None:
        data = query.data or ""
        if not data.startswith("adm:"):
            return
        user = query.from_user
        if not _is_admin(ctx, user.id):
            await query.answer("دسترسی نداری 🦊", show_alert=True)
            return
        action = data[4:]
        message = query.message
        await query.answer()

        if action == "menu":
            ctx.states.pop(user.id, None)
            await safe_edit(message, "🛠 پنل مدیریت رُمی‌گراب 🦊", reply_markup=admin_menu())
        elif action == "stats":
            s = ctx.db.stats()
            await safe_edit(message, (
                "📊 **آمار رُمی‌گراب**\n"
                f"👥 کاربران: {s['users_total']} (فعال ۲۴ ساعت: {s['users_active_24h']}، "
                f"۷ روز: {s['users_active_7d']})\n"
                f"⬇️ دانلود موفق: {s['downloads_total']} (امروز: {s['downloads_today']})\n"
                f"📦 حجم کل: {human_bytes(s['bytes_total'])}"), reply_markup=_back())
        elif action == "active":
            jobs = ctx.queue.active_jobs()
            if not jobs:
                await safe_edit(message, "الان دانلود فعالی نیست 🦊", reply_markup=_back())
                return
            lines = ["⬇️ **دانلودهای فعال**"]
            rows = []
            for job in jobs:
                lines.append(f"• [{job.id}] کاربر {job.user_id} • {job.status} • "
                             f"{escape_md(truncate(job.title, 40))} • {job.percent:.0f}%")
                rows.append([InlineKeyboardButton(
                    f"❌ لغو {job.id}", callback_data=f"adm:cancel:{job.id}")])
            rows.append([InlineKeyboardButton("⬅️ برگشت", callback_data="adm:menu")])
            await safe_edit(message, "\n".join(lines),
                            reply_markup=InlineKeyboardMarkup(rows))
        elif action.startswith("cancel:"):
            job_id = action.split(":", 1)[1]
            done = ctx.queue.cancel(job_id)
            await safe_edit(message, f"{'لغو شد' if done else 'پیدا نشد'}: {job_id}",
                            reply_markup=_back())
        elif action == "users":
            users = ctx.db.recent_users(15)
            lines = ["👥 **کاربران اخیر**"]
            for u in users:
                banned = " 🚫" if u["banned"] else ""
                lines.append(f"• `{u['user_id']}` "
                             f"@{escape_md(u['username'] or '-')} "
                             f"{escape_md(truncate(u['first_name'], 25))}{banned}")
            await safe_edit(message, "\n".join(lines) or "کاربری نیست", reply_markup=_back())
        elif action == "banmenu":
            await safe_edit(message, "🚫 مدیریت بن", reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("بن کردن", callback_data="adm:ban"),
                 InlineKeyboardButton("رفع بن", callback_data="adm:unban")],
                [InlineKeyboardButton("⬅️ برگشت", callback_data="adm:menu")],
            ]))
        elif action in ("ban", "unban"):
            ctx.states[user.id] = (f"admin:{action}", {})
            await safe_edit(message,
                            "آیدی عددی کاربر رو بفرست (یا «لغو»):", reply_markup=_back())
        elif action == "broadcast":
            ctx.states[user.id] = ("admin:broadcast", {})
            await safe_edit(message, "متن پیام همگانی رو بفرست (یا «لغو»):",
                            reply_markup=_back())
        elif action == "broadcast_send":
            state = ctx.states.pop(user.id, None)
            if not state or state[0] != "admin:broadcast_confirm":
                await safe_edit(message, "پیامی برای ارسال نیست.", reply_markup=_back())
                return
            text = state[1]["text"]
            targets = ctx.db.all_user_ids()
            await safe_edit(message, f"📣 در حال ارسال به {len(targets)} کاربر…")
            sent = failed = 0
            for target in targets:
                try:
                    await app.send_message(target, text)
                    sent += 1
                except FloodWait as exc:
                    await asyncio.sleep(exc.value + 1)
                    try:
                        await app.send_message(target, text)
                        sent += 1
                    except Exception:  # noqa: BLE001
                        failed += 1
                except Exception:  # noqa: BLE001
                    failed += 1
                await asyncio.sleep(0.05)  # ~20 msg/s ceiling
            await safe_edit(message,
                            f"📣 ارسال تموم شد.\n✅ موفق: {sent}\n❌ ناموفق: {failed}",
                            reply_markup=_back())
        elif action == "settings":
            await safe_edit(message, (
                "⚙️ **تنظیمات**\n"
                f"سقف روزانه فعلی: {ctx.daily_limit()} (0 = نامحدود)\n"
                f"کانال اطلاع‌رسانی: {escape_md(ctx.db.get_setting('announce_channel', '') or ctx.config.announce_channel or '—')}\n"
                f"دانلود هم‌زمان: {ctx.config.max_concurrent} (تغییرش از env و نیازمند ری‌استارت)\n"
                f"سقف هر پارت: {ctx.config.max_part_mb} MB (env، نیازمند ری‌استارت)"),
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("تغییر سقف روزانه", callback_data="adm:set_daily")],
                    [InlineKeyboardButton("پیام خوش‌آمد", callback_data="adm:set_welcome")],
                    [InlineKeyboardButton("کانال اطلاع‌رسانی", callback_data="adm:set_channel")],
                    [InlineKeyboardButton("⬅️ برگشت", callback_data="adm:menu")],
                ]))
        elif action in ("set_daily", "set_welcome", "set_channel"):
            ctx.states[user.id] = (f"admin:{action}", {})
            prompts = {
                "set_daily": "سقف دانلود روزانه رو عددی بفرست (0 یعنی نامحدود):",
                "set_welcome": "متن پیام خوش‌آمد جدید رو بفرست:",
                "set_channel": "آیدی/لینک کانال اطلاع‌رسانی رو بفرست:",
            }
            await safe_edit(message, prompts[action], reply_markup=_back())
        elif action == "errors":
            errors = ctx.db.recent_errors(10)
            if not errors:
                await safe_edit(message, "خطایی ثبت نشده 🦊", reply_markup=_back())
                return
            lines = ["🧾 **خطاهای اخیر**"]
            for err in errors:
                when = datetime.fromtimestamp(err["created_at"]).strftime("%m-%d %H:%M")
                lines.append(f"• {when} [{escape_md(err['context'])}] "
                             f"{escape_md(truncate(err['message'], 90))}")
            await safe_edit(message, "\n".join(lines), reply_markup=_back())
        elif action == "system":
            cpu = await asyncio.to_thread(system_stats.process_cpu_percent)
            rss = system_stats.process_rss_bytes()
            _total, _used, free = system_stats.disk_info(ctx.config.download_dir)
            await safe_edit(message, (
                "🖥 **وضعیت سیستم (فقط پروسه ربات)**\n"
                f"CPU پروسه: {cpu:.1f}%\n"
                f"RAM پروسه: {human_bytes(rss)}\n"
                f"دیسک خالی پوشه دانلود: {human_bytes(free)}\n"
                f"دانلود فعال: {len(ctx.queue.active_jobs())}"), reply_markup=_back())
        elif action == "perf":
            s = ctx.db.stats()
            rate = (s["success_total"] / s["attempts_total"] * 100) if s["attempts_total"] else 0
            await safe_edit(message, (
                "📈 **گزارش عملکرد**\n"
                f"تلاش‌ها: {s['attempts_total']} • موفق: {s['success_total']} "
                f"({rate:.0f}%)\n"
                f"میانگین حجم: {human_bytes(s['avg_bytes'])}\n"
                f"میانگین زمان: {human_duration(s['avg_duration'])}"), reply_markup=_back())
        else:
            await safe_edit(message, "این گزینه رو نمی‌شناسم 🦊", reply_markup=_back())
        raise StopPropagation

    app.add_handler(CallbackQueryHandler(admin_callback), group=-1)
