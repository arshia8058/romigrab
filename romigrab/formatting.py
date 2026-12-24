"""Human-friendly formatting (Persian UI)."""
from __future__ import annotations


def human_bytes(n: float | None) -> str:
    if n is None or n < 0:
        return "نامشخص"
    n = float(n)
    if n < 1024:
        return f"{int(n)} بایت"
    for unit in ("KB", "MB", "GB", "TB"):
        n /= 1024
        if n < 1024 or unit == "TB":
            return f"{n:.1f} {unit}" if n < 100 else f"{n:.0f} {unit}"
    return f"{n:.1f} TB"


def human_duration(seconds: float | None) -> str:
    if not seconds or seconds < 0:
        return "نامشخص"
    s = int(seconds)
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    if h:
        return f"{h}:{m:02d}:{sec:02d}"
    return f"{m}:{sec:02d}"


def progress_bar(percent: float, width: int = 12) -> str:
    percent = max(0.0, min(100.0, percent))
    filled = round(width * percent / 100)
    return "▰" * filled + "▱" * (width - filled)


def truncate(text: str | None, limit: int = 90) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"



def escape_md(text: str | None) -> str:
    """Neutralise user-controlled text for Pyrogram markdown parse mode.

    Pyrogram markdown recognises ** __ -- ~~ || ` and [text](url), and the
    result is then parsed as HTML, so angle brackets must go too. Delimiters
    are broken with a zero-width space instead of backslashes (which
    Pyrogram would show literally).
    """
    out = (text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    out = out.replace("`", "ˋ")
    for delim in ("**", "__", "--", "~~", "||", "]("):
        out = out.replace(delim, delim[0] + "\u200b" + delim[1:])
    return out
