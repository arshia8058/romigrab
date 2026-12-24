"""yt-dlp download engine. Library API only — user input never reaches a shell."""
from __future__ import annotations

import ipaddress
import re
import shutil
import socket
import threading
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

import yt_dlp
from yt_dlp.utils import DownloadCancelled, DownloadError

from .splitter import ffmpeg_available

QUALITIES = ("best", "720", "480", "mp3")
QUALITY_LABELS = {"best": "بهترین کیفیت", "720": "720p", "480": "480p", "mp3": "MP3 (فقط صدا)"}

# Prefer H.264+AAC in MP4 so Telegram can stream it; never fall back to a
# higher resolution than the user picked (720p must not become 4K).
_FORMATS = {
    "best": "bv*[ext=mp4][vcodec^=avc]+ba[ext=m4a]/bv*+ba/b",
    "720": "bv*[height<=720][ext=mp4][vcodec^=avc]+ba[ext=m4a]"
           "/bv*[height<=720]+ba/b[height<=720]",
    "480": "bv*[height<=480][ext=mp4][vcodec^=avc]+ba[ext=m4a]"
           "/bv*[height<=480]+ba/b[height<=480]",
    "mp3": "ba/b",
}
# Without ffmpeg there is no merging: only pre-combined formats are usable,
# otherwise yt-dlp would deliver separate silent-video + audio files.
_FORMATS_NO_FFMPEG = {
    "best": "b[ext=mp4]/b",
    "720": "b[height<=720][ext=mp4]/b[height<=720]",
    "480": "b[height<=480][ext=mp4]/b[height<=480]",
    "mp3": "ba/b",
}
MEDIA_EXTS = {".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi",
              ".mp3", ".m4a", ".ogg", ".opus", ".wav", ".flac",
              ".jpg", ".jpeg", ".png", ".webp", ".gif"}


class Cancelled(Exception):
    pass


class DownloadFailed(Exception):
    def __init__(self, message: str, *, transient: bool = False, kind: str = "unknown"):
        super().__init__(message)
        self.transient = transient
        self.kind = kind


@dataclass
class MediaInfo:
    url: str
    platform: str
    title: str = ""
    uploader: str = ""
    duration: float | None = None
    thumbnail: str = ""
    entries: int = 1
    estimates: dict[str, int | None] = field(default_factory=dict)


def classify_error(exc: Exception) -> DownloadFailed:
    text = str(exc)
    low = text.lower()
    if isinstance(exc, (DownloadCancelled, Cancelled)) or "cancelled" in low:
        return DownloadFailed("لغو شد", kind="cancelled")
    if "sign in to confirm" in low or "not a bot" in low or "bot check" in low:
        return DownloadFailed(
            "یوتیوب موقتاً جلوی دانلود رو گرفته (چک ربات)؛ چند دقیقه دیگه دوباره تلاش کن 🦊",
            transient=True, kind="botcheck")
    if any(k in low for k in ("private", "login required", "sign in", "age-restricted",
                              "age restricted", "members-only", "premium",
                              "requires payment", "paid")):
        return DownloadFailed(
            "این محتوا خصوصی یا نیازمند ورود/اشتراکه؛ رُمی محتوای خصوصی رو باز نمی‌کنه 🦊",
            kind="private")
    if any(k in low for k in ("requested format is not available",
                              "no video formats", "format is not available")):
        return DownloadFailed(
            "این کیفیت برای این ویدیو موجود نیست؛ کیفیت دیگه‌ای انتخاب کن 🦊",
            kind="format")
    if any(k in low for k in ("unavailable", "not available", "removed", "404",
                              "does not exist")):
        return DownloadFailed("این لینک در دسترس نیست یا حذف شده 🦊", kind="unavailable")
    if any(k in low for k in ("copyright", "blocked in your country", "geo")):
        return DownloadFailed("این محتوا به‌خاطر محدودیت منطقه‌ای/کپی‌رایت در دسترس نیست 🦊",
                              kind="geo")
    if any(k in low for k in ("timed out", "timeout", "connection", "network",
                              "temporary", "429", "too many requests", "503", "502",
                              "403", "forbidden", "eof occurred", "reset by peer")):
        return DownloadFailed("یه خطای موقت شبکه پیش اومد؛ دوباره تلاش کن 🦊",
                              transient=True, kind="network")
    return DownloadFailed("دانلود ناموفق بود؛ لینک رو چک کن و دوباره تلاش کن 🦊",
                          transient=True, kind="unknown")


