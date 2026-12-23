"""Silent private authenticated proxy vault helpers (offline MMDB + SQLite)."""

import asyncio
from pathlib import Path

from checker_pkg import check_vault_async, ensure_mmdb_readers, lookup_country_code_sync, proxy_proto
from storage_pkg import get_db
from worker_pkg.state import (
    COUNTRY_NAMES,
    get_auth_notify_mode,
    get_auth_only_alive,
)


def _extract_host_ip(proxy_url: str) -> str:
    return proxy_url.split("://", 1)[-1].rsplit("@", 1)[-1].split(":", 1)[0].strip("[]")


def process_silent_auth_proxies(raw_proxies: set[str]) -> tuple[set[str], list[dict]]:
    clean_public: set[str] = set()
    candidates: list[dict] = []
    for p in raw_proxies:
        if "@" not in p.split("://", 1)[-1]:
            clean_public.add(p)
            continue
        ip = _extract_host_ip(p)
        cc = lookup_country_code_sync(ip)
        candidates.append({
            "proxy": p, "proto": proxy_proto(p).upper(), "ip": ip,
            "cc": cc, "country": COUNTRY_NAMES.get(cc, cc if cc != "XX" else "Unknown Country"),
        })
    new_auth = get_db().insert_new_auth_proxies(candidates) if candidates else []
    return clean_public, new_auth


async def verify_auth_items_async(items: list[dict]) -> list[dict]:
    if not items:
        return []
    await ensure_mmdb_readers()
    res_map = {r["proxy"]: r for r in await check_vault_async([it["proxy"] for it in items])}
    updates, alive_items = [], []
    for it in items:
        r = res_map.get(it["proxy"])
        if not r or r["label"] == "DEAD":
            updates.append({**it, "is_alive": False, "label": "DEAD", "capacity": "DEAD", "latency_ms": 0.0})
            continue
        cc = r.get("ip_country") or it.get("cc") or "XX"
        out = {
            **it, "is_alive": True, "cc": cc,
            "country": COUNTRY_NAMES.get(cc, cc if cc != "XX" else "Unknown Country"),
            "label": r["label"], "capacity": r["capacity"],
            "latency_ms": float(r.get("latency_ms") or 0.0),
            "proto": (r.get("proto") or it.get("proto") or "HTTP").upper(),
        }
        updates.append(out)
        alive_items.append(out)
    await asyncio.to_thread(get_db().update_auth_statuses, updates)
    return alive_items


async def verify_auth_vault_async(max_items: int = 500) -> tuple[int, list[dict]]:
    rows = await asyncio.to_thread(get_db().list_auth_proxies, False, max_items)
    if not rows:
        return 0, []
    items = [{"proxy": r["proxy"], "proto": r["proto"], "cc": r["country"], "country": r["country_name"]} for r in rows]
    return len(items), await verify_auth_items_async(items)


def get_auth_vault_stats() -> dict:
    total, alive = get_db().get_auth_counts()
    return {"total": total, "alive": alive, "notify_mode": get_auth_notify_mode(), "only_alive": get_auth_only_alive()}


def clear_auth_vault() -> int:
    return get_db().clear_auth_vault()


def export_auth_vault_file(alive_only: bool, out_path: Path) -> int:
    return get_db().export_auth_txt(alive_only, out_path)
