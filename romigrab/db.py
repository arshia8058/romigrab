"""SQLite storage. Small, synchronous, lock-guarded; call via asyncio.to_thread
from handlers when it matters (operations here are sub-millisecond)."""
from __future__ import annotations

import sqlite3
import threading
import time
from datetime import date, datetime
from pathlib import Path
from typing import ClassVar
from zoneinfo import ZoneInfo

try:
    _TZ = ZoneInfo("Asia/Tehran")
except (KeyError, ValueError, OSError):  # tzdata missing on some minimal hosts
    _TZ = None


def _today() -> date:
    return datetime.now(_TZ).date() if _TZ else date.today()


SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    user_id INTEGER PRIMARY KEY,
    username TEXT DEFAULT '',
    first_name TEXT DEFAULT '',
    banned INTEGER DEFAULT 0,
    default_quality TEXT DEFAULT 'best',
    created_at REAL,
    last_seen REAL
);
CREATE TABLE IF NOT EXISTS downloads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER,
    url TEXT,
    platform TEXT,
    title TEXT DEFAULT '',
    quality TEXT DEFAULT 'best',
    status TEXT DEFAULT 'success',
    bytes INTEGER DEFAULT 0,
    duration_sec REAL DEFAULT 0,
    error TEXT DEFAULT '',
    favorite INTEGER DEFAULT 0,
    created_at REAL,
    finished_at REAL
);
CREATE INDEX IF NOT EXISTS idx_downloads_user ON downloads(user_id, id DESC);
CREATE TABLE IF NOT EXISTS daily_usage (
    user_id INTEGER, day TEXT, count INTEGER DEFAULT 0,
    PRIMARY KEY (user_id, day)
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS errors (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    context TEXT, message TEXT, created_at REAL
);
"""


class Database:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False,
                                     timeout=30)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA busy_timeout=30000")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.executescript(SCHEMA)
            self._migrate_locked()
            self._conn.commit()

    # Columns added after v1.0.0; CREATE TABLE IF NOT EXISTS alone would
    # not add them to an existing database.
    _EXPECTED_COLUMNS: ClassVar[dict] = {
        "users": {"username": "TEXT DEFAULT ''", "first_name": "TEXT DEFAULT ''",
                  "banned": "INTEGER DEFAULT 0",
                  "default_quality": "TEXT DEFAULT 'best'",
                  "created_at": "REAL", "last_seen": "REAL"},
        "downloads": {"title": "TEXT DEFAULT ''", "quality": "TEXT DEFAULT 'best'",
                      "status": "TEXT DEFAULT 'success'", "bytes": "INTEGER DEFAULT 0",
                      "duration_sec": "REAL DEFAULT 0", "error": "TEXT DEFAULT ''",
                      "favorite": "INTEGER DEFAULT 0", "created_at": "REAL",
                      "finished_at": "REAL"},
    }

    def _migrate_locked(self) -> None:
        for table, columns in self._EXPECTED_COLUMNS.items():
            existing = {row[1] for row in
                        self._conn.execute(f"PRAGMA table_info({table})")}
            for name, decl in columns.items():
                if name not in existing:
                    self._conn.execute(
                        f"ALTER TABLE {table} ADD COLUMN {name} {decl}")

    def close(self) -> None:
        with self._lock:
            if getattr(self, "_closed", False):
                return
            self._closed = True
            self._conn.close()

    # ---- users ---------------------------------------------------------
    def touch_user(self, user_id: int, username: str = "", first_name: str = "") -> dict:
        now = time.time()
        with self._lock:
            self._conn.execute(
                """INSERT INTO users(user_id, username, first_name, created_at, last_seen)
                   VALUES(?,?,?,?,?)
                   ON CONFLICT(user_id) DO UPDATE SET
                     username=CASE WHEN excluded.username<>'' THEN excluded.username
                                   ELSE users.username END,
                     first_name=CASE WHEN excluded.first_name<>'' THEN excluded.first_name
                                     ELSE users.first_name END,
                     last_seen=excluded.last_seen""",
                (user_id, username or "", first_name or "", now, now),
            )
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM users WHERE user_id=?", (user_id,)).fetchone()
        return dict(row)

    def get_user(self, user_id: int) -> dict | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM users WHERE user_id=?", (user_id,)).fetchone()
        return dict(row) if row else None

    def is_banned(self, user_id: int) -> bool:
        user = self.get_user(user_id)
        return bool(user and user["banned"])

    def set_banned(self, user_id: int, banned: bool) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO users(user_id, banned, created_at, last_seen) VALUES(?,?,?,?) "
                "ON CONFLICT(user_id) DO UPDATE SET banned=excluded.banned",
                (user_id, int(banned), time.time(), time.time()),
            )
            self._conn.commit()

    def set_default_quality(self, user_id: int, quality: str) -> bool:
        if quality not in ("best", "720", "480", "mp3"):
            return False
        with self._lock:
            self._conn.execute(
                "UPDATE users SET default_quality=? WHERE user_id=?", (quality, user_id)
            )
            self._conn.commit()
        return True

    def recent_users(self, limit: int = 15) -> list[dict]:
        limit = max(1, min(int(limit), 100))
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM users ORDER BY last_seen DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]

    def all_user_ids(self) -> list[int]:
        with self._lock:
            rows = self._conn.execute("SELECT user_id FROM users WHERE banned=0").fetchall()
        return [r[0] for r in rows]

    # ---- daily limit -----------------------------------------------------
    def daily_count(self, user_id: int) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT count FROM daily_usage WHERE user_id=? AND day=?",
                (user_id, _today().isoformat()),
            ).fetchone()
        return row[0] if row else 0

    def try_reserve_daily(self, user_id: int, limit: int) -> bool:
        """Atomically consume one daily slot; False when the limit is hit."""
        if limit <= 0:
            return True
        today = _today().isoformat()
        with self._lock:
            self._conn.execute(
                "INSERT OR IGNORE INTO daily_usage(user_id, day, count) VALUES(?,?,0)",
                (user_id, today))
            cur = self._conn.execute(
                "UPDATE daily_usage SET count=count+1 "
                "WHERE user_id=? AND day=? AND count<?",
                (user_id, today, limit))
            self._conn.commit()
            return cur.rowcount == 1

    def refund_daily(self, user_id: int) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE daily_usage SET count=MAX(count-1, 0) "
                "WHERE user_id=? AND day=?",
                (user_id, _today().isoformat()))
            self._conn.commit()

    def bump_daily(self, user_id: int) -> int:
        today = _today().isoformat()
        with self._lock:
            self._conn.execute(
                """INSERT INTO daily_usage(user_id, day, count) VALUES(?,?,1)
                   ON CONFLICT(user_id, day) DO UPDATE SET count=count+1""",
                (user_id, today),
            )
            self._conn.commit()
            row = self._conn.execute(
                "SELECT count FROM daily_usage WHERE user_id=? AND day=?", (user_id, today)
            ).fetchone()
        return row[0]

    # ---- downloads / history --------------------------------------------
    def record_download(self, *, user_id: int, url: str, platform: str, title: str,
                        quality: str, status: str, bytes_: int = 0,
                        duration_sec: float = 0, error: str = "") -> int:
        now = time.time()
        with self._lock:
            cur = self._conn.execute(
                """INSERT INTO downloads(user_id,url,platform,title,quality,status,bytes,
                   duration_sec,error,created_at,finished_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (user_id, url, platform, title, quality, status, bytes_,
                 duration_sec, error[:500], now, now),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def history(self, user_id: int, *, limit: int = 8, offset: int = 0,
                favorites_only: bool = False) -> list[dict]:
        limit = max(1, min(int(limit), 50))
        offset = max(0, int(offset))
        query = ("SELECT * FROM downloads WHERE user_id=? AND status='success' "
                 + ("AND favorite=1 " if favorites_only else "")
                 + "ORDER BY id DESC LIMIT ? OFFSET ?")
        with self._lock:
            rows = self._conn.execute(query, (user_id, limit, offset)).fetchall()
        return [dict(r) for r in rows]

    def get_download(self, download_id: int) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM downloads WHERE id=?", (download_id,)
            ).fetchone()
        return dict(row) if row else None

    def toggle_favorite(self, download_id: int, user_id: int) -> bool | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT favorite FROM downloads WHERE id=? AND user_id=?",
                (download_id, user_id),
            ).fetchone()
            if not row:
                return None
            new_value = 0 if row[0] else 1
            self._conn.execute(
                "UPDATE downloads SET favorite=? WHERE id=? AND user_id=?",
                (new_value, download_id, user_id)
            )
            self._conn.commit()
        return bool(new_value)

    # ---- settings / errors ----------------------------------------------
    def get_setting(self, key: str, default: str = "") -> str:
        with self._lock:
            row = self._conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return row[0] if row else default

    def set_setting(self, key: str, value: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO settings(key,value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )
            self._conn.commit()

    def log_error(self, context: str, message: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO errors(context,message,created_at) VALUES(?,?,?)",
                (context[:120], str(message)[:1000], time.time()),
            )
            self._conn.execute(
                "DELETE FROM errors WHERE id NOT IN (SELECT id FROM errors ORDER BY id DESC LIMIT 200)"
            )
            self._conn.commit()

    def recent_errors(self, limit: int = 10) -> list[dict]:
        limit = max(1, min(int(limit), 100))
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM errors ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]

    # ---- stats ------------------------------------------------------------
    def stats(self) -> dict:
        now = time.time()
        today_start = datetime.combine(_today(), datetime.min.time(),
                                       tzinfo=_TZ).timestamp()
        with self._lock:
            q = lambda sql, args=(): self._conn.execute(sql, args).fetchone()[0]
            return {
                "users_total": q("SELECT COUNT(*) FROM users"),
                "users_active_24h": q("SELECT COUNT(*) FROM users WHERE last_seen>=?", (now - 86400,)),
                "users_active_7d": q("SELECT COUNT(*) FROM users WHERE last_seen>=?", (now - 7 * 86400,)),
                "downloads_total": q("SELECT COUNT(*) FROM downloads WHERE status='success'"),
                "downloads_today": q(
                    "SELECT COUNT(*) FROM downloads WHERE status='success' AND created_at>=?",
                    (today_start,),
                ),
                "bytes_total": q("SELECT COALESCE(SUM(bytes),0) FROM downloads WHERE status='success'"),
                "attempts_total": q("SELECT COUNT(*) FROM downloads"),
                "success_total": q("SELECT COUNT(*) FROM downloads WHERE status='success'"),
                "avg_bytes": q("SELECT COALESCE(AVG(bytes),0) FROM downloads WHERE status='success'"),
                "avg_duration": q(
                    "SELECT COALESCE(AVG(duration_sec),0) FROM downloads WHERE status='success'"
                ),
            }