def _estimate(info: dict, quality: str) -> int | None:
    formats = info.get("formats") or []
    if not formats:
        size = info.get("filesize") or info.get("filesize_approx")
        return int(size) if size else None

    def fsize(fmt: dict) -> int | None:
        size = fmt.get("filesize") or fmt.get("filesize_approx")
        return int(size) if size else None

    if quality == "mp3":
        audios = [f for f in formats if f.get("acodec") not in (None, "none")
                  and f.get("vcodec") in (None, "none")]
        sizes = [s for s in (fsize(f) for f in audios) if s]
        duration = info.get("duration")
        if duration:  # MP3 192kbps estimate
            return int(duration * 192_000 / 8)
        return max(sizes) if sizes else None

    max_h = {"720": 720, "480": 480}.get(quality)
    videos = [f for f in formats if f.get("vcodec") not in (None, "none")
              and (max_h is None or (f.get("height") or 0) <= max_h)]
    audios = [f for f in formats if f.get("acodec") not in (None, "none")
              and f.get("vcodec") in (None, "none")]
    combined = [f for f in videos if f.get("acodec") not in (None, "none")]
    video_only = [f for f in videos if f.get("acodec") in (None, "none")]
    best_combined = max((fsize(f) or 0) for f in combined) if combined else 0
    best_video = max((fsize(f) or 0) for f in video_only) if video_only else 0
    best_audio = max((fsize(f) or 0) for f in audios) if audios else 0
    estimate = max(best_combined, best_video + best_audio if best_video else 0)
    return estimate or None


class Downloader:
    def __init__(self, download_dir: Path):
        self.download_dir = Path(download_dir)

    def _base_opts(self) -> dict:
        return {
            "quiet": True,
            "no_warnings": True,
            "noprogress": True,
            "noplaylist": True,
            "socket_timeout": 30,
            "retries": 3,
            "fragment_retries": 3,
            "concurrent_fragment_downloads": 4,
            "restrictfilenames": True,
        }

    def extract(self, url: str, platform: str) -> MediaInfo:
        """Blocking metadata extraction; call from a thread."""
        # YouTube: a watch URL with &list= must stay a single video, never
        # expand into a playlist. Instagram: carousels are entry lists.
        opts = {**self._base_opts(), "skip_download": True,
                "noplaylist": platform == "youtube", "playlistend": 10}
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=False)
        except Exception as exc:
            raise classify_error(exc) from exc
        if not info:
            raise DownloadFailed("اطلاعاتی از این لینک پیدا نشد 🦊", kind="unavailable")
        entries = info.get("entries")
        if entries:
            entries = [e for e in entries if e]
            first = entries[0] if entries else {}
            media = MediaInfo(
                url=url, platform=platform,
                title=info.get("title") or first.get("title") or "بدون عنوان",
                uploader=info.get("uploader") or first.get("uploader") or "",
                duration=first.get("duration"),
                thumbnail=first.get("thumbnail") or "",
                entries=len(entries),
            )
            for quality in QUALITIES:
                sizes = [_estimate(e, quality) for e in entries]
                # Unknown entry sizes make the total unknown, not smaller.
                media.estimates[quality] = (
                    sum(sizes) if sizes and all(sizes) else None)
            return media
        media = MediaInfo(
            url=url, platform=platform,
            title=info.get("title") or "بدون عنوان",
            uploader=info.get("uploader") or info.get("channel") or "",
            duration=info.get("duration"),
            thumbnail=info.get("thumbnail") or "",
            entries=1,
        )
        for quality in QUALITIES:
            media.estimates[quality] = _estimate(info, quality)
        return media

    def download(self, url: str, quality: str, job_dir: Path,
                 cancel_event: threading.Event,
                 on_progress: Callable[[float, int, int | None], None],
                 platform: str = "youtube") -> list[Path]:
        """Blocking download into job_dir. Returns finished media files."""
        if quality not in QUALITIES:
            raise DownloadFailed("کیفیت نامعتبره 🦊", kind="format")
        job_dir.mkdir(parents=True, exist_ok=True)
        if quality == "mp3" and not ffmpeg_available():
            raise DownloadFailed(
                "روی این هاست FFmpeg نیست، پس تبدیل MP3 ممکن نیست؛ کیفیت ویدیویی رو انتخاب کن 🦊",
                kind="no_ffmpeg")

        def hook(status: dict) -> None:
            if cancel_event.is_set():
                raise DownloadCancelled("cancelled by user")
            if status.get("status") == "downloading":
                total = status.get("total_bytes") or status.get("total_bytes_estimate")
                done = status.get("downloaded_bytes") or 0
                percent = (done / total * 100) if total else 0.0
                on_progress(percent, done, total)

        formats = _FORMATS if ffmpeg_available() else _FORMATS_NO_FFMPEG
        opts = {
            **self._base_opts(),
            "format": formats[quality],
            "outtmpl": str(job_dir / "%(autonumber)03d-%(id)s.%(ext)s"),
            "progress_hooks": [hook],
            "postprocessor_hooks": [
                lambda _status: (_ for _ in ()).throw(DownloadCancelled("cancelled"))
                if cancel_event.is_set() else None],
            "noplaylist": platform == "youtube",
            "playlistend": 10,  # Instagram carousels: cap at 10 items
        }
        # Even when the size estimate was unknown, never let a single file
        # fill the host disk: cap it at free space minus headroom.
        try:
            free = shutil.disk_usage(job_dir).free
            if free > 200 * 1024 * 1024:
                opts["max_filesize"] = free - 100 * 1024 * 1024
        except OSError:
            pass
        if quality == "mp3":
            opts["postprocessors"] = [{
                "key": "FFmpegExtractAudio", "preferredcodec": "mp3",
                "preferredquality": "192",
            }]
        elif ffmpeg_available():
            opts["merge_output_format"] = "mp4"
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                ydl.download([url])
        except DownloadCancelled as exc:
            raise Cancelled() from exc
        except DownloadError as exc:
            if cancel_event.is_set():
                raise Cancelled() from exc
            raise classify_error(exc) from exc
        except Exception as exc:
            if cancel_event.is_set():
                raise Cancelled() from exc
            raise classify_error(exc) from exc

        files = [p for p in sorted(job_dir.iterdir())
                 if p.is_file() and p.suffix.lower() in MEDIA_EXTS
                 and ".part" not in p.name and ".temp" not in p.name
                 and p.stat().st_size > 0]
        if not files:
            raise DownloadFailed("فایلی دانلود نشد؛ شاید محتوا در دسترس نیست 🦊",
                                 transient=True, kind="empty")
        return files


