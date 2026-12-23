"""High-level batch and streaming proxy verification orchestrator (Go binary + Python fallback)."""

import asyncio
import weakref
from typing import Awaitable, Callable, Optional

from checker_pkg.classify import _build_dead_result, _finalize_result, _ip_of, _valid_ip_str
from checker_pkg.go_bridge import _run_go_stream, find_go_checker_bin
from checker_pkg.lists import ensure_mmdb_readers
from checker_pkg.prober import _get_own_ip, _probe_fast
from checker_pkg.reputation import _get_sem, enrich_ips_bulk_async
from config import get_settings

_CFG = get_settings()
MAX_CONCURRENCY = _CFG.check_concurrency
USER_CHECK_CONCURRENCY = _CFG.user_check_concurrency

_probe_sems: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()
_user_probe_sems: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()
_vault_probe_sems: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()


async def classify_batch_async(proxies: list[str], pool_kind: str = "bg") -> list[dict]:
    if not proxies:
        return []
    own_ip = await _get_own_ip()
    probed: list[tuple[str, bool, str, float, str, bool]] = []
    go_bin = find_go_checker_bin()

    if go_bin:
        go_conc = USER_CHECK_CONCURRENCY if pool_kind == "user" else (15 if pool_kind == "vault" else max(MAX_CONCURRENCY, 10))
        seen_go: set[str] = set()

        async def _collect(p, is_alive, anon, ms, exit_ip, https_ok):
            if p and p not in seen_go:
                seen_go.add(p)
                probed.append((p, is_alive, anon, ms, exit_ip, https_ok))

        ok = await _run_go_stream(go_bin, proxies, own_ip, _collect, concurrency=go_conc)
        if not ok:
            missing = [p for p in proxies if p not in seen_go]
            if missing:
                sem_map = {"user": (_user_probe_sems, USER_CHECK_CONCURRENCY), "vault": (_vault_probe_sems, 15)}
                tbl, sz = sem_map.get(pool_kind, (_probe_sems, MAX_CONCURRENCY))
                sem = _get_sem(tbl, sz)

                async def worker_m(p: str):
                    async with sem:
                        alive, anon, ms, exit_ip, https_ok = await _probe_fast(p, own_ip)
                        return p, alive, anon, ms, exit_ip, https_ok

                probed.extend(await asyncio.gather(*(worker_m(p) for p in missing)))
        elif not probed:
            go_bin = None

    if not go_bin:
        sem_map = {"user": (_user_probe_sems, USER_CHECK_CONCURRENCY), "vault": (_vault_probe_sems, 15)}
        tbl, sz = sem_map.get(pool_kind, (_probe_sems, MAX_CONCURRENCY))
        sem = _get_sem(tbl, sz)

        async def worker(p: str):
            async with sem:
                alive, anon, ms, exit_ip, https_ok = await _probe_fast(p, own_ip)
                return p, alive, anon, ms, exit_ip, https_ok

        probed = await asyncio.gather(*(worker(p) for p in proxies))

    alive_items, results = [], []
    for p, alive, anon, ms, exit_ip, https_ok in probed:
        if not alive:
            results.append(_build_dead_result(p))
        else:
            ip = exit_ip if _valid_ip_str(exit_ip) else (_ip_of(p) or "")
            alive_items.append((p, anon, ms, ip, https_ok))

    if not alive_items:
        return results
    ip_map = await enrich_ips_bulk_async(list({ip for _, _, _, ip, _ in alive_items if ip}))
    results.extend(_finalize_result(p, anon, ms, ip, https_ok, ip_map) for p, anon, ms, ip, https_ok in alive_items)
    return results


