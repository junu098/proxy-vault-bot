"""Quotas, archive, stats, storage reports, and indexed proxy filter queries."""

import shutil
from pathlib import Path
from typing import Optional

from config import DATA_DIR
from sources_pkg import SOURCE_HEALTH, snapshot_sources
from storage_pkg import CLEAN_PRIORITY, get_db
from worker_pkg.state import (
    OWNER_BATCH_DIR,
    STATE,
    TMP_DELIVER_DIR,
    USER_DAILY_ELITE_RES_LIMIT,
    USER_DAILY_TOTAL_LIMIT,
    _today,
    get_max_limits,
)


def get_user_remaining(user_id: int) -> tuple[int, int]:
    used_total, used_elite = get_db().get_user_quota(_today(), user_id)
    return max(0, USER_DAILY_TOTAL_LIMIT - used_total), max(0, USER_DAILY_ELITE_RES_LIMIT - used_elite)


def record_user_usage(user_id: int, total_used: int, elite_used: int):
    get_db().add_user_usage(_today(), user_id, max(0, total_used), max(0, elite_used))


def register_channel_archive(
    file_id: str, category: str, date_str: str, count: int,
    filename: str = "", message_id: int = 0, chat_id: str = "",
):
    get_db().register_archive(file_id, category, date_str, count, filename, message_id=message_id, chat_id=chat_id)


def get_channel_archive_entries(category: Optional[str] = None) -> list[dict]:
    return get_db().get_archive_entries(category)


def get_all_channel_archive_entries() -> list[dict]:
    return get_db().get_all_archive_entries()


def delete_channel_archive_entries(file_ids: list[str]) -> int:
    return get_db().delete_archive_entries(file_ids)


def list_countries() -> list[str]:
    return get_db().list_countries()


def country_stats(code: str) -> dict:
    return get_db().get_country_stat(_today(), code)


def all_country_stats() -> dict[str, dict]:
    return get_db().get_all_country_stats(_today())


def reset_country_stats():
    get_db().reset_country_stats(_today())
    STATE["done_for_day"] = False
    STATE["summary_sent_date"] = None


def all_countries_done() -> bool:
    countries = list_countries()
    if not countries:
        return False
    max_total, max_elite = get_max_limits()
    stats = all_country_stats()
    return all(
        (s := stats.get(c)) and (s["done"] or s["total"] >= max_total)
        for c in countries
    )


def build_summary(day: Optional[str] = None) -> dict:
    day, db = day or _today(), get_db()
    max_total, max_elite = get_max_limits()
    return {
        "date": day, "done": STATE["done_for_day"], "paused": STATE.get("paused", False),
        "countries": db.list_countries(), "country_stats": db.get_all_country_stats(day),
        "counts": db.get_summary_counts(day), "max_total": max_total, "max_elite": max_elite,
    }


def build_hourly_report() -> dict:
    stats = all_country_stats()
    return {
        "hour": STATE["hour_key"], "hour_scraped": STATE["hour_scraped"],
        "total_today": sum(s["total"] for s in stats.values()),
        "elite_today": sum(s["elite"] for s in stats.values()),
        "countries": len(list_countries()),
    }


def get_live_metrics() -> dict:
    counts = get_pool_overview()
    return {
        "scraper_state": "paused" if STATE.get("paused") else ("done" if STATE.get("done_for_day") else "scanning"),
        "clean_proxies": sum(counts.get(c, 0) for c in CLEAN_PRIORITY),
        "elite_res": counts.get("ELITE-RESIDENTIAL", 0),
        "fast_proxies": get_fast_count(),
        "countries": len(list_countries()),
        "sources_online": sum(1 for v in SOURCE_HEALTH.values() if v),
        "sources_total": len(snapshot_sources()[0]),
        "hour_scraped": STATE.get("hour_scraped", 0),
        "last_sweep_checked": STATE.get("last_sweep_checked", 0),
        "last_sweep_alive": STATE.get("last_sweep_alive", 0),
    }


def _dir_size(path: Path) -> int:
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file()) if path.exists() else 0


def storage_report() -> dict:
    return {
        "db_bytes": get_db().db_size_bytes(),
        "tmp_deliver": _dir_size(TMP_DELIVER_DIR),
        "owner_batches": _dir_size(OWNER_BATCH_DIR),
        "total_data": _dir_size(DATA_DIR),
    }


def clear_today_logs() -> int:
    return get_db().delete_proxies_day(_today())


def clear_old_logs() -> int:
    removed = get_db().delete_proxies_before(_today())
    get_db().prune_checked_before(_today())
    get_db().prune_quotas_before(_today())
    return removed


def clear_all_logs() -> int:
    return get_db().delete_all_proxies()


def _clear_dir(path: Path) -> int:
    if not path.exists():
        return 0
    cnt = sum(1 for p in path.rglob("*") if p.is_file())
    shutil.rmtree(path, ignore_errors=True)
    return cnt


