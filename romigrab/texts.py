"""Persian copy — playful fox personality, exact numbers."""
from __future__ import annotations

from .formatting import escape_md, human_bytes, human_duration, progress_bar, truncate

WELCOME = (
    "سلام! من **رُمی‌گرابم** 🦊\n"
    "روباه دانلودر شیطون؛ لینک یوتیوب یا اینستاگرام رو بنداز جلوم تا شکارش کنم.\n\n"
    "💪 هر فایل تا حدود **۲ گیگ** یک‌تکه، بزرگ‌ترش رو خودکار تکه‌تکه می‌فرستم.\n"
    "🎵 ویدیو، ریلز، عکس، پست چندرسانه‌ای و MP3.\n\n"
    "فقط محتوایی رو بفرست که اجازه دانلودش رو داری؛ پست خصوصی رو باز نمی‌کنم."
)

HELP = (
    "🦊 **راهنمای رُمی‌گراب**\n\n"
    "۱) لینک یوتیوب یا اینستاگرام رو بفرست (یا از منو انتخاب کن)\n"
    "۲) کیفیت رو انتخاب کن: بهترین، 720p، 480p یا MP3\n"
    "۳) صبر کن تا شکارم تموم بشه و فایل رو بفرستم\n\n"
    "• فایل‌های بالای ~۲ گیگ خودکار چند پارت می‌شن\n"
    "• تاریخچه و علاقه‌مندی‌ها از منوی اصلی در دسترسه\n"
    "• وسط دانلود می‌تونی لغوش کنی\n"
    "• فقط محتوای عمومی و مجاز؛ خصوصی‌ها رو دور نمی‌زنم"
)

MENU_YOUTUBE = "دانلود از YouTube"
MENU_INSTAGRAM = "دانلود از Instagram"
MENU_QUICK = "دانلود سریع"
MENU_HISTORY = "تاریخچه من"
MENU_FAVORITES = "علاقه‌مندی‌ها"
MENU_HELP = "راهنمای بات"
MENU_SETTINGS = "تنظیمات"
MENU_SUPPORT = "پشتیبانی"

ASK_YOUTUBE = "لینک ویدیو یوتیوب رو بفرست 🎬 منتظرم شکار کنم!"
ASK_INSTAGRAM = "لینک ریلز یا پست اینستاگرام رو بفرست 📸 بذار ببینم چی داری!"
ASK_QUICK = "لینک رو بنداز؛ خودم می‌فهمم یوتیوبه یا اینستاگرام و با کیفیت پیش‌فرضت میارمش 🦊"
CHECKING = "🔍 دارم لینک رو بو می‌کشم… یه لحظه!"
BAD_LINK = (
    "این لینک رو نمی‌شناسم 🦊 فقط لینک عمومی یوتیوب "
    "(watch / shorts / live) و اینستاگرام (reel / p / tv) قبول می‌کنم."
)
WRONG_PLATFORM = "این لینک {got} ـه، نه {want}! ولی اشکالی نداره، همون رو شکار می‌کنم 😏"
BANNED = "متأسفانه دسترسیت به ربات بسته شده 🦊"
DUPLICATE = "همین دانلود الان در حال انجامه؛ صبر کن تموم بشه 🦊"


def metadata_text(title: str, uploader: str, duration, entries: int) -> str:
    lines = [f"🎬 **{escape_md(truncate(title, 100))}**"]
    if uploader:
        lines.append(f"👤 {escape_md(truncate(uploader, 60))}")
    if duration:
        lines.append(f"⏱ {human_duration(duration)}")
    if entries and entries > 1:
        lines.append(f"🖼 پست چندرسانه‌ای: {entries} آیتم")
    lines.append("\nکیفیت رو انتخاب کن 👇")
    return "\n".join(lines)


def queued_text(position: int, title: str) -> str:
    return (f"🦊 توی صف شکار گذاشتمش! جایگاهت: {position}\n"
            f"🎬 {escape_md(truncate(title, 80))}")


def downloading_text(title: str, percent: float, done: int, total) -> str:
    total_text = human_bytes(total) if total else "نامشخص"
    return (f"⬇️ دارم شکار می‌کنم…\n🎬 {escape_md(truncate(title, 80))}\n"
            f"{progress_bar(percent)} {percent:.0f}%\n"
            f"{human_bytes(done)} از {total_text}")


def uploading_text(title: str, percent: float, part: int = 1, parts: int = 1) -> str:
    part_text = f" (پارت {part} از {parts})" if parts > 1 else ""
    return (f"⬆️ دارم برات می‌فرستم{part_text}…\n🎬 {escape_md(truncate(title, 80))}\n"
            f"{progress_bar(percent)} {percent:.0f}%")


def success_text(title: str, size: int, parts: int = 1, playable: bool = True) -> str:
    text = f"✅ شکار تموم شد! 🦊\n🎬 {escape_md(truncate(title, 80))}\n📦 {human_bytes(size)}"
    if parts > 1:
        text += f"\n🧩 در {parts} پارت فرستادم."
        if not playable:
            text += ("\nبرای چسبوندن پارت‌ها: توی ویندوز `copy /b file.part001+file.part002 file` "
                     "و توی لینوکس/مک `cat file.part* > file`")
    return text


def too_big_for_disk(estimated: int, free: int) -> str:
    return (
        "اوه! این فایل برای دیسک هاست زیادی بزرگه 🦊💾\n"
        f"حجم تقریبی فایل: {human_bytes(estimated)}\n"
        f"فضای خالی هاست: {human_bytes(free)}\n"
        "کیفیت پایین‌تری انتخاب کن یا بعداً دوباره تلاش کن."
    )


def daily_limit_text(limit: int) -> str:
    return f"سهمیه امروزت تموم شد 🦊 (روزی {limit} دانلود). فردا دوباره بیا شکار!"


CANCELLED_TEXT = "لغوش کردم 🦊 فایل ناقص رو هم پاک کردم، خیالت راحت."
CANCEL_BUTTON = "❌ لغو دانلود"
RETRY_BUTTON = "🔁 تلاش دوباره"
