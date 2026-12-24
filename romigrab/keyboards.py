"""Keyboards (reply main menu + inline actions)."""
from __future__ import annotations

from pyrogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)

from . import texts
from .downloader import QUALITY_LABELS
from .formatting import human_bytes


def main_menu(is_admin: bool = False) -> ReplyKeyboardMarkup:
    rows = [
        [KeyboardButton(texts.MENU_YOUTUBE), KeyboardButton(texts.MENU_INSTAGRAM)],
        [KeyboardButton(texts.MENU_QUICK), KeyboardButton(texts.MENU_HISTORY)],
        [KeyboardButton(texts.MENU_FAVORITES), KeyboardButton(texts.MENU_HELP)],
        [KeyboardButton(texts.MENU_SETTINGS), KeyboardButton(texts.MENU_SUPPORT)],
    ]
    if is_admin:
        rows.append([KeyboardButton("🛠 پنل مدیریت")])
    return ReplyKeyboardMarkup(rows, resize_keyboard=True)


def quality_keyboard(token: str, estimates: dict, platform: str) -> InlineKeyboardMarkup:
    order = ["best", "720", "480", "mp3"] if platform == "youtube" else ["best", "mp3"]
    buttons = []
    for quality in order:
        estimate = estimates.get(quality)
        label = QUALITY_LABELS[quality]
        if estimate:
            label += f" • ~{human_bytes(estimate)}"
        buttons.append([InlineKeyboardButton(label, callback_data=f"dl:{token}:{quality}")])
    buttons.append([InlineKeyboardButton("بی‌خیال 🦊", callback_data=f"dlx:{token}")])
    return InlineKeyboardMarkup(buttons)


def cancel_keyboard(job_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton(texts.CANCEL_BUTTON, callback_data=f"cancel:{job_id}")]])


def retry_keyboard(token: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton(texts.RETRY_BUTTON, callback_data=f"retry:{token}")]])


def history_keyboard(items: list[dict], page: int, favorites_only: bool,
                     has_next: bool = False) -> InlineKeyboardMarkup:
    prefix = "fav" if favorites_only else "hist"
    rows = []
    for item in items:
        star = "⭐" if item.get("favorite") else "☆"
        rows.append([
            InlineKeyboardButton(f"⬇️ {item['id']}", callback_data=f"re:{item['id']}"),
            InlineKeyboardButton(star, callback_data=f"favt:{item['id']}"),
        ])
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton("⬅️ قبلی", callback_data=f"{prefix}:{page - 1}"))
    if has_next:
        nav.append(InlineKeyboardButton("بعدی ➡️", callback_data=f"{prefix}:{page + 1}"))
    if nav:
        rows.append(nav)
    return InlineKeyboardMarkup(rows)


def settings_keyboard(current_quality: str) -> InlineKeyboardMarkup:
    rows = []
    for quality, label in QUALITY_LABELS.items():
        mark = "✅ " if quality == current_quality else ""
        rows.append([InlineKeyboardButton(
            f"{mark}کیفیت پیش‌فرض: {label}", callback_data=f"setq:{quality}")])
    return InlineKeyboardMarkup(rows)
