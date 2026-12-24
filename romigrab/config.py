"""Configuration from environment variables only. Secrets are never logged."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

TOKEN_RE = re.compile(r"^\d{5,}:[A-Za-z0-9_-]{30,}$")
HASH_RE = re.compile(r"^[0-9a-fA-F]{32}$")

# Telegram MTProto hard ceiling per uploaded file is ~2000 MiB.
HARD_MAX_PART_MB = 2000


def _load_dotenv(path: Path) -> None:
    """Tiny .env loader (no extra dependency). Real env vars win."""
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def mask(secret: str) -> str:
    if not secret:
        return "(خالی)"
    if len(secret) <= 6:
        return "***"
    return f"{secret[:3]}***{secret[-2:]}"


@dataclass
class Config:
    bot_token: str = ""
    api_id: int = 0
    api_hash: str = ""
    admin_ids: tuple[int, ...] = ()
    max_part_mb: int = 1900
    max_concurrent: int = 2
    per_user_daily_limit: int = 20  # 0 = unlimited
    download_dir: Path = field(default_factory=lambda: Path("downloads"))
    db_path: Path = field(default_factory=lambda: Path("data/romigrab.db"))
    support_username: str = ""
    announce_channel: str = ""
    session_name: str = "romigrab"
    workdir: Path = field(default_factory=lambda: Path("data"))

    @property
    def max_part_bytes(self) -> int:
        return self.max_part_mb * 1024 * 1024

    def is_admin(self, user_id: int | None) -> bool:
        return bool(user_id) and user_id in self.admin_ids

    def validate(self, *, require_secrets: bool = True) -> list[str]:
        """Return a list of human-readable problems (empty = OK)."""
        problems: list[str] = []
        if require_secrets:
            if not self.bot_token:
                problems.append("BOT_TOKEN تنظیم نشده (از @BotFather بگیر و در پنل هاست وارد کن).")
            elif not TOKEN_RE.match(self.bot_token):
                problems.append("BOT_TOKEN شکل درستی ندارد (باید شبیه 123456789:AA... باشد).")
            if not self.api_id:
                problems.append("API_ID تنظیم نشده (از my.telegram.org/apps).")
            if not self.api_hash:
                problems.append("API_HASH تنظیم نشده (از my.telegram.org/apps).")
            elif not HASH_RE.match(self.api_hash):
                problems.append("API_HASH باید ۳۲ کاراکتر هگز باشد.")
            if not self.admin_ids:
                problems.append("ADMIN_IDS خالی است؛ آیدی عددی تلگرام مدیر را وارد کن.")
        if not (10 <= self.max_part_mb <= HARD_MAX_PART_MB):
            problems.append(
                f"MAX_PART_MB باید بین 10 و {HARD_MAX_PART_MB} باشد (سقف MTProto حدود ۲ گیگ است)."
            )
        if not (1 <= self.max_concurrent <= 8):
            problems.append("MAX_CONCURRENT_DOWNLOADS باید بین 1 و 8 باشد.")
        if self.per_user_daily_limit < 0:
            problems.append("PER_USER_DAILY_LIMIT نمی‌تواند منفی باشد (0 یعنی نامحدود).")
        return problems

    def summary(self) -> str:
        return (
            f"BOT_TOKEN={mask(self.bot_token)} API_ID={self.api_id or '(خالی)'} "
            f"API_HASH={mask(self.api_hash)} ADMIN_IDS={list(self.admin_ids)} "
            f"MAX_PART_MB={self.max_part_mb} MAX_CONCURRENT={self.max_concurrent} "
            f"DAILY_LIMIT={self.per_user_daily_limit}"
        )


def _int_env(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def load_config(env_file: str | Path = ".env") -> Config:
    _load_dotenv(Path(env_file))
    admin_raw = os.environ.get("ADMIN_IDS", "")
    admins: list[int] = []
    for part in re.split(r"[,\s]+", admin_raw.strip()):
        if part.isdigit():
            admins.append(int(part))
    cfg = Config(
        bot_token=os.environ.get("BOT_TOKEN", "").strip(),
        api_id=_int_env("API_ID", 0),
        api_hash=os.environ.get("API_HASH", "").strip(),
        admin_ids=tuple(admins),
        max_part_mb=_int_env("MAX_PART_MB", 1900),
        max_concurrent=_int_env("MAX_CONCURRENT_DOWNLOADS", 2),
        per_user_daily_limit=_int_env("PER_USER_DAILY_LIMIT", 20),
        download_dir=Path(os.environ.get("DOWNLOAD_DIR", "downloads")),
        db_path=Path(os.environ.get("DB_PATH", "data/romigrab.db")),
        support_username=os.environ.get("SUPPORT_USERNAME", "").strip().lstrip("@"),
        announce_channel=os.environ.get("ANNOUNCE_CHANNEL", "").strip(),
        session_name=os.environ.get("SESSION_NAME", "romigrab").strip() or "romigrab",
        workdir=Path(os.environ.get("WORKDIR", "data")),
    )
    return cfg
