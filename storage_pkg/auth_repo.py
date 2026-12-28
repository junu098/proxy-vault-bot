"""Repository mixin for the private authenticated proxy vault."""

import time
from pathlib import Path


class AuthRepoMixin:
    def insert_new_auth_proxies(self, items: list[dict]) -> list[dict]:
        if not items:
            return []
        now = time.time()
        inserted: list[dict] = []
        with self._lock:
            for it in items:
                cur = self._conn.execute(
                    "INSERT OR IGNORE INTO auth_vault(proxy, proto, country, country_name, discovered_at) VALUES (?, ?, ?, ?, ?)",
                    (it["proxy"], it.get("proto", "HTTP"), it.get("cc", "XX"), it.get("country", "Unknown"), now),
                )
                if cur.rowcount > 0:
                    inserted.append(it)
            self._conn.commit()
        return inserted

    def update_auth_statuses(self, updates: list[dict]):
        if not updates:
            return
        now = time.time()
        with self._lock:
            for it in updates:
                self._conn.execute(
                    "INSERT OR IGNORE INTO auth_vault(proxy, proto, country, country_name, discovered_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (
                        it["proxy"],
                        it.get("proto", "HTTP"),
                        it.get("cc", "XX"),
                        it.get("country", "Unknown"),
                        now,
                    ),
                )
                self._conn.execute(
                    """
                    UPDATE auth_vault SET is_alive=?, country=?, country_name=?, proto=?,
                        label=?, capacity=?, latency_ms=?, checked_at=? WHERE proxy=?
                    """,
                    (
                        1 if it.get("is_alive") else 0, it.get("cc", "XX"), it.get("country", "Unknown"),
                        it.get("proto", "HTTP"), it.get("label", ""), it.get("capacity", ""),
                        float(it.get("latency_ms") or 0.0), now, it["proxy"],
                    ),
                )
            self._conn.commit()

    def list_auth_proxies(self, alive_only: bool = False, limit: int = 5000) -> list[dict]:
        sql = (
            "SELECT * FROM auth_vault WHERE is_alive = 1 ORDER BY checked_at DESC LIMIT ?"
            if alive_only
            else "SELECT * FROM auth_vault ORDER BY discovered_at DESC LIMIT ?"
        )
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, (limit,)).fetchall()]

    def get_auth_counts(self) -> tuple[int, int]:
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS total, SUM(CASE WHEN is_alive = 1 THEN 1 ELSE 0 END) AS alive FROM auth_vault"
            ).fetchone()
            return int(row["total"] or 0), int(row["alive"] or 0)

    def clear_auth_vault(self) -> int:
        with self._lock:
            cur = self._conn.execute("DELETE FROM auth_vault")
            self._conn.commit()
            return cur.rowcount

    def export_auth_txt(self, alive_only: bool, out_path: Path) -> int:
        rows = self.list_auth_proxies(alive_only=alive_only, limit=100_000)
        if not rows:
            return 0
        out_path.parent.mkdir(parents=True, exist_ok=True)
        lines = [
            f"{r['proxy']} | {r['country']} - {r['country_name']} | {r['label']} | {r['capacity']}"
            if alive_only
            else f"{r['proxy']} | {r['country']} - {r['country_name']}"
            for r in rows
        ]
        out_path.write_text("\n".join(lines), encoding="utf-8")
        return len(rows)
