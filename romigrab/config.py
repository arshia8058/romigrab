"""Configuration from environment variables / .env file. Secrets never logged."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

TOKEN_RE = re.compile(r"^\d{5,}:[A-Za-z0-9_-]{30,}$")
HASH_RE = re.compile(r"^[0-9a-fA-F]{32}$")
SESSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
USERNAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{4,31}$")

# Telegram MTProto hard ceiling per uploaded file is ~2000 MiB.
HARD_MAX_PART_MB = 2000


def _parse_dotenv(path: Path) -> dict[str, str]:
    """Tiny .env parser (no extra dependency).

    Handles BOM, CRLF, ``export KEY=value``, quoted values, inline comments
    on unquoted values and duplicate keys (last one wins). Does not mutate
    os.environ, so repeated load_config() calls stay correct.
    """
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    text = path.read_text(encoding="utf-8-sig", errors="ignore")
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if not key:
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        else:
            value = re.split(r"\s+#", value, maxsplit=1)[0].strip()
        values[key] = value
    return values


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
    parse_errors: tuple[str, ...] = ()

    @property
    def max_part_bytes(self) -> int:
        return self.max_part_mb * 1024 * 1024

    def is_admin(self, user_id: int | None) -> bool:
        return bool(user_id) and user_id in self.admin_ids

    def validate(self, *, require_secrets: bool = True) -> list[str]:
        """Return a list of human-readable problems (empty = OK)."""
        problems: list[str] = list(self.parse_errors)
        if require_secrets:
            if not self.bot_token:
                problems.append(
                    "BOT_TOKEN تنظیم نشده (از @BotFather بگیر و در .env یا پنل هاست وارد کن).")
            elif not TOKEN_RE.match(self.bot_token):
                problems.append("BOT_TOKEN شکل درستی ندارد (باید شبیه 123456789:AA... باشد).")
            if not self.api_id:
                problems.append("API_ID تنظیم نشده (از my.telegram.org/apps).")
            elif self.api_id < 0:
                problems.append("API_ID باید عدد مثبت باشد.")
            if not self.api_hash:
                problems.append("API_HASH تنظیم نشده (از my.telegram.org/apps).")
            elif not HASH_RE.match(self.api_hash):
                problems.append("API_HASH باید ۳۲ کاراکتر هگز باشد.")
            if not self.admin_ids:
                problems.append("ADMIN_IDS خالی است؛ آیدی عددی تلگرام مدیر را وارد کن.")
        if any(admin_id <= 0 for admin_id in self.admin_ids):
            problems.append("ADMIN_IDS باید فقط آیدی عددی مثبت باشد.")
        if not (10 <= self.max_part_mb <= HARD_MAX_PART_MB):
            problems.append(
                f"MAX_PART_MB باید بین 10 و {HARD_MAX_PART_MB} باشد "
                "(سقف MTProto حدود ۲ گیگ است).")
        if not (1 <= self.max_concurrent <= 8):
            problems.append("MAX_CONCURRENT_DOWNLOADS باید بین 1 و 8 باشد.")
        if self.per_user_daily_limit < 0:
            problems.append("PER_USER_DAILY_LIMIT نمی‌تواند منفی باشد (0 یعنی نامحدود).")
        if not SESSION_RE.match(self.session_name or ""):
            problems.append("SESSION_NAME فقط می‌تواند حرف، عدد، خط تیره و زیرخط باشد.")
        if self.support_username and not USERNAME_RE.match(self.support_username):
            problems.append("SUPPORT_USERNAME یوزرنیم معتبر تلگرام نیست (بدون @ وارد کن).")
        for label, path in (("DOWNLOAD_DIR", self.download_dir),
                            ("DB_PATH", self.db_path),
                            ("WORKDIR", self.workdir)):
            if not str(path).strip() or str(path) == ".":
                problems.append(f"{label} مسیر معتبری نیست.")
        if not self.db_path.suffix:
            problems.append("DB_PATH باید به یک فایل اشاره کند (مثل data/romigrab.db).")
        return problems

    def summary(self) -> str:
        return (
            f"BOT_TOKEN={mask(self.bot_token)} API_ID={self.api_id or '(خالی)'} "
            f"API_HASH={mask(self.api_hash)} ADMIN_IDS={list(self.admin_ids)} "
            f"MAX_PART_MB={self.max_part_mb} MAX_CONCURRENT={self.max_concurrent} "
            f"DAILY_LIMIT={self.per_user_daily_limit}"
        )


def _int_value(name: str, raw: str, default: int, errors: list[str]) -> int:
    raw = (raw or "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        errors.append(f"{name} باید عدد باشد، ولی «{raw[:30]}» وارد شده.")
        return default


def load_config(env_file: str | Path = ".env") -> Config:
    dotenv = _parse_dotenv(Path(env_file))
    # Real environment wins over .env, except empty/blank panel variables,
    # which hosts often create by default and would shadow a filled .env.
    env = dict(dotenv)
    for key, value in os.environ.items():
        if value.strip():
            env[key] = value

    def get(name: str, default: str = "") -> str:
        return env.get(name, default).strip()

    errors: list[str] = []
    admins: list[int] = []
    for part in re.split(r"[,;\s]+", get("ADMIN_IDS")):
        if not part:
            continue
        if part.isdigit() and len(part) <= 15:
            admin_id = int(part)
            if admin_id not in admins:
                admins.append(admin_id)
        else:
            errors.append(f"ADMIN_IDS مقدار نامعتبر دارد: «{part[:30]}»")

    return Config(
        bot_token=get("BOT_TOKEN"),
        api_id=_int_value("API_ID", get("API_ID"), 0, errors),
        api_hash=get("API_HASH"),
        admin_ids=tuple(admins),
        max_part_mb=_int_value("MAX_PART_MB", get("MAX_PART_MB"), 1900, errors),
        max_concurrent=_int_value(
            "MAX_CONCURRENT_DOWNLOADS", get("MAX_CONCURRENT_DOWNLOADS"), 2, errors),
        per_user_daily_limit=_int_value(
            "PER_USER_DAILY_LIMIT", get("PER_USER_DAILY_LIMIT"), 20, errors),
        download_dir=Path(get("DOWNLOAD_DIR", "downloads") or "downloads"),
        db_path=Path(get("DB_PATH", "data/romigrab.db") or "data/romigrab.db"),
        support_username=get("SUPPORT_USERNAME").lstrip("@"),
        announce_channel=get("ANNOUNCE_CHANNEL"),
        session_name=get("SESSION_NAME", "romigrab") or "romigrab",
        workdir=Path(get("WORKDIR", "data") or "data"),
        parse_errors=tuple(errors),
    )
