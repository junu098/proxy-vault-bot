"""IP reputation enrichment: offline MMDB + LRU cache + bounded DNSBL & rDNS PTR."""

import asyncio
import os
import weakref
from collections import OrderedDict
from typing import Optional

import aiodns
import maxminddb

from checker_pkg.classify import _valid_ip_str
from checker_pkg.lists import (
    HOSTING_KEYWORDS,
    HOSTING_WORD_RE,
    INSTITUTION_OR_TRANSIT_KEYWORDS,
    MOBILE_KEYWORDS,
    PTR_HOSTING_RE,
    PTR_RESIDENTIAL_RE,
    RESIDENTIAL_ISP_KEYWORDS,
    TOXIC_ASN_KEYWORDS,
    _is_cloud_ip,
    _is_toxic_ip,
    ensure_mmdb_readers,
    lookup_geo_fields_locked,
)
from config import get_settings

_CFG = get_settings()
DNSBL_CONCURRENCY = _CFG.dnsbl_concurrency
PTR_CONCURRENCY = _CFG.ptr_concurrency
# Removed dnsbl.sorbs.net (shut down June 2024) and b.barracudacentral.org (requires registration).
# Override via DNSBL_ZONES="zone1,zone2" if using registered zones.
_env_zones = [z.strip() for z in os.environ.get("DNSBL_ZONES", "").split(",") if z.strip()]
DNSBL_ZONES = tuple(_env_zones) if _env_zones else ("bl.spamcop.net",)

_IP_CACHE_MAX = 50_000
_ip_meta_cache: OrderedDict[str, dict] = OrderedDict()
_dnsbl_sems: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()
_ptr_sems: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()
_dnsbl_resolvers: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()


def _get_sem(table: weakref.WeakKeyDictionary, size: int) -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    sem = table.get(loop)
    if sem is None:
        sem = asyncio.Semaphore(size)
        table[loop] = sem
    return sem


def _get_dns_resolver() -> aiodns.DNSResolver:
    loop = asyncio.get_running_loop()
    res = _dnsbl_resolvers.get(loop)
    if res is None:
        res = aiodns.DNSResolver(loop=loop, timeout=1.2, tries=1)
        _dnsbl_resolvers[loop] = res
    return res


def _cache_get(ip: str) -> Optional[dict]:
    val = _ip_meta_cache.get(ip)
    if val is not None:
        _ip_meta_cache.move_to_end(ip)
    return val


def _cache_put(ip: str, info: dict):
    _ip_meta_cache[ip] = info
    _ip_meta_cache.move_to_end(ip)
    while len(_ip_meta_cache) > _IP_CACHE_MAX:
        _ip_meta_cache.popitem(last=False)


def _lookup_mmdb_sync(
    ip: str,
    country_reader: Optional[maxminddb.Reader],
    asn_reader: Optional[maxminddb.Reader],
) -> dict:
    country, org, asn_num = "XX", "", 0
    try:
        if country_reader is not None:
            c_rec = country_reader.get(ip)
            if isinstance(c_rec, dict):
                country = ((c_rec.get("country") or {}).get("iso_code") or (c_rec.get("registered_country") or {}).get("iso_code") or "XX").upper()
    except Exception:
        pass
    try:
        if asn_reader is not None:
            a_rec = asn_reader.get(ip)
            if isinstance(a_rec, dict):
                org = str(a_rec.get("autonomous_system_organization") or "")
                asn_num = int(a_rec.get("autonomous_system_number") or 0)
    except Exception:
        pass
    return _classify_geo_meta(ip, country, org, asn_num)


