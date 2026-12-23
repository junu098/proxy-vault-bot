"""Async HTTP fetching with redirect validation, ETag cache, jsDelivr fallback, and cooldowns."""

import asyncio
import json
import random
import re
import time
from urllib.parse import parse_qs, urlencode, urljoin, urlparse, urlunparse

import aiohttp

from sources_pkg.parser import extract_proxies_from_text
from sources_pkg.store import (
    SOURCE_ATTEMPTS,
    SOURCE_ETAG,
    SOURCE_FAIL_COUNT,
    SOURCE_HEALTH,
    SOURCE_LAST_COUNT,
    SOURCE_LAST_ERROR,
    SOURCE_MODIFIED,
    SOURCE_NEXT_TRY,
    SOURCE_PROTOCOL,
    SOURCES,
    SafeDNSResolver,
    _infer_proto_from_url,
    _sources_lock,
    reload_sources_if_changed,
)

MAX_RESPONSE_BYTES = 10 * 1024 * 1024
MAX_REDIRECTS = 5
PERMANENT_HTTP_ERRORS = {400, 401, 403, 404, 410, 451}
RETRY_TIMEOUTS = (8.0, 12.0, 16.0, 22.0, 28.0)
CHECKERPROXY_ARCHIVE_RE = re.compile(
    r"^https?://(?:www\.)?checkerproxy\.net/v1/landing/archive(?:/\d{4}-\d{2}-\d{2})?/?$",
    re.I,
)
CHECKERPROXY_ARCHIVE_BASE = "https://checkerproxy.net/v1/landing/archive"
ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _is_checkerproxy_archive_url(url: str) -> bool:
    return bool(CHECKERPROXY_ARCHIVE_RE.match((url or "").strip()))


def _github_to_jsdelivr(url: str) -> str | None:
    m = re.match(r"^https?://raw\.githubusercontent\.com/([^/]+)/([^/]+)/([^/]+)/(.+)$", url.strip(), re.I)
    return f"https://cdn.jsdelivr.net/gh/{m.group(1)}/{m.group(2)}@{m.group(3)}/{m.group(4)}" if m else None


def _with_page_param(url: str, page_num: int) -> str:
    parsed = urlparse(url)
    qs = parse_qs(parsed.query, keep_blank_values=True)
    qs["page"] = [str(page_num)]
    return urlunparse(parsed._replace(query=urlencode(qs, doseq=True)))


async def _read_bounded_text(resp: aiohttp.ClientResponse, limit: int = MAX_RESPONSE_BYTES) -> str:
    chunks, total = [], 0
    async for chunk in resp.content.iter_chunked(65536):
        total += len(chunk)
        if total > limit:
            chunks.append(chunk[: max(0, limit - (total - len(chunk)))])
            break
        chunks.append(chunk)
    return b"".join(chunks).decode("utf-8", errors="ignore")


async def _safe_get(
    session: aiohttp.ClientSession, url: str, timeout: aiohttp.ClientTimeout,
    extra_headers: dict[str, str] | None = None,
) -> tuple[int, dict, str, bool]:
    current_url, origin, headers = url, urlparse(url).netloc.lower(), dict(extra_headers or {})
    for _ in range(MAX_REDIRECTS + 1):
        parsed = urlparse(current_url)
        if parsed.scheme not in ("http", "https") or parsed.username or parsed.password:
            return 0, {}, "blocked by SSRF policy", True
        if parsed.netloc.lower() != origin:
            headers.pop("If-None-Match", None)
            headers.pop("If-Modified-Since", None)
        try:
            async with session.get(current_url, timeout=timeout, headers=headers, allow_redirects=False) as resp:
                if resp.status in (301, 302, 303, 307, 308):
                    loc = resp.headers.get("Location")
                    if not loc:
                        return resp.status, dict(resp.headers), "", False
                    current_url = urljoin(current_url, loc)
                    continue
                if resp.status == 304:
                    return 304, dict(resp.headers), "", False
                return resp.status, dict(resp.headers), (await _read_bounded_text(resp) if resp.status == 200 else ""), False
        except OSError as e:
            if "SSRF blocked" in str(e):
                return 0, {}, str(e), True
            raise
    return 0, {}, "too many redirects", False


