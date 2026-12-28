"""Main streaming scraper orchestrator loop (zero circular imports)."""

import asyncio
import time

from checker_pkg import check_stream_async, ensure_mmdb_readers, proxy_proto
from config import utc_hour_key
from sources_pkg import SOURCE_HEALTH, scrape_all_with_health_async
from storage_pkg import get_db
from worker_pkg.auth_vault import process_silent_auth_proxies, verify_auth_items_async
from worker_pkg.queries import all_countries_done, build_hourly_report, build_summary
from worker_pkg.state import (
    FLUSH_EVERY_ALIVE,
    FLUSH_EVERY_CHECKED,
    OWNER_BATCH_SIZE,
    STATE,
    _today,
    get_auth_only_alive,
    get_max_limits,
    log,
)

_bg_tasks: set[asyncio.Task] = set()


def _spawn_bg(coro):
    task = asyncio.create_task(coro)
    _bg_tasks.add(task)
    task.add_done_callback(_bg_tasks.discard)
    return task


def format_batch_line(result: dict, country: str) -> str:
    proto = result.get("proto") or proxy_proto(result["proxy"])
    return (
        f"{result['proxy']} | proto={proto} | cat={result['label']} | "
        f"country={country} | anon={result['anonymity']} | type={result['ip_type']} | "
        f"https={result.get('https_ok', False)} | cap={result['capacity']} | "
        f"ms={result.get('latency_ms', 0)} | ptr={result.get('ptr_hint', '')} | score={result['ip_score']}"
    )


_MAX_OWNER_BATCH_BUFFER = 10_000
_SUMMARY_RETRY_INTERVAL_SEC = 60.0


async def _flush_owner_batch(on_send_batch=None, force: bool = False):
    if not on_send_batch or not STATE["owner_batch"]:
        return
    if len(STATE["owner_batch"]) < OWNER_BATCH_SIZE and not force:
        return
    lines = sorted(STATE["owner_batch"])
    num = STATE["owner_batch_num"]
    STATE["owner_batch"] = []
    filename = f"proxies_{STATE['date']}_batch{num}_{len(lines)}.txt"
    ok = False
    try:
        res = await on_send_batch(filename, "\n".join(lines).encode("utf-8"), f"📦 Batch {num} — {len(lines)} proxies ({STATE['date']})")
        ok = True if res is None else bool(res)
    except Exception as e:
        log(f"SCRAPER: WARNING owner batch {num} send failed ({type(e).__name__}: {e})")
    if ok:
        STATE["owner_batch_num"] += 1
    else:
        log(f"SCRAPER: WARNING owner batch {num} ({len(lines)} lines) not sent; keeping in buffer")
        merged = lines + STATE["owner_batch"]
        STATE["owner_batch"] = merged[-_MAX_OWNER_BATCH_BUFFER:]