def _classify_geo_meta(ip: str, country: str, org: str, asn_num: int) -> dict:

    org_lower = org.lower()
    is_blocklisted = _is_toxic_ip(ip)
    is_toxic_asn = any(kw in org_lower for kw in TOXIC_ASN_KEYWORDS)
    is_institution = any(kw in org_lower for kw in INSTITUTION_OR_TRANSIT_KEYWORDS)
    is_dc = (
        _is_cloud_ip(ip) or is_toxic_asn
        or any(kw in org_lower for kw in HOSTING_KEYWORDS)
        or bool(HOSTING_WORD_RE.search(org_lower))
    )
    is_mobile = (not is_dc) and (not is_institution) and any(kw in org_lower for kw in MOBILE_KEYWORDS)
    is_verified_res = (not is_dc) and (not is_institution) and (not is_mobile) and any(kw in org_lower for kw in RESIDENTIAL_ISP_KEYWORDS)

    if is_blocklisted:
        ip_type, score = ("datacenter" if is_dc else ("mobile" if is_mobile else "unknown")), 10
    elif is_toxic_asn:
        ip_type, score = "datacenter", 20
    elif is_mobile:
        ip_type, score = "mobile", 86
    elif is_dc:
        ip_type, score = "datacenter", 48
    elif is_verified_res:
        ip_type, score = "residential", 88
    elif is_institution:
        ip_type, score = "unknown", 50
    else:
        ip_type, score = "unverified", 64

    return {
        "score": score, "grade": "A" if score >= 80 else ("B" if score >= 50 else "D"),
        "type": ip_type, "country": country, "is_dc": is_dc, "is_proxy": False,
        "is_mobile": is_mobile, "is_toxic_base": is_blocklisted or is_toxic_asn,
        "asn": asn_num, "org": org, "ptr_hint": "",
    }


async def _check_ip_dnsbl(ip: str, sem: asyncio.Semaphore) -> int:
    parts = ip.split(".")
    if len(parts) != 4:
        return 0
    rev = ".".join(reversed(parts))
    resolver = _get_dns_resolver()

    async def query_zone(zone: str) -> int:
        try:
            ans = await resolver.query(f"{rev}.{zone}", "A")
            return 1 if ans else 0
        except Exception:
            return 0

    async with sem:
        return sum(await asyncio.gather(*(query_zone(z) for z in DNSBL_ZONES)))


async def _check_ptr_hint(ip: str, sem: asyncio.Semaphore) -> str:
    resolver = _get_dns_resolver()
    async with sem:
        try:
            rec = await resolver.gethostbyaddr(ip)
            host = str(getattr(rec, "name", "") or "").lower()
            if host:
                if PTR_HOSTING_RE.search(host):
                    return "dc"
                if PTR_RESIDENTIAL_RE.search(host):
                    return "res"
        except Exception:
            pass
    return ""


async def enrich_ips_bulk_async(ips: list[str]) -> dict[str, dict]:
    result: dict[str, dict] = {}
    to_check: list[str] = []
    await ensure_mmdb_readers()

    for ip in set(ips):
        if not ip:
            continue
        cached = _cache_get(ip)
        if cached is not None:
            result[ip] = cached
            continue
        country, org, asn_num = lookup_geo_fields_locked(ip)
        info = _classify_geo_meta(ip, country, org, asn_num)
        result[ip] = info
        if not info.get("is_toxic_base") and info.get("type") in ("residential", "mobile", "unverified") and _valid_ip_str(ip) and "." in ip:
            to_check.append(ip)
        else:
            _cache_put(ip, info)

    if to_check:
        dns_sem = _get_sem(_dnsbl_sems, DNSBL_CONCURRENCY)
        ptr_sem = _get_sem(_ptr_sems, PTR_CONCURRENCY)
        dnsbl_counts, ptr_hints = await asyncio.gather(
            asyncio.gather(*(_check_ip_dnsbl(ip, dns_sem) for ip in to_check)),
            asyncio.gather(*(_check_ptr_hint(ip, ptr_sem) for ip in to_check)),
        )
        for ip, hits, ptr in zip(to_check, dnsbl_counts, ptr_hints):
            info = dict(result[ip])
            info["ptr_hint"] = ptr
            if ptr == "dc":
                info["type"], info["is_dc"], info["score"] = "datacenter", True, min(info["score"], 48)
            elif ptr == "res" and info["type"] == "unverified" and not info.get("is_toxic_base"):
                info["type"], info["score"] = "residential", max(info["score"], 84)
            if hits >= 1:
                info["is_proxy"], info["score"], info["grade"] = True, min(info["score"], 15 if hits >= 2 else 28), "D"
            elif info["score"] >= 80:
                info["grade"] = "A"
            elif info["score"] >= 50:
                info["grade"] = "B"
            result[ip] = info
            _cache_put(ip, info)
    return result