async def _fetch_single_url(
    session: aiohttp.ClientSession, name: str, url: str, proto: str,
    max_attempts: int = 5, use_cache_headers: bool = True,
) -> dict:
    mirror_url, last_error, attempt = _github_to_jsdelivr(url), "unknown error", 0
    cache_key = (name, url)
    cond = {}
    if use_cache_headers:
        if cache_key in SOURCE_ETAG:
            cond["If-None-Match"] = SOURCE_ETAG[cache_key]
        if cache_key in SOURCE_MODIFIED:
            cond["If-Modified-Since"] = SOURCE_MODIFIED[cache_key]

    for attempt in range(1, max_attempts + 1):
        target = mirror_url if (mirror_url and attempt in (3, 4)) else url
        t_lim = RETRY_TIMEOUTS[min(attempt - 1, len(RETRY_TIMEOUTS) - 1)]
        try:
            status, headers, text, blocked = await _safe_get(
                session, target, aiohttp.ClientTimeout(total=t_lim, connect=min(8.0, t_lim / 2)),
                cond if target == url else None,
            )
            if blocked:
                last_error = "SSRF blocked (permanent)"; break
            if status == 304:
                return {"name": name, "url": url, "ok": True, "not_modified": True, "count": SOURCE_LAST_COUNT.get(name, 0), "attempts": attempt, "error": None, "lines": []}
            if status == 200:
                if target == url:
                    if headers.get("ETag"):
                        SOURCE_ETAG[cache_key] = headers["ETag"]
                    if headers.get("Last-Modified"):
                        SOURCE_MODIFIED[cache_key] = headers["Last-Modified"]
                lines = await asyncio.to_thread(extract_proxies_from_text, text, proto)
                if lines:
                    SOURCE_LAST_COUNT[name] = len(lines)
                    return {"name": name, "url": url, "ok": True, "count": len(lines), "attempts": attempt, "error": None, "lines": lines}
                if any(k in text.strip()[:300].lower() for k in ('"code":4000', '"code": 4000', "login", "unauthorized", "forbidden")):
                    last_error = "login/auth required (permanent)"; break
                last_error = "empty/unparseable response"
                if attempt >= 2:
                    break
            elif status in PERMANENT_HTTP_ERRORS:
                last_error = f"HTTP {status} (permanent)"; break
            elif status == 429:
                ra = headers.get("Retry-After", "")
                last_error = "HTTP 429 rate-limited"
                if attempt < max_attempts:
                    await asyncio.sleep(min(float(ra) if str(ra).isdigit() else (1.5 * attempt), 8.0))
                    continue
            else:
                last_error = text if status == 0 and text else f"HTTP {status}"
        except asyncio.TimeoutError:
            last_error = f"Timeout ({int(t_lim)}s)"
        except aiohttp.ClientError as e:
            last_error = f"ConnError: {type(e).__name__}"
        except Exception as e:
            last_error = str(e)[:80]
        if attempt < max_attempts:
            await asyncio.sleep(min(5.0, (0.6 * (2 ** (attempt - 1))) + random.uniform(0.1, 0.5)))

    return {"name": name, "url": url, "ok": False, "count": 0, "attempts": max(1, attempt), "error": f"{last_error} (tried {max(1, attempt)}x)", "lines": []}


async def _fetch_paginated_source(session: aiohttp.ClientSession, name: str, url: str, max_pages: int = 50) -> dict:
    proto = SOURCE_PROTOCOL.get(name, "http")
    all_lines, seen, pages, last_err = [], set(), 0, None
    for page in range(1, max_pages + 1):
        res = await _fetch_single_url(session, name, _with_page_param(url, page), proto, max_attempts=3, use_cache_headers=False)
        if not res["ok"]:
            if page == 1:
                return res
            last_err = res.get("error"); break
        pages += 1
        added = 0
        for p in res["lines"]:
            if p not in seen:
                seen.add(p); all_lines.append(p); added += 1
        if added == 0:
            break
        await asyncio.sleep(0.2)
    if not all_lines:
        return {"name": name, "url": url, "ok": False, "count": 0, "attempts": pages or 1, "error": last_err or "empty paginated response", "lines": []}
    SOURCE_LAST_COUNT[name] = len(all_lines)
    return {"name": name, "url": url, "ok": True, "count": len(all_lines), "attempts": pages, "error": None, "lines": all_lines}