async def run_forever(
    on_elite_found=None, on_summary=None, on_new_country=None,
    on_country_done=None, on_day_reset=None, on_source_change=None,
    on_hourly_report=None, on_send_batch=None, on_auth_found=None,
    poll_seconds: int = 8,
):
    log("SCRAPER: started (modular SQLite WAL + Go/Python + strict residential)")
    await ensure_mmdb_readers()
    db = get_db()
    last_date = _today()
    last_summary_retry_ts = -_SUMMARY_RETRY_INTERVAL_SEC
    STATE["date"] = last_date

    while True:
        today = _today()
        if today != last_date:
            await _flush_owner_batch(on_send_batch, force=True)
            if on_summary and STATE["summary_sent_date"] != last_date:
                STATE["pending_summary_date"] = last_date
                last_summary_retry_ts = -_SUMMARY_RETRY_INTERVAL_SEC
            db.prune_checked_before(today)
            db.prune_quotas_before(today)
            STATE.update(date=today, done_for_day=False, summary_sent_date=None, hour_key=utc_hour_key(), hour_scraped=0)
            last_date = today
            log(f"SCRAPER: UTC day rolled over -> {today}")
            if on_day_reset:
                await on_day_reset(today)

        pending_day = STATE.get("pending_summary_date")
        if pending_day and on_summary and (time.monotonic() - last_summary_retry_ts) >= _SUMMARY_RETRY_INTERVAL_SEC:
            last_summary_retry_ts = time.monotonic()
            summary_prev = build_summary(pending_day)
            if not any(c > 0 for c in summary_prev["counts"].values()):
                log(f"SCRAPER: no proxies to archive for {pending_day}; clearing pending summary")
                STATE["pending_summary_date"] = None
            else:
                ok = await on_summary(summary_prev)
                if ok:
                    STATE["pending_summary_date"] = None
                    log(f"SCRAPER: daily summary posted for {pending_day}")
                else:
                    log(f"SCRAPER: WARNING daily summary failed for {pending_day}; will retry in {int(_SUMMARY_RETRY_INTERVAL_SEC)}s")

        if STATE.get("paused"):
            await asyncio.sleep(3)
            continue

        now_hour = utc_hour_key()
        if STATE["hour_key"] != now_hour:
            if STATE["hour_key"] is not None and on_hourly_report:
                await on_hourly_report(build_hourly_report())
            STATE["hour_key"], STATE["hour_scraped"] = now_hour, 0

        if STATE["done_for_day"] or all_countries_done():
            STATE["done_for_day"] = True
            await _flush_owner_batch(on_send_batch, force=True)
            if on_summary and STATE["summary_sent_date"] != today:
                if await on_summary(build_summary(today)):
                    STATE["summary_sent_date"] = today
            for _ in range(60):
                if not STATE["done_for_day"] or STATE["paused"] or _today() != last_date:
                    break
                await asyncio.sleep(5)
            continue

        t_fetch = time.monotonic()
        raw, source_changes = await scrape_all_with_health_async()
        raw, new_auth_items = await asyncio.to_thread(process_silent_auth_proxies, raw)
        if new_auth_items and on_auth_found:
            async def _handle_auth(items: list[dict]):
                try:
                    to_notify = await verify_auth_items_async(items) if get_auth_only_alive() else items
                    if to_notify:
                        await on_auth_found(to_notify)
                except Exception:
                    pass
            _spawn_bg(_handle_auth(new_auth_items))

        unchecked = await asyncio.to_thread(db.filter_unchecked, today, list(raw))
        total = len(unchecked)
        if total > 0 or source_changes:
            alive_src = sum(1 for v in SOURCE_HEALTH.values() if v)
            dead_src = sum(1 for v in SOURCE_HEALTH.values() if not v)
            log(f"SCRAPER: fetched raw={len(raw)} unchecked={total} in {time.monotonic() - t_fetch:.2f}s | sources alive={alive_src} dead={dead_src}")
        if source_changes and on_source_change:
            for change in source_changes:
                await on_source_change(change)
        if total == 0:
            await asyncio.sleep(15)
            continue

        before_countries = set(await asyncio.to_thread(db.list_countries))
        before_stats = await asyncio.to_thread(db.get_all_country_stats, today)
        before_done = {c for c, s in before_stats.items() if s["done"]}
        alive_buf, checked_buf, buf_lock, new_elite = [], [], asyncio.Lock(), []
        t_stream = time.monotonic()

        async def _flush(force: bool = False):
            nonlocal alive_buf, checked_buf
            async with buf_lock:
                a_snap = alive_buf if (force or len(alive_buf) >= FLUSH_EVERY_ALIVE) else []
                c_snap = checked_buf if (force or len(checked_buf) >= FLUSH_EVERY_CHECKED) else []
                if a_snap:
                    alive_buf = []
                if c_snap:
                    checked_buf = []
            if c_snap:
                await asyncio.to_thread(db.mark_checked_batch, today, c_snap)
            if a_snap:
                max_t, max_e = get_max_limits()
                stored = await asyncio.to_thread(db.upsert_proxies_batch, today, a_snap, max_t, max_e)
                if stored:
                    STATE["hour_scraped"] += len(stored)
                    for r in stored:
                        cc = (r.get("ip_country") or "XX").upper()
                        STATE["owner_batch"].append(format_batch_line(r, cc))
                        if on_elite_found and r["label"] == "ELITE-RESIDENTIAL":
                            new_elite.append((r, cc))
                    if len(STATE["owner_batch"]) >= OWNER_BATCH_SIZE:
                        _spawn_bg(_flush_owner_batch(on_send_batch))

        async def _on_checked(p: str):
            async with buf_lock:
                checked_buf.append(p)
                should = len(checked_buf) >= FLUSH_EVERY_CHECKED
            if should:
                await _flush()

        async def _on_result(r: dict):
            async with buf_lock:
                alive_buf.append(r)
                should = len(alive_buf) >= FLUSH_EVERY_ALIVE
            if should:
                await _flush()

        checked_n, alive_n = await check_stream_async(
            unchecked, on_result=_on_result, on_checked=_on_checked,
            should_stop=lambda: STATE["paused"] or STATE["done_for_day"],
        )
        await _flush(force=True)
        STATE["last_sweep_checked"], STATE["last_sweep_alive"] = checked_n, alive_n
        elapsed = time.monotonic() - t_stream
        stats_after = await asyncio.to_thread(db.get_all_country_stats, today)
        log(
            f"SCRAPER: sweep checked={checked_n}/{total} alive={alive_n} in {elapsed:.2f}s "
            f"({(checked_n / elapsed) if elapsed > 0 else 0:.1f}/s) | "
            f"today_total={sum(s['total'] for s in stats_after.values())} elite={sum(s['elite'] for s in stats_after.values())}"
        )
        if on_new_country:
            after_countries = set(await asyncio.to_thread(db.list_countries))
            for code in after_countries - before_countries:
                await on_new_country(code)
        if on_country_done:
            for code in {c for c, s in stats_after.items() if s["done"]} - before_done:
                await on_country_done(code)
        if on_elite_found:
            for r, cc in new_elite:
                await on_elite_found(r, cc)
        await asyncio.sleep(poll_seconds)