def clear_owner_batches() -> int:
    return _clear_dir(OWNER_BATCH_DIR)


def clear_tmp_deliver() -> int:
    return _clear_dir(TMP_DELIVER_DIR)


def human_size(n: int) -> str:
    val = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if val < 1024:
            return f"{val:.1f} {unit}" if unit != "B" else f"{int(val)} B"
        val /= 1024
    return f"{val:.1f} TB"


def get_proxies_for_user(
    user_id: int, is_owner: bool, limit: int = 25,
    country: Optional[str] = None, category: Optional[str] = None,
    proto: Optional[str] = None, speed: Optional[str] = None,
    commit_quota: bool = False,
) -> tuple[list[str], Optional[str], int]:
    db, day = get_db(), _today()
    t_cc = None if country in (None, "", "ALL") else country.upper()
    t_proto = None if proto in (None, "", "any") else proto.lower()
    t_speed = None if speed in (None, "", "any") else speed.lower()
    cat = category or "BEST"

    if is_owner:
        rows = db.query_proxies(limit=limit, day=day, category=cat, proto=t_proto, country=t_cc, speed=t_speed, clean_only=(cat == "BEST"))
        return [r["proxy"] for r in rows], None, sum(1 for r in rows if r["category"] == "ELITE-RESIDENTIAL")

    rem_total, rem_elite = get_user_remaining(user_id)
    if rem_total <= 0:
        return [], f"⛔ You have reached your daily limit of <b>{USER_DAILY_TOTAL_LIMIT}</b> proxies. Resets at UTC midnight.", 0
    allowed = min(limit, rem_total)

    if cat == "ELITE-RESIDENTIAL":
        if rem_elite <= 0:
            return [], f"⛔ You have used all <b>{USER_DAILY_ELITE_RES_LIMIT}/day</b> Elite Residential proxies. Pick another tier or wait for UTC midnight.", 0
        take = min(allowed, rem_elite)
        proxies = [r["proxy"] for r in db.query_proxies(limit=take, day=day, category=cat, proto=t_proto, country=t_cc, speed=t_speed, clean_only=False)]
        if commit_quota and proxies:
            record_user_usage(user_id, len(proxies), len(proxies))
        return proxies, (f"ℹ️ Capped at your remaining <b>{rem_elite}</b> Elite Residential quota today." if limit > take else None), len(proxies)

    if cat not in ("BEST", "ANY"):
        proxies = [r["proxy"] for r in db.query_proxies(limit=allowed, day=day, category=cat, proto=t_proto, country=t_cc, speed=t_speed, clean_only=False)]
        if commit_quota and proxies:
            record_user_usage(user_id, len(proxies), 0)
        return proxies, (f"ℹ️ Capped at your remaining daily quota (<b>{allowed}</b> left)." if limit > allowed else None), 0

    elite_rows = db.query_proxies(limit=min(allowed, rem_elite), day=day, category="ELITE-RESIDENTIAL", proto=t_proto, country=t_cc, speed=t_speed, clean_only=False) if rem_elite > 0 else []
    results = [r["proxy"] for r in elite_rows]
    seen, elite_taken = set(results), len(results)
    for c in CLEAN_PRIORITY:
        if c == "ELITE-RESIDENTIAL" or len(results) >= allowed:
            continue
        for r in db.query_proxies(limit=allowed - len(results), day=day, category=c, proto=t_proto, country=t_cc, speed=t_speed, clean_only=False):
            if r["proxy"] not in seen:
                seen.add(r["proxy"])
                results.append(r["proxy"])
    if commit_quota and results:
        record_user_usage(user_id, len(results), elite_taken)
    return results, (f"ℹ️ Capped at your remaining daily quota (<b>{allowed}</b> left)." if limit > allowed else None), elite_taken


def get_tier_counts_for_filter(country=None, proto=None, speed=None) -> dict[str, int]:
    return get_db().get_tier_counts(day=_today(), country=country, proto=proto, speed=speed)


def get_proto_counts_for_filter(category="BEST", country=None, speed=None) -> dict[str, int]:
    return get_db().get_proto_counts(day=_today(), category=category, country=country, speed=speed)


def get_country_counts_for_filter(category="BEST", proto=None, speed=None) -> dict[str, int]:
    return get_db().get_country_counts(day=_today(), category=category, proto=proto, speed=speed)


def count_matching_filter(category="BEST", proto=None, country=None, speed=None) -> int:
    return get_db().count_matching(day=_today(), category=category, proto=proto, speed=speed)


def get_pool_overview() -> dict[str, int]:
    return get_db().get_pool_counts(day=_today())


def get_fast_count() -> int:
    return get_db().count_fast(day=_today())


def export_category_txt(day: str, category: str, out_path: Path) -> int:
    return get_db().export_category_txt(day, category, out_path)


def export_group_txt(day: str, key: str, out_path: Path) -> int:
    return get_db().export_group_txt(day, key, out_path)