async def check_stream_async(
    proxies: list[str],
    on_result: Callable[[dict], Awaitable[None]],
    on_checked: Optional[Callable[[str], Awaitable[None]]] = None,
    should_stop: Optional[Callable[[], bool]] = None,
    workers: int | None = None,
) -> tuple[int, int]:
    if not proxies:
        return 0, 0
    await ensure_mmdb_readers()
    checked = alive = 0
    lock = asyncio.Lock()

    go_bin = find_go_checker_bin()
    already_probed: set[str] = set()
    if go_bin:
        own_ip = await _get_own_ip()
        go_conc = max(workers or MAX_CONCURRENCY, 10)
        enrich_limit = max(4, min(12, _CFG.dnsbl_concurrency))
        enrich_sem = asyncio.Semaphore(enrich_limit)
        enrich_tasks: set[asyncio.Task] = set()

        async def _enrich_and_emit(p: str, anon: str, ms: float, exit_ip: str, https_ok: bool):
            try:
                ip = exit_ip if _valid_ip_str(exit_ip) else (_ip_of(p) or "")
                ip_map = await enrich_ips_bulk_async([ip]) if ip else {}
                await on_result(_finalize_result(p, anon, ms, ip, https_ok, ip_map))
            finally:
                enrich_sem.release()

        async def _on_go_probe(p: str, is_alive: bool, anon: str, ms: float, exit_ip: str, https_ok: bool):
            nonlocal checked, alive
            if not p:
                return
            already_probed.add(p)
            async with lock:
                checked += 1
            if on_checked:
                await on_checked(p)
            if is_alive and not (should_stop and should_stop()):
                async with lock:
                    alive += 1
                await enrich_sem.acquire()
                try:
                    t = asyncio.create_task(_enrich_and_emit(p, anon, ms, exit_ip, https_ok))
                except BaseException:
                    enrich_sem.release()
                    raise
                enrich_tasks.add(t)
                t.add_done_callback(enrich_tasks.discard)

        ok = await _run_go_stream(go_bin, proxies, own_ip, _on_go_probe, should_stop=should_stop, concurrency=go_conc)
        if enrich_tasks:
            await asyncio.gather(*enrich_tasks, return_exceptions=True)
        if ok:
            return checked, alive

    # Fallback only checks proxies that weren't already emitted by Go
    remaining = [p for p in proxies if p not in already_probed]
    if not remaining:
        return checked, alive

    probe_sem = _get_sem(_probe_sems, MAX_CONCURRENCY)
    num_workers = max(8, min(workers or MAX_CONCURRENCY, len(remaining)))
    q: asyncio.Queue[Optional[str]] = asyncio.Queue(maxsize=num_workers * 4)

    async def consumer():
        nonlocal checked, alive
        while True:
            item = await q.get()
            if item is None:
                q.task_done()
                break
            try:
                if should_stop and should_stop():
                    continue
                own_ip = await _get_own_ip()
                async with probe_sem:
                    is_alive, anon, ms, exit_ip, https_ok = await _probe_fast(item, own_ip)
                async with lock:
                    checked += 1
                if on_checked:
                    await on_checked(item)
                if is_alive and not (should_stop and should_stop()):
                    ip = exit_ip if _valid_ip_str(exit_ip) else (_ip_of(item) or "")
                    ip_map = await enrich_ips_bulk_async([ip]) if ip else {}
                    async with lock:
                        alive += 1
                    await on_result(_finalize_result(item, anon, ms, ip, https_ok, ip_map))
            finally:
                q.task_done()

    tasks = [asyncio.create_task(consumer()) for _ in range(num_workers)]
    for p in remaining:
        if should_stop and should_stop():
            break
        await q.put(p)
    for _ in range(num_workers):
        await q.put(None)
    await q.join()
    await asyncio.gather(*tasks, return_exceptions=True)
    return checked, alive


async def check_bulk_async(proxies: list[str]) -> list[dict]:
    return await classify_batch_async(proxies, pool_kind="user")


async def check_vault_async(proxies: list[str]) -> list[dict]:
    return await classify_batch_async(proxies, pool_kind="vault")
