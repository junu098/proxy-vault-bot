"""Repository mixin for proxies, checked dedup, exports, and periodic re-checks."""

import time
from pathlib import Path
from typing import Optional

from storage_pkg.constants import CATEGORIES, CLEAN_PRIORITY, hash_proxy


class ProxiesRepoMixin:
    def filter_unchecked(self, day: str, proxies: list[str]) -> list[str]:
        if not proxies:
            return []
        hashed = [(p, hash_proxy(p)) for p in proxies]
        fresh: list[str] = []
        with self._lock:
            existing: set[bytes] = set()
            for i in range(0, len(hashed), 800):
                chunk = [h for _, h in hashed[i : i + 800]]
                placeholders = ",".join("?" * len(chunk))
                rows = self._conn.execute(
                    f"SELECT proxy_hash FROM checked_today WHERE day = ? AND proxy_hash IN ({placeholders})",
                    [day, *chunk],
                ).fetchall()
                existing.update(bytes(r[0]) for r in rows)
            seen_local: set[bytes] = set()
            for p, h in hashed:
                if h not in existing and h not in seen_local:
                    seen_local.add(h)
                    fresh.append(p)
        return fresh

    def mark_checked_batch(self, day: str, proxies: list[str]):
        if not proxies:
            return
        with self._lock:
            self._conn.executemany(
                "INSERT OR IGNORE INTO checked_today(day, proxy_hash) VALUES(?, ?)",
                [(day, hash_proxy(p)) for p in proxies],
            )
            self._conn.commit()

    def prune_checked_before(self, day: str):
        with self._lock:
            self._conn.execute("DELETE FROM checked_today WHERE day < ?", (day,))
            self._conn.commit()

    def _recompute_country_stats(self, day: str, countries: set[str] | None = None, max_total: int | None = None):
        """Recomputes exact total/elite counts from proxies so stats never drift or double-count."""
        if countries is not None and not countries:
            return
        if countries is None:
            self._conn.execute("DELETE FROM country_stats WHERE day = ?", (day,))
            rows = self._conn.execute(
                """
                SELECT country,
                       COUNT(*) AS total,
                       SUM(CASE WHEN category = 'ELITE-RESIDENTIAL' THEN 1 ELSE 0 END) AS elite
                FROM proxies WHERE day = ? GROUP BY country
                """,
                (day,),
            ).fetchall()
        else:
            cc_list = sorted(countries)
            placeholders = ",".join("?" * len(cc_list))
            self._conn.execute(
                f"DELETE FROM country_stats WHERE day = ? AND country IN ({placeholders})",
                [day, *cc_list],
            )
            rows = self._conn.execute(
                f"""
                SELECT country,
                       COUNT(*) AS total,
                       SUM(CASE WHEN category = 'ELITE-RESIDENTIAL' THEN 1 ELSE 0 END) AS elite
                FROM proxies WHERE day = ? AND country IN ({placeholders}) GROUP BY country
                """,
                [day, *cc_list],
            ).fetchall()
        if rows:
            to_insert = [
                (
                    day,
                    r["country"],
                    int(r["total"]),
                    int(r["elite"] or 0),
                    1 if (max_total is not None and int(r["total"]) >= max_total) else 0,
                )
                for r in rows
            ]
            self._conn.executemany(
                "INSERT INTO country_stats(day, country, total, elite, done) VALUES(?, ?, ?, ?, ?)",
                to_insert,
            )

    def upsert_proxies_batch(self, day: str, results: list[dict], max_total: int, max_elite: int) -> list[dict]:
        if not results:
            return []
        now = time.time()
        stored: list[dict] = []
        touched_countries: set[str] = set()
        country_counts: dict[str, list[int]] = {}
        with self._lock:
            for r in results:
                cc = (r.get("ip_country") or "XX").upper()
                if cc not in country_counts:
                    stat = self._conn.execute(
                        "SELECT COUNT(*) AS total, "
                        "SUM(CASE WHEN category = 'ELITE-RESIDENTIAL' THEN 1 ELSE 0 END) AS elite "
                        "FROM proxies WHERE day = ? AND country = ?",
                        (day, cc),
                    ).fetchone()
                    country_counts[cc] = [int(stat["total"] or 0), int(stat["elite"] or 0)]
                total, elite = country_counts[cc]
                cat = r["label"]
                existing = self._conn.execute(
                    "SELECT day, country, category FROM proxies WHERE proxy = ?",
                    (r["proxy"],),
                ).fetchone()
                if not existing:
                    if total >= max_total:
                        continue
                    # max_elite caps ELITE-RESIDENTIAL only — never blocks other tiers!
                    if cat == "ELITE-RESIDENTIAL" and elite >= max_elite:
                        continue
                proto = (r.get("proto") or "http").lower()
                self._conn.execute(
                    """
                    INSERT OR REPLACE INTO proxies(
                        proxy, day, category, proto, country, anonymity, ip_type,
                        capacity, latency_ms, https_ok, ip_score, asn_org, ptr_hint, checked_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        r["proxy"], day, cat, proto, cc,
                        r.get("anonymity", "unknown"), r.get("ip_type", "unknown"),
                        r.get("capacity", "MEDIUM"), float(r.get("latency_ms") or 0.0),
                        1 if r.get("https_ok") else 0, int(r.get("ip_score") or 0),
                        str(r.get("asn_org") or "")[:120], str(r.get("ptr_hint") or "")[:40], now,
                    ),
                )
                if cc != "XX":
                    self._conn.execute("INSERT OR IGNORE INTO countries(code) VALUES(?)", (cc,))
                touched_countries.add(cc)
                if not existing:
                    country_counts[cc][0] += 1
                    if cat == "ELITE-RESIDENTIAL":
                        country_counts[cc][1] += 1
                    stored.append(r)
                else:
                    old_day, old_cc, old_cat = existing["day"], existing["country"], existing["category"]
                    if old_day == day:
                        if old_cc != cc:
                            touched_countries.add(old_cc)
                        if old_cc in country_counts:
                            country_counts[old_cc][0] -= 1
                            if old_cat == "ELITE-RESIDENTIAL":
                                country_counts[old_cc][1] -= 1
                    country_counts[cc][0] += 1
                    if cat == "ELITE-RESIDENTIAL":
                        country_counts[cc][1] += 1
            self._recompute_country_stats(day, touched_countries, max_total=max_total)
            self._conn.commit()
        return stored

    def _build_filter_where(
        self, day: Optional[str] = None, category: Optional[str] = None,
        proto: Optional[str] = None, country: Optional[str] = None,
        speed: Optional[str] = None, clean_only: bool = True,
    ) -> tuple[str, list]:
        clauses, params = [], []
        if day:
            clauses.append("day = ?"); params.append(day)
        if category and category not in ("BEST", "ANY"):
            clauses.append("category = ?"); params.append(category)
        elif clean_only or category == "BEST":
            clauses.append(f"category IN ({','.join('?' * len(CLEAN_PRIORITY))})"); params.extend(CLEAN_PRIORITY)
        if proto and proto != "any":
            clauses.append("proto = ?"); params.append(proto.lower())
        if country and country != "ALL":
            clauses.append("country = ?"); params.append(country.upper())
        if speed == "fast":
            clauses.append("capacity = 'HIGH'")
        return ("WHERE " + " AND ".join(clauses) if clauses else ""), params

    def query_proxies(
        self, limit: int = 25, day: Optional[str] = None, category: Optional[str] = None,
        proto: Optional[str] = None, country: Optional[str] = None,
        speed: Optional[str] = None, clean_only: bool = True,
    ) -> list[dict]:
        where, params = self._build_filter_where(day, category, proto, country, speed, clean_only)
        order_case = " ".join(f"WHEN '{cat}' THEN {i}" for i, cat in enumerate(CLEAN_PRIORITY))
        sql = f"""
            SELECT proxy, category, proto, country, capacity, latency_ms, https_ok, ip_score
            FROM proxies {where}
            ORDER BY CASE category {order_case} ELSE 99 END ASC, checked_at DESC, latency_ms ASC
            LIMIT ?
        """
        params.append(int(max(1, limit)))
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, params).fetchall()]

    def get_pool_counts(self, day: Optional[str] = None) -> dict[str, int]:
        out = {c: 0 for c in CATEGORIES}
        sql = "SELECT category, COUNT(*) AS cnt FROM proxies " + ("WHERE day = ? " if day else "") + "GROUP BY category"
        with self._lock:
            for r in self._conn.execute(sql, (day,) if day else ()).fetchall():
                out[r["category"]] = int(r["cnt"])
        return out

    def count_fast(self, day: Optional[str] = None) -> int:
        sql = "SELECT COUNT(*) FROM proxies WHERE capacity = 'HIGH'" + (" AND day = ?" if day else "")
        with self._lock:
            row = self._conn.execute(sql, (day,) if day else ()).fetchone()
            return int(row[0]) if row else 0

    def get_tier_counts(self, day=None, country=None, proto=None, speed=None) -> dict[str, int]:
        out = {c: 0 for c in CATEGORIES}
        where, params = self._build_filter_where(day, None, proto, country, speed, clean_only=False)
        with self._lock:
            for r in self._conn.execute(f"SELECT category, COUNT(*) AS cnt FROM proxies {where} GROUP BY category", params).fetchall():
                out[r["category"]] = int(r["cnt"])
        out["BEST"] = sum(out.get(c, 0) for c in CLEAN_PRIORITY)
        return out

    def get_proto_counts(self, day=None, category="BEST", country=None, speed=None) -> dict[str, int]:
        out = {"http": 0, "https": 0, "socks4": 0, "socks5": 0, "any": 0}
        where, params = self._build_filter_where(day, category, None, country, speed, clean_only=(category == "BEST"))
        with self._lock:
            for r in self._conn.execute(f"SELECT proto, COUNT(*) AS cnt FROM proxies {where} GROUP BY proto", params).fetchall():
                pr, cnt = str(r["proto"]).lower(), int(r["cnt"])
                if pr in out:
                    out[pr] += cnt
                out["any"] += cnt
        return out

    def get_country_counts(self, day=None, category="BEST", proto=None, speed=None) -> dict[str, int]:
        where, params = self._build_filter_where(day, category, proto, None, speed, clean_only=(category == "BEST"))
        with self._lock:
            rows = self._conn.execute(f"SELECT country, COUNT(*) AS cnt FROM proxies {where} GROUP BY country", params).fetchall()
            return {r["country"]: int(r["cnt"]) for r in rows if int(r["cnt"]) > 0}

    def count_matching(self, day=None, category="BEST", proto=None, country=None, speed=None) -> int:
        where, params = self._build_filter_where(day, category, proto, country, speed, clean_only=(category == "BEST"))
        with self._lock:
            row = self._conn.execute(f"SELECT COUNT(*) FROM proxies {where}", params).fetchone()
            return int(row[0]) if row else 0

    def delete_proxies_day(self, day: str) -> int:
        with self._lock:
            cur = self._conn.execute("DELETE FROM proxies WHERE day = ?", (day,))
            self._conn.execute("DELETE FROM country_stats WHERE day = ?", (day,))
            self._conn.commit()
            return cur.rowcount

    def delete_proxies_before(self, day: str) -> int:
        with self._lock:
            cur = self._conn.execute("DELETE FROM proxies WHERE day < ?", (day,))
            self._conn.execute("DELETE FROM country_stats WHERE day < ?", (day,))
            self._conn.commit()
            return cur.rowcount

    def delete_all_proxies(self) -> int:
        with self._lock:
            cur = self._conn.execute("DELETE FROM proxies")
            self._conn.execute("DELETE FROM checked_today")
            self._conn.execute("DELETE FROM country_stats")
            self._conn.commit()
            return cur.rowcount

    def get_summary_counts(self, day: str) -> dict[str, int]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT category, proto, country, COUNT(*) AS cnt FROM proxies WHERE day = ? GROUP BY category, proto, country",
                (day,),
            ).fetchall()
            return {f"{r['category']}/{r['proto'].upper()}/{r['country']}": int(r["cnt"]) for r in rows}

    def export_category_txt(self, day: str, category: str, out_path: Path) -> int:
        with self._lock:
            rows = self._conn.execute(
                "SELECT proxy FROM proxies WHERE day = ? AND category = ? ORDER BY checked_at DESC", (day, category)
            ).fetchall()
        if not rows:
            return 0
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text("\n".join(r[0] for r in rows), encoding="utf-8")
        return len(rows)

    def export_group_txt(self, day: str, key: str, out_path: Path) -> int:
        parts = key.split("/")
        if len(parts) != 3:
            return 0
        with self._lock:
            rows = self._conn.execute(
                "SELECT proxy FROM proxies WHERE day = ? AND category = ? AND proto = ? AND country = ? ORDER BY checked_at DESC",
                (day, parts[0], parts[1].lower(), parts[2].upper()),
            ).fetchall()
        if not rows:
            return 0
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text("\n".join(r[0] for r in rows), encoding="utf-8")
        return len(rows)

    def list_stale_proxies(self, day: str, min_age_seconds: float, limit: int = 150) -> list[str]:
        cutoff = time.time() - min_age_seconds
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT proxy FROM proxies WHERE day = ? AND checked_at < ?
                ORDER BY CASE
                    WHEN category IN ('ELITE-RESIDENTIAL', 'ELITE-MOBILE') THEN 0
                    WHEN capacity = 'HIGH' THEN 1
                    ELSE 2
                END ASC, checked_at ASC LIMIT ?
                """,
                (day, cutoff, int(limit)),
            ).fetchall()
            return [r[0] for r in rows]

    def apply_recheck_results(self, dead_proxies: list[str], alive_updates: list[dict], max_total: int | None = None):
        now = time.time()
        with self._lock:
            affected_days: set[str] = set()
            if dead_proxies:
                for i in range(0, len(dead_proxies), 800):
                    chunk = dead_proxies[i : i + 800]
                    ph = ",".join("?" * len(chunk))
                    for r in self._conn.execute(f"SELECT DISTINCT day FROM proxies WHERE proxy IN ({ph})", chunk).fetchall():
                        affected_days.add(r[0])
                self._conn.executemany("DELETE FROM proxies WHERE proxy = ?", [(p,) for p in dead_proxies])
            for r in alive_updates:
                row = self._conn.execute("SELECT day FROM proxies WHERE proxy = ?", (r["proxy"],)).fetchone()
                if row:
                    affected_days.add(row[0])
                self._conn.execute(
                    """
                    UPDATE proxies SET category=?, proto=?, country=?, anonymity=?, ip_type=?,
                        capacity=?, latency_ms=?, https_ok=?, ip_score=?, asn_org=?, ptr_hint=?, checked_at=?
                    WHERE proxy=?
                    """,
                    (
                        r["label"], (r.get("proto") or "http").lower(), (r.get("ip_country") or "XX").upper(),
                        r.get("anonymity", "unknown"), r.get("ip_type", "unknown"), r.get("capacity", "MEDIUM"),
                        float(r.get("latency_ms") or 0.0), 1 if r.get("https_ok") else 0,
                        int(r.get("ip_score") or 0), str(r.get("asn_org") or "")[:120],
                        str(r.get("ptr_hint") or "")[:40], now, r["proxy"],
                    ),
                )
            for d in affected_days:
                self._recompute_country_stats(d, None, max_total=max_total)
            self._conn.commit()
