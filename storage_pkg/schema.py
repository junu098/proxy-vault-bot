"""SQLite WAL connection lifecycle and schema initialization."""

import sqlite3
import threading
from pathlib import Path
from typing import Optional

from config import DB_FILE

SCHEMA_SQL = """
    CREATE TABLE IF NOT EXISTS proxies (
        proxy TEXT PRIMARY KEY,
        day TEXT NOT NULL,
        category TEXT NOT NULL,
        proto TEXT NOT NULL,
        country TEXT NOT NULL,
        anonymity TEXT NOT NULL,
        ip_type TEXT NOT NULL,
        capacity TEXT NOT NULL,
        latency_ms REAL NOT NULL DEFAULT 0,
        https_ok INTEGER NOT NULL DEFAULT 0,
        ip_score INTEGER NOT NULL DEFAULT 0,
        asn_org TEXT NOT NULL DEFAULT '',
        ptr_hint TEXT NOT NULL DEFAULT '',
        checked_at REAL NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_proxies_filter
        ON proxies(day, category, proto, country, capacity, checked_at DESC);
    CREATE INDEX IF NOT EXISTS idx_proxies_cat_time
        ON proxies(category, checked_at DESC);

    CREATE TABLE IF NOT EXISTS checked_today (
        day TEXT NOT NULL,
        proxy_hash BLOB NOT NULL,
        PRIMARY KEY (day, proxy_hash)
    ) WITHOUT ROWID;

    CREATE TABLE IF NOT EXISTS auth_vault (
        proxy TEXT PRIMARY KEY,
        proto TEXT NOT NULL,
        country TEXT NOT NULL,
        country_name TEXT NOT NULL,
        label TEXT NOT NULL DEFAULT '',
        capacity TEXT NOT NULL DEFAULT '',
        latency_ms REAL NOT NULL DEFAULT 0,
        is_alive INTEGER NOT NULL DEFAULT 0,
        discovered_at REAL NOT NULL,
        checked_at REAL NOT NULL DEFAULT 0
    );

    CREATE TABLE IF NOT EXISTS country_stats (
        day TEXT NOT NULL,
        country TEXT NOT NULL,
        total INTEGER NOT NULL DEFAULT 0,
        elite INTEGER NOT NULL DEFAULT 0,
        done INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (day, country)
    );

    CREATE TABLE IF NOT EXISTS countries (
        code TEXT PRIMARY KEY
    );

    CREATE TABLE IF NOT EXISTS user_quotas (
        day TEXT NOT NULL,
        user_id INTEGER NOT NULL,
        total INTEGER NOT NULL DEFAULT 0,
        elite INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (day, user_id)
    );

    CREATE TABLE IF NOT EXISTS channel_archive (
        file_id TEXT PRIMARY KEY,
        category TEXT NOT NULL,
        date TEXT NOT NULL,
        count INTEGER NOT NULL DEFAULT 0,
        filename TEXT NOT NULL DEFAULT '',
        message_id INTEGER NOT NULL DEFAULT 0,
        chat_id TEXT NOT NULL DEFAULT '',
        created_at REAL NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_archive_cat_date
        ON channel_archive(category, date DESC, created_at DESC);

    CREATE TABLE IF NOT EXISTS settings (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS auth_channel_msgs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        chat_id TEXT NOT NULL,
        message_id INTEGER NOT NULL,
        file_id TEXT NOT NULL DEFAULT '',
        kind TEXT NOT NULL DEFAULT 'notice',
        created_at REAL NOT NULL,
        UNIQUE(chat_id, message_id)
    );
"""


class DBBase:
    def __init__(self, db_path: Path = DB_FILE):
        self.db_path = db_path
        self._lock = threading.RLock()
        self._conn: Optional[sqlite3.Connection] = None
        self._ensure_open()

    def _ensure_open(self):
        with self._lock:
            if self._conn is not None:
                return
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(self.db_path), timeout=30.0, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute("PRAGMA temp_store=MEMORY;")
            conn.execute("PRAGMA cache_size=-16000;")
            conn.executescript(SCHEMA_SQL)
            # Safe idempotent migration for existing databases missing message_id/chat_id
            cols = {r[1] for r in conn.execute("PRAGMA table_info(channel_archive)").fetchall()}
            if "message_id" not in cols:
                conn.execute("ALTER TABLE channel_archive ADD COLUMN message_id INTEGER NOT NULL DEFAULT 0")
            if "chat_id" not in cols:
                conn.execute("ALTER TABLE channel_archive ADD COLUMN chat_id TEXT NOT NULL DEFAULT ''")
            conn.commit()
            self._conn = conn

    def close(self):
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def db_size_bytes(self) -> int:
        total = 0
        for p in (self.db_path, Path(str(self.db_path) + "-wal"), Path(str(self.db_path) + "-shm")):
            if p.exists():
                total += p.stat().st_size
        return total