def _public_https(url: str) -> bool:
    """True only for https URLs whose host resolves to public IPs only."""
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname:
        return False
    if parsed.username or parsed.password:
        return False
    try:
        if parsed.port not in (None, 443):
            return False
    except ValueError:
        return False
    try:
        infos = socket.getaddrinfo(parsed.hostname, 443, proto=socket.IPPROTO_TCP)
    except OSError:
        return False
    if not infos:
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if (ip.is_private or ip.is_loopback or ip.is_link_local
                or ip.is_reserved or ip.is_multicast or ip.is_unspecified):
            return False
    return True


class _GuardedRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Re-validate every redirect hop (open redirect -> private IP)."""

    max_redirections = 3

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _public_https(newurl):
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_IMAGE_MAGIC = (b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n", b"GIF8")


def fetch_thumbnail(url: str, dest: Path, *, max_bytes: int = 5 * 1024 * 1024) -> Path | None:
    """Download a thumbnail with SSRF guards (public https hosts only)."""
    if not url or not _public_https(url):
        return None
    try:
        opener = urllib.request.build_opener(_GuardedRedirectHandler)
        request = urllib.request.Request(url, headers={"User-Agent": "RomiGrab/1.0"})
        with opener.open(request, timeout=15) as response:
            content_type = (response.headers.get_content_type() or "")
            if not content_type.startswith("image/"):
                return None
            data = response.read(max_bytes + 1)
        if len(data) > max_bytes or not data:
            return None
        is_webp = len(data) > 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"
        if not (is_webp or data.startswith(_IMAGE_MAGIC)):
            return None
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        return dest
    except Exception:  # noqa: BLE001 - thumbnail is optional; never fail the job
        return None


def free_disk_bytes(path: Path) -> int:
    path.mkdir(parents=True, exist_ok=True)
    return shutil.disk_usage(path).free


_SAFE_NAME = re.compile(r"[^\w\- ]+", re.UNICODE)


def safe_filename(title: str, fallback: str = "romigrab") -> str:
    name = _SAFE_NAME.sub("", title or "").strip().replace(" ", "_")
    return (name[:60] or fallback)
