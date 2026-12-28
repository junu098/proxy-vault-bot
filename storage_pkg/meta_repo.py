"""Repository mixin for settings, countries, country_stats, user quotas, and archive."""

import time
from typing import Optional

import orjson

from storage_pkg.constants import CLEAN_PRIORITY


class MetaRepoMixin:
    def get_setting(self, key: str, default=None):
        with self._lock:
            row = self._conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
            if row is None:
                return default
            try:
                return orjson.loads(row["value"])
            except Exception:
                return default

    def get_all_settings(self) -> dict:
        with self._lock:
            out = {}
            for r in self._conn.execute("SELECT key, value FROM settings").fetchall():
                try:
                    out[r["key"]] = orjson.loads(r["value"])
                except Exception:
                    continue
            return out

    def set_setting(self, key: str, value):
        raw = orjson.dumps(value).decode("utf-8")
        with self._lock:
            self._conn.execute(
                "INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, raw),
            )
            self._conn.commit()

    def list_countries(self) -> list[str]:
        with self._lock:
            return [r[0] for r in self._conn.execute("SELECT code FROM countries ORDER BY code").fetchall()]

    def register_country(self, code: str) -> bool:
        code = (code or "").upper()
        if code in ("", "XX"):
            return False
        with self._lock:
            cur = self._conn.execute("INSERT OR IGNORE INTO countries(code) VALUES(?)", (code,))
            self._conn.commit()
            return cur.rowcount > 0

    def get_country_stat(self, day: str, code: str) -> dict:
        code = (code or "XX").upper()
        with self._lock:
            row = self._conn.execute(
                "SELECT total, elite, done FROM country_stats WHERE day = ? AND country = ?", (day, code)
            ).fetchone()
            if not row:
                return {"total": 0, "elite": 0, "done": False, "date": day}
            return {"total": int(row["total"]), "elite": int(row["elite"]), "done": bool(row["done"]), "date": day}

    def get_all_country_stats(self, day: str) -> dict[str, dict]:
        with self._lock:
            rows = self._conn.execute("SELECT country, total, elite, done FROM country_stats WHERE day = ?", (day,)).fetchall()
            return {
                r["country"]: {"total": int(r["total"]), "elite": int(r["elite"]), "done": bool(r["done"]), "date": day}
                for r in rows
            }

    def mark_country_done(self, day: str, code: str):
        with self._lock:
            self._conn.execute(
                "INSERT INTO country_stats(day, country, total, elite, done) VALUES(?, ?, 0, 0, 1) "
                "ON CONFLICT(day, country) DO UPDATE SET done = 1",
                (day, (code or "XX").upper()),
            )
            self._conn.commit()

    def reset_country_stats(self, day: str):
        with self._lock:
            self._conn.execute("DELETE FROM country_stats WHERE day = ?", (day,))
            self._conn.commit()

    def get_user_quota(self, day: str, user_id: int) -> tuple[int, int]:
        with self._lock:
            row = self._conn.execute(
                "SELECT total, elite FROM user_quotas WHERE day = ? AND user_id = ?", (day, int(user_id))
            ).fetchone()
            return (int(row["total"]), int(row["elite"])) if row else (0, 0)

    def add_user_usage(self, day: str, user_id: int, total_delta: int, elite_delta: int):
        with self._lock:
            self._conn.execute(
                "INSERT INTO user_quotas(day, user_id, total, elite) VALUES(?, ?, ?, ?) "
                "ON CONFLICT(day, user_id) DO UPDATE SET total = MAX(0, total + excluded.total), elite = MAX(0, elite + excluded.elite)",
                (day, int(user_id), int(total_delta), int(elite_delta)),
            )
            self._conn.commit()

    def prune_quotas_before(self, day: str):
        with self._lock:
            self._conn.execute("DELETE FROM user_quotas WHERE day < ?", (day,))
            self._conn.commit()

    def register_archive(
        self, file_id: str, category: str, date_str: str, count: int,
        filename: str = "", message_id: int = 0, chat_id: str = "",
    ):
        if not file_id or not category:
            return
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO channel_archive(file_id, category, date, count, filename, message_id, chat_id, created_at) "
                "VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
                (file_id, category.upper(), date_str, int(count), filename, int(message_id or 0), str(chat_id or ""), time.time()),
            )
            self._conn.commit()

    def get_archive_entries(self, category: Optional[str] = None) -> list[dict]:
        with self._lock:
            if not category or category in ("BEST", "ANY"):
                order_case = " ".join(f"WHEN '{cat}' THEN {i}" for i, cat in enumerate(CLEAN_PRIORITY))
                placeholders = ",".join("?" * len(CLEAN_PRIORITY))
                rows = self._conn.execute(
                    f"SELECT file_id, category, date, count, filename, message_id, chat_id FROM channel_archive "
                    f"WHERE category IN ({placeholders}) ORDER BY CASE category {order_case} ELSE 99 END ASC, date DESC, created_at DESC",
                    CLEAN_PRIORITY,
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT file_id, category, date, count, filename, message_id, chat_id FROM channel_archive "
                    "WHERE category = ? ORDER BY date DESC, created_at DESC",
                    (category.upper(),),
                ).fetchall()
            return [dict(r) for r in rows]

    def get_all_archive_entries(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT file_id, category, date, count, filename, message_id, chat_id, created_at "
                "FROM channel_archive ORDER BY created_at ASC"
            ).fetchall()
            return [dict(r) for r in rows]

    def delete_archive_entries(self, file_ids: list[str]) -> int:
        if not file_ids:
            return 0
        removed = 0
        with self._lock:
            for i in range(0, len(file_ids), 800):
                chunk = file_ids[i : i + 800]
                placeholders = ",".join("?" * len(chunk))
                cur = self._conn.execute(
                    f"DELETE FROM channel_archive WHERE file_id IN ({placeholders})", chunk
                )
                removed += cur.rowcount
            self._conn.commit()
        return removed

    def register_auth_channel_msg(
        self, chat_id: str, message_id: int, file_id: str = "", kind: str = "notice"
    ):
        if not chat_id or int(message_id or 0) <= 0:
            return
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO auth_channel_msgs(chat_id, message_id, file_id, kind, created_at) "
                "VALUES(?, ?, ?, ?, ?)",
                (str(chat_id), int(message_id), str(file_id or ""), str(kind or "notice"), time.time()),
            )
            self._conn.commit()

    def get_auth_channel_msgs(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, chat_id, message_id, file_id, kind, created_at "
                "FROM auth_channel_msgs ORDER BY created_at ASC"
            ).fetchall()
            return [dict(r) for r in rows]

    def delete_auth_channel_msgs(self, row_ids: list[int]) -> int:
        if not row_ids:
            return 0
        removed = 0
        with self._lock:
            for i in range(0, len(row_ids), 800):
                chunk = [int(x) for x in row_ids[i : i + 800]]
                placeholders = ",".join("?" * len(chunk))
                cur = self._conn.execute(
                    f"DELETE FROM auth_channel_msgs WHERE id IN ({placeholders})", chunk
                )
                removed += cur.rowcount
            self._conn.commit()
        return removed
