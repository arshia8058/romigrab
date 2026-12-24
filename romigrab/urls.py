"""Strict URL validation. Only public YouTube / Instagram links are accepted.

Anything else (other hosts, private/loopback/link-local addresses, non-http
schemes, URLs with embedded credentials or non-standard ports) is rejected
before yt-dlp ever sees it, which also closes the SSRF door.
"""
from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from urllib.parse import parse_qs, urlparse

YOUTUBE_HOSTS = {
    "youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com",
    "youtu.be", "www.youtu.be", "youtube-nocookie.com", "www.youtube-nocookie.com",
}
INSTAGRAM_HOSTS = {"instagram.com", "www.instagram.com", "m.instagram.com"}

_YT_ID = r"[\w-]{3,20}"
_YT_PATH = re.compile(rf"^/(shorts|live|embed|v)/{_YT_ID}/?$")
_YT_SHORT = re.compile(rf"^/{_YT_ID}/?$")
_IG_PATH = re.compile(r"^/(?:[\w.]{1,30}/)?(reel|reels|p|tv)/[\w-]+/?$")
_URL_IN_TEXT = re.compile(r"https?://[^\s<>\"'()\[\]]+", re.IGNORECASE)
_TRAILING = ".,،؛!?؟»«"


@dataclass(frozen=True)
class LinkInfo:
    url: str
    platform: str  # "youtube" | "instagram"


def extract_urls(text: str) -> list[str]:
    return [m.group(0).rstrip(_TRAILING) for m in _URL_IN_TEXT.finditer(text or "")]


def extract_url(text: str) -> str | None:
    urls = extract_urls(text)
    return urls[0] if urls else None


def _host_is_private(host: str) -> bool:
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return host == "localhost" or host.endswith((".local", ".internal"))
    return (ip.is_private or ip.is_loopback or ip.is_link_local
            or ip.is_reserved or ip.is_multicast or ip.is_unspecified)


def validate_url(url: str) -> LinkInfo | None:
    """Return LinkInfo for an allowed public link, else None."""
    if not url or len(url) > 2048:
        return None
    url = url.strip()
    if any(ord(ch) < 0x20 for ch in url) or "\\" in url:
        return None
    try:
        parsed = urlparse(url)
        port = parsed.port  # raises ValueError on a malformed port
    except ValueError:
        return None
    if parsed.scheme not in {"http", "https"}:
        return None
    if parsed.username or parsed.password:
        return None
    if port is not None and port not in (80, 443):
        return None
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host or _host_is_private(host):
        return None
    # Reject non-ASCII / punycode look-alike hosts outright: the allowlist
    # below only contains plain ASCII names anyway.
    try:
        host.encode("ascii")
    except UnicodeEncodeError:
        return None
    path = parsed.path or "/"
    if host in YOUTUBE_HOSTS:
        if host.endswith("youtu.be"):
            return LinkInfo(url, "youtube") if _YT_SHORT.match(path) else None
        if path.rstrip("/") == "/watch":
            video_id = (parse_qs(parsed.query).get("v") or [""])[0]
            if re.fullmatch(_YT_ID, video_id):
                return LinkInfo(url, "youtube")
            return None
        return LinkInfo(url, "youtube") if _YT_PATH.match(path) else None
    if host in INSTAGRAM_HOSTS:
        return LinkInfo(url, "instagram") if _IG_PATH.match(path) else None
    return None


def classify_text(text: str) -> LinkInfo | None:
    """First valid YouTube/Instagram link in the text, if any."""
    for url in extract_urls(text):
        info = validate_url(url)
        if info:
            return info
    return None
