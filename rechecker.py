"""Periodic background re-checker keeping verified proxies fresh by pruning dead ones."""

import asyncio
import logging

from checker_v2 import classify_batch_async
from config import get_settings, utc_today_str
from scraper_worker import STATE, get_max_limits
from storage import get_db


async def run_recheck_once(logger: logging.Logger) -> tuple[int, int, int]:
    """Re-tests oldest verified proxies (ELITE-* and FAST first). Returns (checked, alive, removed)."""
    cfg = get_settings()
    db = get_db()
    day = utc_today_str()
    stale = await asyncio.to_thread(
        db.list_stale_proxies, day, cfg.recheck_min_age_seconds, cfg.recheck_batch_size
    )
    if not stale:
        return 0, 0, 0

    results = await classify_batch_async(stale, pool_kind="vault")
    dead = [r["proxy"] for r in results if r["label"] == "DEAD"]
    alive = [r for r in results if r["label"] != "DEAD"]
    max_total, _ = get_max_limits()
    await asyncio.to_thread(db.apply_recheck_results, dead, alive, max_total)
    logger.info(f"RECHECK: checked={len(stale)} alive={len(alive)} pruned={len(dead)}")
    return len(stale), len(alive), len(dead)


async def run_rechecker_forever(logger: logging.Logger):
    cfg = get_settings()
    interval = cfg.recheck_interval_seconds
    # Give initial scrape time to populate the pool
    await asyncio.sleep(min(180, interval))
    while True:
        try:
            if not STATE.get("paused"):
                await run_recheck_once(logger)
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.warning(f"RECHECK: error during cycle ({e})")
        await asyncio.sleep(interval)
