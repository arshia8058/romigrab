"""Strict URL validation. Only public YouTube / Instagram links are accepted.

Anything else (other hosts, private/loopback/link-local addresses, non-http
schemes, URLs with embedded credentials) is rejected before yt-dlp ever sees
it, which also closes the SSRF door.
"""
from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from urllib.parse import urlparse

YOUTUBE_HOSTS = {
    "youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com",
    "youtu.be", "www.youtu.be", "youtube-nocookie.com", "www.youtube-nocookie.com",
}
INSTAGRAM_HOSTS = {"instagram.com", "www.instagram.com", "m.instagram.com"}

_YT_PATH = re.compile(r"^/(watch|shorts/[\w-]+|live/[\w-]+|embed/[\w-]+|v/[\w-]+|playlist)")
_YT_SHORT = re.compile(r"^/[\w-]{6,}")
_IG_PATH = re.compile(r"^/(reel|reels|p|tv)/[\w-]+")
_URL_IN_TEXT = re.compile(r"https?://[^\s<>\"'()\[\]]+", re.IGNORECASE)


@dataclass(frozen=True)
class LinkInfo:
    url: str
    platform: str  # "youtube" | "instagram"


def extract_url(text: str) -> str | None:
    match = _URL_IN_TEXT.search(text or "")
    if not match:
        return None
    return match.group(0).rstrip(".,،؛!?؟")


def _host_is_private(host: str) -> bool:
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return host in {"localhost"} or host.endswith(".local") or host.endswith(".internal")
    return ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast


def validate_url(url: str) -> LinkInfo | None:
    """Return LinkInfo for an allowed public link, else None."""
    if not url or len(url) > 2048:
        return None
    try:
        parsed = urlparse(url.strip())
    except ValueError:
        return None
    if parsed.scheme not in {"http", "https"}:
        return None
    if parsed.username or parsed.password:
        return None
    host = (parsed.hostname or "").lower()
    if not host or _host_is_private(host):
        return None
    path = parsed.path or "/"
    if host in YOUTUBE_HOSTS:
        if host.endswith("youtu.be"):
            return LinkInfo(url, "youtube") if _YT_SHORT.match(path) else None
        return LinkInfo(url, "youtube") if _YT_PATH.match(path) else None
    if host in INSTAGRAM_HOSTS:
        return LinkInfo(url, "instagram") if _IG_PATH.match(path) else None
    return None


def classify_text(text: str) -> LinkInfo | None:
    url = extract_url(text)
    return validate_url(url) if url else None
