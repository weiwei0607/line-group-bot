"""
TTS audio + cron + dedup persistence for line-family-bot.
"""

import os
import sqlite3
import threading
import logging
from datetime import datetime, timedelta, timezone

# 空字串也要退回預設路徑
DB_PATH = os.environ.get("TTS_DB_PATH", "").strip() or "./data/tts_store.db"
os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)

_write_lock = threading.RLock()  # 可重入：_maybe_cleanup() 會在持鎖時再取鎖
_TW_TZ = timezone(timedelta(hours=8))  # cron 的「今天」以台北為準（Render 主機是 UTC）


def _utc_ts(delta_seconds: float = 0) -> str:
    """UTC、SQLite CURRENT_TIMESTAMP 的格式（空白分隔）。
    isoformat 的 'T' 在字串比較時永遠大於空白，同一天的列會被當成過期。"""
    return (datetime.now(timezone.utc) + timedelta(seconds=delta_seconds)).strftime("%Y-%m-%d %H:%M:%S")


def _conn():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def _init():
    with _conn() as c:
        c.execute("""
            CREATE TABLE IF NOT EXISTS tts_audio (
                filename TEXT PRIMARY KEY,
                audio_blob BLOB,
                mime_type TEXT DEFAULT 'audio/mpeg',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        c.execute("""
            CREATE TABLE IF NOT EXISTS cron_log (
                task_name TEXT PRIMARY KEY,
                run_date TEXT,
                run_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        c.execute("""
            CREATE TABLE IF NOT EXISTS webhook_dedup (
                dedup_key TEXT PRIMARY KEY,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        c.execute("""
            CREATE TABLE IF NOT EXISTS kv (
                key TEXT PRIMARY KEY,
                value TEXT,
                expires_at TIMESTAMP
            )
        """)
        c.execute("CREATE INDEX IF NOT EXISTS idx_kv_expires ON kv(expires_at)")
        c.commit()


_init()


# ─── TTS ──────────────────────────────────────────────────

def save_tts_audio(filename: str, audio_bytes: bytes, mime_type: str = "audio/mpeg") -> None:
    try:
        with _write_lock, _conn() as c:
            c.execute(
                "INSERT INTO tts_audio (filename, audio_blob, mime_type) VALUES (?, ?, ?) "
                "ON CONFLICT(filename) DO UPDATE SET audio_blob=excluded.audio_blob, mime_type=excluded.mime_type",
                (filename, audio_bytes, mime_type),
            )
            c.execute(
                "DELETE FROM tts_audio WHERE filename IN ("
                "SELECT filename FROM tts_audio ORDER BY created_at DESC LIMIT -1 OFFSET 100"
                ")"
            )
            c.commit()
            _maybe_cleanup()
    except sqlite3.Error as exc:
        logging.warning("tts_store save error: %s", exc)


def get_tts_audio(filename: str) -> tuple[bytes, str] | None:
    try:
        with _conn() as c:
            row = c.execute(
                "SELECT audio_blob, mime_type FROM tts_audio WHERE filename = ?",
                (filename,),
            ).fetchone()
            if row:
                return row[0], row[1]
    except sqlite3.Error as exc:
        logging.warning("tts_store get error: %s", exc)
    return None


def delete_tts_audio(filename: str) -> None:
    try:
        with _write_lock, _conn() as c:
            c.execute("DELETE FROM tts_audio WHERE filename = ?", (filename,))
            c.commit()
    except sqlite3.Error as exc:
        logging.warning("tts_store delete error: %s", exc)


def _maybe_cleanup():
    """Probabilistic cleanup (~1% chance per write) to avoid unbounded growth."""
    import random
    if random.random() > 0.01:
        return
    try:
        with _write_lock, _conn() as c:
            # Old cron_log entries (> 90 days)
            cutoff = (datetime.now(_TW_TZ) - timedelta(days=90)).strftime("%Y-%m-%d")
            c.execute("DELETE FROM cron_log WHERE run_date <= ?", (cutoff,))
            # Old webhook_dedup entries (> 1 hour)
            c.execute(
                "DELETE FROM webhook_dedup WHERE created_at <= ?",
                (_utc_ts(-3600),),
            )
            c.commit()
    except sqlite3.Error as exc:
        logging.warning("tts_store cleanup error: %s", exc)


# ─── Cron idempotency ─────────────────────────────────────

def cron_is_done(task_name: str, date_str: str | None = None) -> bool:
    if date_str is None:
        date_str = datetime.now(_TW_TZ).strftime("%Y-%m-%d")
    try:
        with _conn() as c:
            row = c.execute(
                "SELECT 1 FROM cron_log WHERE task_name = ? AND run_date = ?",
                (task_name, date_str),
            ).fetchone()
            return row is not None
    except sqlite3.Error as exc:
        logging.warning("cron_is_done error: %s", exc)
        return False


def cron_mark_done(task_name: str, date_str: str | None = None) -> None:
    if date_str is None:
        date_str = datetime.now(_TW_TZ).strftime("%Y-%m-%d")
    try:
        with _write_lock, _conn() as c:
            c.execute(
                "INSERT INTO cron_log (task_name, run_date) VALUES (?, ?) "
                "ON CONFLICT(task_name) DO UPDATE SET run_date=excluded.run_date, run_at=CURRENT_TIMESTAMP",
                (task_name, date_str),
            )
            c.commit()
            _maybe_cleanup()
    except sqlite3.Error as exc:
        logging.warning("cron_mark_done error: %s", exc)


def cron_try_mark_done(task_name: str, date_str: str | None = None) -> bool:
    """Atomically check-and-set: returns True only if newly marked for this date."""
    if date_str is None:
        date_str = datetime.now(_TW_TZ).strftime("%Y-%m-%d")
    try:
        with _write_lock, _conn() as c:
            # task_name 是主鍵（一個工作只有一列），所以要 upsert；
            # 日期相同時 WHERE 不成立、不更新，rowcount 為 0 → 今天已標記過
            cur = c.execute(
                "INSERT INTO cron_log (task_name, run_date) VALUES (?, ?) "
                "ON CONFLICT(task_name) DO UPDATE SET run_date=excluded.run_date, run_at=CURRENT_TIMESTAMP "
                "WHERE cron_log.run_date IS NOT excluded.run_date",
                (task_name, date_str),
            )
            marked = cur.rowcount == 1
            c.commit()
            if marked:
                _maybe_cleanup()
            return marked
    except sqlite3.Error as exc:
        logging.warning("cron_try_mark_done error: %s", exc)
        return False


# ─── Webhook deduplication ────────────────────────────────

def webhook_seen(dedup_key: str, ttl_seconds: int = 300) -> bool:
    """Return True if this webhook was already processed."""
    try:
        with _conn() as c:
            row = c.execute(
                "SELECT 1 FROM webhook_dedup WHERE dedup_key = ? AND created_at > ?",
                (dedup_key, _utc_ts(-ttl_seconds)),
            ).fetchone()
            if row:
                return True
            now_ts = _utc_ts()
            c.execute(
                "INSERT INTO webhook_dedup (dedup_key, created_at) VALUES (?, ?) "
                "ON CONFLICT(dedup_key) DO UPDATE SET created_at=excluded.created_at",
                (dedup_key, now_ts),
            )
            # Cleanup old keys
            c.execute(
                "DELETE FROM webhook_dedup WHERE created_at <= ?",
                (_utc_ts(-ttl_seconds * 2),),
            )
            c.commit()
            _maybe_cleanup()
            return False
    except sqlite3.Error as exc:
        logging.warning("webhook_seen error: %s", exc)
        return False  # fail open


# ─── Generic KV store (for vote, quiz, etc.) ──────────────

def kv_get(key: str, default=None):
    try:
        with _conn() as c:
            row = c.execute(
                "SELECT value FROM kv WHERE key = ? AND (expires_at IS NULL OR datetime(expires_at) > datetime('now'))",
                (key,),
            ).fetchone()
            if row:
                import json
                try:
                    return json.loads(row[0])
                except (json.JSONDecodeError, TypeError):
                    return row[0]
    except sqlite3.Error as exc:
        logging.warning("kv_get error: %s", exc)
    return default


def kv_set(key: str, value, ttl_seconds: int | None = None):
    import json
    expires = None
    if ttl_seconds:
        # UTC＋SQLite datetime('now') 的格式，才能和查詢端正確比較
        expires = (datetime.utcnow() + timedelta(seconds=ttl_seconds)).strftime("%Y-%m-%d %H:%M:%S")
    try:
        with _write_lock, _conn() as c:
            c.execute(
                "INSERT INTO kv (key, value, expires_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, expires_at=excluded.expires_at",
                (key, json.dumps(value, ensure_ascii=False), expires),
            )
            c.commit()
    except sqlite3.Error as exc:
        logging.warning("kv_set error: %s", exc)


def kv_delete(key: str):
    try:
        with _write_lock, _conn() as c:
            c.execute("DELETE FROM kv WHERE key = ?", (key,))
            c.commit()
    except sqlite3.Error as exc:
        logging.warning("kv_delete error: %s", exc)


def webhook_cleanup(ttl_seconds: int = 600) -> None:
    try:
        with _write_lock, _conn() as c:
            c.execute(
                "DELETE FROM webhook_dedup WHERE created_at <= ?",
                (_utc_ts(-ttl_seconds),),
            )
            c.commit()
    except sqlite3.Error as exc:
        logging.warning("webhook_cleanup error: %s", exc)
