"""Rule-based assistant (no AI APIs).

Intent matching is deliberately isolated behind `Assistant.reply()` so a real
AI provider can be plugged in later without touching handlers.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

_FA_MAP = str.maketrans({"ي": "ی", "ك": "ک", "ة": "ه", "ؤ": "و", "إ": "ا", "أ": "ا"})
_DIACRITICS = re.compile(r"[ً-ٰٟ]")


def normalize(text: str) -> str:
    text = (text or "").translate(_FA_MAP)
    text = _DIACRITICS.sub("", text)
    text = text.replace("‌", " ").lower()
    return re.sub(r"\s+", " ", text).strip()


@dataclass(frozen=True)
class Intent:
    name: str
    keywords: tuple[str, ...]
    reply: str


INTENTS: tuple[Intent, ...] = (
    Intent("greeting", ("سلام", "درود", "hello", "hi", "hey", "چطوری", "خوبی"),
           "سلام سلام! 🦊 رُمی‌ام، روباه دانلودر شیطون. لینک یوتیوب یا اینستاگرام رو بنداز جلوم تا شکارش کنم!"),
    Intent("howto", ("چطور دانلود", "چجوری دانلود", "چگونه دانلود", "how to download", "چطوری کار"),
           "خیلی راحته 😎 لینک ویدیو یوتیوب یا ریلز/پست اینستاگرام رو همینجا بفرست، "
           "کیفیت رو انتخاب کن، بقیه‌ش با منه. برای صوت هم گزینه MP3 دارم."),
    Intent("quality", ("کیفیت", "720", "480", "mp3", "صدا فقط", "فقط صدا", "quality"),
           "راهنمای کیفیت 🦊\n• بهترین: بالاترین کیفیت ممکن، حجم بیشتر\n"
           "• 720p: تعادل سرعت و کیفیت، انتخاب پیشنهادی من\n• 480p: سبک و سریع\n"
           "• MP3: فقط صدا، برای موزیک و پادکست عالیه"),
    Intent("limits", ("سقف", "حداکثر حجم", "چند گیگ", "محدودیت", "limit", "2 گیگ", "دو گیگ"),
           "هر فایل رو تا حدود ۲ گیگ یک‌تکه می‌فرستم 💪 بزرگ‌تر از اون رو خودکار "
           "تکه‌تکه می‌کنم و پشت سر هم می‌فرستم؛ یعنی عملاً سقفی نداری، فقط صبرت رو می‌خوام!"),
    Intent("error_help", ("خطا", "ارور", "error", "نشد", "کار نمیکنه", "کار نمی کنه", "دانلود نمیشه"),
           "اوه، یه جای کار لنگیده؟ 🦊 اینا رو چک کن:\n"
           "• لینک عمومی باشه (پست خصوصی اینستاگرام رو نمی‌تونم و نباید باز کنم)\n"
           "• لینک کامل و درست کپی شده باشه\n• یه بار دیگه تلاش کن، گاهی یوتیوب بدقلقی می‌کنه\n"
           "اگه باز نشد، از بخش پشتیبانی به مدیر خبر بده."),
    Intent("support", ("پشتیبانی", "مدیر", "support", "admin", "تماس"),
           "برای پشتیبانی از دکمه «پشتیبانی» توی منوی اصلی استفاده کن تا راه ارتباط با مدیر رو نشونت بدم 🦊"),
    Intent("thanks", ("ممنون", "مرسی", "دمت گرم", "thanks", "thank you", "عالی بود"),
           "قربونت! 🦊🧡 رُمی همیشه در کمینه؛ لینک بعدی رو بنداز!"),
    Intent("who", ("تو کی هستی", "اسمت چیه", "who are you", "رمی کیه"),
           "من رُمی‌گرابم 🦊 روباه دانلودر شیطون؛ از یوتیوب و اینستاگرام شکار می‌کنم "
           "و تا ۲ گیگ رو یک‌تکه تحویل می‌دم."),
    Intent("help", ("راهنما", "کمک", "help", "منو", "دستور"),
           "منوی اصلی پایین صفحه‌ست 🦊 دانلود یوتیوب، اینستاگرام، دانلود سریع، "
           "تاریخچه و علاقه‌مندی‌ها. یا فقط لینک رو بفرست، خودم می‌فهمم چیه!"),
)

FALLBACK = (
    "هوم… اینو نفهمیدم 🦊 ولی لینک یوتیوب یا اینستاگرام بفرستی، فوری شکارش می‌کنم! "
    "برای دیدن امکانات هم «راهنما» رو بزن."
)


class Assistant:
    """Swap `reply()` with an AI-backed implementation later if desired."""

    def detect(self, text: str) -> str | None:
        normalized = normalize(text)
        if not normalized:
            return None
        best: tuple[int, str] | None = None
        for intent in INTENTS:
            score = 0
            for kw in intent.keywords:
                needle = normalize(kw)
                if needle.isascii():
                    # Word boundaries: "hi" must not fire inside "this".
                    if re.search(rf"(?<![a-z0-9]){re.escape(needle)}(?![a-z0-9])",
                                 normalized):
                        score += 1
                elif needle in normalized:
                    score += 1
            if score and (best is None or score > best[0]):
                best = (score, intent.name)
        return best[1] if best else None

    def reply(self, text: str) -> str:
        name = self.detect(text)
        if name is None:
            return FALLBACK
        for intent in INTENTS:
            if intent.name == name:
                return intent.reply
        return FALLBACK