async def _fetch_checkerproxy_archive(session: aiohttp.ClientSession, name: str, url: str) -> dict:
    """Fetch CheckerProxy archive index, then fetch each listed date sequentially."""
    proto = SOURCE_PROTOCOL.get(name, "http")
    index_url = CHECKERPROXY_ARCHIVE_BASE
    index_text, last_err, index_attempts = "", "unknown error", 0

    for attempt in range(1, 4):
        index_attempts = attempt
        t_lim = RETRY_TIMEOUTS[min(attempt - 1, len(RETRY_TIMEOUTS) - 1)]
        try:
            status, headers, text, blocked = await _safe_get(
                session, index_url, aiohttp.ClientTimeout(total=t_lim, connect=min(8.0, t_lim / 2)),
            )
            if blocked:
                last_err = "SSRF blocked (permanent)"; break
            if status == 200 and text:
                index_text = text; break
            if status in PERMANENT_HTTP_ERRORS:
                last_err = f"HTTP {status} (permanent)"; break
            if status == 429:
                ra = headers.get("Retry-After", "")
                last_err = "HTTP 429 rate-limited"
                if attempt < 3:
                    await asyncio.sleep(min(float(ra) if str(ra).isdigit() else (1.5 * attempt), 8.0))
                    continue
            else:
                last_err = text if status == 0 and text else f"HTTP {status}"
        except asyncio.TimeoutError:
            last_err = f"Timeout ({int(t_lim)}s)"
        except aiohttp.ClientError as e:
            last_err = f"ConnError: {type(e).__name__}"
        except Exception as e:
            last_err = str(e)[:80]
        if attempt < 3:
            await asyncio.sleep(min(5.0, (0.6 * (2 ** (attempt - 1))) + random.uniform(0.1, 0.5)))

    if not index_text:
        return {"name": name, "url": url, "ok": False, "count": 0, "attempts": max(1, index_attempts), "error": f"{last_err} (tried {max(1, index_attempts)}x)", "lines": []}

    dates: list[str] = []
    seen_dates: set[str] = set()
    try:
        payload = json.loads(index_text)
        items = (payload.get("data") or {}).get("items") or []
        for item in items:
            if not isinstance(item, dict):
                continue
            d = str(item.get("date") or "").strip()
            pc = item.get("proxyCount")
            if isinstance(pc, (int, float)) and pc <= 0:
                continue
            if ISO_DATE_RE.match(d) and d not in seen_dates:
                seen_dates.add(d)
                dates.append(d)
    except Exception as e:
        return {"name": name, "url": url, "ok": False, "count": 0, "attempts": max(1, index_attempts), "error": f"archive JSON parse error: {str(e)[:60]}", "lines": []}

    if not dates:
        return {"name": name, "url": url, "ok": False, "count": 0, "attempts": max(1, index_attempts), "error": "empty archive date list", "lines": []}

    all_lines, seen_proxies, fetched_dates = [], set(), 0
    for idx, d in enumerate(dates):
        date_url = f"{CHECKERPROXY_ARCHIVE_BASE}/{d}"
        res = await _fetch_single_url(session, name, date_url, proto, max_attempts=3, use_cache_headers=False)
        if res["ok"]:
            fetched_dates += 1
            for p in res["lines"]:
                if p not in seen_proxies:
                    seen_proxies.add(p)
                    all_lines.append(p)
        else:
            last_err = res.get("error")
        if idx + 1 < len(dates):
            await asyncio.sleep(0.15)

    if not all_lines:
        return {"name": name, "url": url, "ok": False, "count": 0, "attempts": fetched_dates or index_attempts, "error": last_err or "empty archive responses", "lines": []}
    SOURCE_LAST_COUNT[name] = len(all_lines)
    return {"name": name, "url": url, "ok": True, "count": len(all_lines), "attempts": fetched_dates, "error": None, "lines": all_lines}


def _schedule_source_cooldown(name: str, ok: bool, error: str | None = None):
    now = time.monotonic()
    if ok:
        SOURCE_FAIL_COUNT[name] = 0
        SOURCE_NEXT_TRY[name] = now + 180.0
    else:
        fails = SOURCE_FAIL_COUNT.get(name, 0) + 1
        SOURCE_FAIL_COUNT[name] = fails
        SOURCE_NEXT_TRY[name] = now + (7200.0 if (error and "permanent" in error.lower()) else min(3600.0, 300.0 * (2 ** min(fails - 1, 4))))


async def scrape_all_with_health_async(force: bool = False) -> tuple[set[str], list[dict]]:
    reload_sources_if_changed()
    proxies, changes, now = set(), [], time.monotonic()
    with _sources_lock:
        snapshot = list(SOURCES.items())
    due = [(n, u) for n, u in snapshot if force or now >= SOURCE_NEXT_TRY.get(n, 0.0)]
    if not due:
        return proxies, changes

    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36", "Accept": "application/json,text/plain,text/csv,text/html,*/*;q=0.8"}
    connector = aiohttp.TCPConnector(limit=24, limit_per_host=4, ttl_dns_cache=300, resolver=SafeDNSResolver())
    sem = asyncio.Semaphore(16)

    async def bounded(session, name, url):
        async with sem:
            if _is_checkerproxy_archive_url(url):
                return await _fetch_checkerproxy_archive(session, name, url)
            if "page" in parse_qs(urlparse(url).query):
                return await _fetch_paginated_source(session, name, url, max_pages=50)
            return await _fetch_single_url(session, name, url, SOURCE_PROTOCOL.get(name, _infer_proto_from_url(url)), max_attempts=5, use_cache_headers=(not force))

    async with aiohttp.ClientSession(connector=connector, headers=headers) as session:
        results = await asyncio.gather(*(bounded(session, n, u) for n, u in due))

    for info in results:
        name, was_ok, now_ok, err = info["name"], SOURCE_HEALTH.get(info["name"]), info["ok"], info.get("error")
        SOURCE_ATTEMPTS[name] = info.get("attempts", 1)
        _schedule_source_cooldown(name, now_ok, err)
        SOURCE_LAST_ERROR.pop(name, None) if now_ok else SOURCE_LAST_ERROR.__setitem__(name, err or "failed")
        if was_ok is None:
            SOURCE_HEALTH[name] = now_ok
        elif was_ok != now_ok:
            changes.append({"name": name, "url": info["url"], "now_ok": now_ok, "was_ok": was_ok, "error": err, "count": info.get("count", 0)})
            SOURCE_HEALTH[name] = now_ok
        if now_ok and info.get("lines"):
            proxies.update(info["lines"])
    return proxies, changes
