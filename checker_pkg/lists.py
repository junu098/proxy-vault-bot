"""Offline MaxMind MMDB, FireHOL, Spamhaus, Tor, AWS, GCP, and Cloudflare CIDR manager."""

import asyncio
import bisect
import gzip
import io
import ipaddress
import json
import os
import re
import sys
import threading
import time
import weakref
from pathlib import Path
from typing import Optional

import aiohttp
import maxminddb

from config import DATA_DIR

GEOIP_DIR = DATA_DIR / "geoip"
COUNTRY_MMDB = GEOIP_DIR / "GeoLite2-Country.mmdb"
ASN_MMDB = GEOIP_DIR / "GeoLite2-ASN.mmdb"
BLOCKLIST_FILE = GEOIP_DIR / "toxic_cidrs.txt"
CLOUD_CIDRS_FILE = GEOIP_DIR / "cloud_cidrs.txt"
TOR_EXITS_FILE = GEOIP_DIR / "tor_exits.txt"

MMDB_MAX_AGE_SECONDS = 30 * 86400
LIST_MAX_AGE_SECONDS = 7 * 86400
MAX_GUNZIP_BYTES = 64 * 1024 * 1024

MMDB_SOURCES = {
    COUNTRY_MMDB: (
        "https://cdn.jsdelivr.net/npm/geolite2-country/GeoLite2-Country.mmdb.gz",
        "https://raw.githubusercontent.com/P3TERX/GeoLite.mmdb/download/GeoLite2-Country.mmdb",
    ),
    ASN_MMDB: (
        "https://cdn.jsdelivr.net/npm/geolite2-asn/GeoLite2-ASN.mmdb.gz",
        "https://raw.githubusercontent.com/P3TERX/GeoLite.mmdb/download/GeoLite2-ASN.mmdb",
    ),
}
BLOCKLIST_URLS = (
    "https://raw.githubusercontent.com/firehol/blocklist-ipsets/master/firehol_level1.netset",
    "https://www.spamhaus.org/drop/drop.txt",
)
TOR_EXIT_URL = "https://check.torproject.org/torbulkexitlist"
AWS_RANGES_URL = "https://ip-ranges.amazonaws.com/ip-ranges.json"
GCP_RANGES_URL = "https://www.gstatic.com/ipranges/cloud.json"
CF_RANGES_URL = "https://www.cloudflare.com/ips-v4"

TOXIC_ASN_KEYWORDS = (
    "m247", "tzulo", "quadranet", "psychz", "sharktech", "frantech",
    "buyvm", "racknerd", "hostwinds", "interserver", "colocrossing",
    "datacamp", "cdn77", "serverius", "alexhost", "pq.hosting", "aeza",
    "melbikomas", "stark industries", "privatelayer", "total server",
    "vdsina", "selectel", "b2 net", "greencloud", "cloudie", "dedipath",
    "datawagon", "hostinger", "gthost", "clouvider", "velia", "packetstream",
    "iproyal", "oxylabs", "luminati", "bright data", "smartproxy",
)

HOSTING_KEYWORDS = (
    "amazon", "aws", "google cloud", "google llc", "microsoft", "azure",
    "digitalocean", "ovh", "hetzner", "linode", "akamai", "vultr", "choopa",
    "alibaba", "tencent", "oracle", "contabo", "leaseweb", "scaleway",
    "upcloud", "datacenter", "data center", "hosting", "vps", "colocation",
    "fly.io", "render", "heroku", "cloudflare", "fastly", "bunny", "gcore",
    "ionos", "strato", "netcup", "worldstream", "kamatera", "hivelocity",
    "phoenixnap", "rackspace", "equinix", "coreix", "servers.com", "zenlayer",
    "limestone", "packethub", "nexeon", "performive", "cogent", "godaddy",
    "bluehost", "dreamhost", "namecheap", "hurricane electric", "digital energy",
    "m247", "tzulo", "quadranet", "psychz", "sharktech", "frantech",
    "buyvm", "racknerd", "hostwinds", "interserver", "clouvider", "gthost",
    "hosteurope", "oneprovider", "soyoustart", "kimsufi", "online s.a.s",
    "aruba s.p.a", "hetzner online", "cherry servers", "timeweb", "beget",
    "reg.ru", "firstvds", "is*hosting", "aeza", "stark industries",
)

INSTITUTION_OR_TRANSIT_KEYWORDS = (
    "university", "college", "school", "institute", "hospital",
    "government", "ministry", "department of", "defense", "military",
    "research", "foundation", "transit", "backbone", "internet exchange",
    "lumen", "level 3", "tata communications", "ntt communications", "gtt",
    "telia carrier", "arelion", "zayo", "pccw", "ripe ncc", "arin", "apnic",
)

RESIDENTIAL_ISP_KEYWORDS = (
    "comcast", "xfinity", "charter", "spectrum", "cox communications", "frontier communications",
    "centurylink", "verizon fios", "at&t services", "att-internet", "at&t corp", "windstream",
    "optimum", "altice", "mediacom", "rcn", "earthlink", "sonic telecom", "astound",
    "bt limited", "british telecommunications", "virgin media", "sky uk", "talktalk", "plusnet",
    "deutsche telekom", "vodafone kabel", "1&1 versatel", "telekom deutschland",
    "orange s.a.", "free sas", "sfr", "bouygues telecom", "telecom italia", "fastweb",
    "telefonica", "movistar", "ziggo", "kpn", "proximus", "swisscom", "telia",
    "rogers communications", "bell canada", "telus", "shaw communications", "videotron",
    "reliance jio", "bharti airtel", "bsnl", "act fibernet", "hathway", "spectra", "you broadband",
    "china telecom", "china unicom", "china mobile", "chinatelecom", "chinaunicom",
    "korea telecom", "kt corporation", "sk broadband", "lg uplus", "lg powercomm",
    "ntt east", "ntt west", "ocn", "kddi", "j:com", "biglobe", "nifty", "softbank bb",
    "telstra", "tpg telecom", "iinet", "optus", "spark new zealand", "chorus",
    "claro", "vivo", "telefonica brasil", "tim brasil", "oi s.a.", "net servicos",
    "rostelecom", "er-telecom", "mts pao", "beeline", "kyivstar", "ukrtelecom",
    "orange polska", "vectra", "upc", "turk telekom", "superonline", "pldt", "globe telecom",
    "telkom indonesia", "singtel", "starhub", "m1 limited", "time dotcom", "telekom malaysia",
    "tot public", "true internet", "ais fibre", "vnpt", "fpt telecom", "viettel",
    "telkom sa", "afrihost", "webafrica", "telecom egypt", "etisalat", "du ",
    "bezeq", "hot telecom", "megacable", "total play", "telmex", "izzitelecom",
)

MOBILE_KEYWORDS = (
    "wireless", "mobile", "cellular", "mobility", "t-mobile",
    "verizon wireless", "att mobility", "vodafone", "airtel",
    "jio", "reliance jio", "docomo", "kddi", "telstra",
    "optus", "movistar", "o2 ", "ee limited", "three ", "bouygues",
    "wind tre", "megafon", "beeline", "tele2", "cricket wireless", "mint mobile",
)

HOSTING_WORD_RE = re.compile(r"\b(?:cloud|cdn|colo|dedi|server|servers|hosting|vps|datacenter)\b", re.I)
PTR_RESIDENTIAL_RE = re.compile(
    r"(?:^|[.\-_])(?:dyn|dynamic|pool|cpe|pppoe|hsd\d*|broadband|cable|fiber|ftth|adsl|vdsl|dsl|dhcp|home|cust|customer|client|res|subscriber)(?:[.\-_\d]|$)",
    re.I,
)
PTR_HOSTING_RE = re.compile(
    r"(?:^|[.\-_])(?:vps|srv|server|static|dedi|dedicated|host|node|cloud|compute|ec2|droplet|linode|vultr|hetzner|ovh|contabo|digitalocean|colocation|kimsufi|mail|mx|ns\d*)(?:[.\-_\d]|$)",
    re.I,
)

_mmdb_lock_loop: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()
_reader_lock = threading.RLock()
_country_reader: Optional[maxminddb.Reader] = None
_asn_reader: Optional[maxminddb.Reader] = None
_toxic_starts: list[int] = []
_toxic_ends: list[int] = []
_cloud_starts: list[int] = []
_cloud_ends: list[int] = []
_tor_exits: set[str] = set()


def _atomic_write_bytes(path: Path, data: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def _atomic_write_text(path: Path, text: str):
    _atomic_write_bytes(path, text.encode("utf-8"))


def _safe_gunzip(data: bytes, max_bytes: int = MAX_GUNZIP_BYTES) -> bytes:
    with gzip.GzipFile(fileobj=io.BytesIO(data), mode="rb") as gz:
        out = gz.read(max_bytes + 1)
    if len(out) > max_bytes:
        raise ValueError("decompressed MMDB exceeded safety limit")
    return out


def _compile_cidr_intervals(lines: list[str]) -> tuple[list[int], list[int]]:
    intervals = []
    for raw in lines:
        line = raw.split("#", 1)[0].split(";", 1)[0].strip()
        if not line or "/" not in line:
            continue
        try:
            net = ipaddress.IPv4Network(line, strict=False)
            intervals.append((int(net.network_address), int(net.broadcast_address)))
        except Exception:
            continue
    if not intervals:
        return [], []
    intervals.sort()
    merged = [intervals[0]]
    for start, end in intervals[1:]:
        ps, pe = merged[-1]
        if start <= pe + 1:
            merged[-1] = (ps, max(pe, end))
        else:
            merged.append((start, end))
    return [s for s, _ in merged], [e for _, e in merged]


def _in_intervals(ip: str, starts: list[int], ends: list[int]) -> bool:
    if not starts:
        return False
    try:
        val = int(ipaddress.IPv4Address(ip))
        idx = bisect.bisect_right(starts, val) - 1
        return idx >= 0 and val <= ends[idx]
    except Exception:
        return False


def _load_lists_sync():
    global _toxic_starts, _toxic_ends, _cloud_starts, _cloud_ends, _tor_exits
    if not _toxic_starts and BLOCKLIST_FILE.exists():
        try:
            _toxic_starts, _toxic_ends = _compile_cidr_intervals(BLOCKLIST_FILE.read_text("utf-8", "ignore").splitlines())
        except Exception:
            pass
    if not _cloud_starts and CLOUD_CIDRS_FILE.exists():
        try:
            _cloud_starts, _cloud_ends = _compile_cidr_intervals(CLOUD_CIDRS_FILE.read_text("utf-8", "ignore").splitlines())
        except Exception:
            pass
    if not _tor_exits and TOR_EXITS_FILE.exists():
        try:
            _tor_exits = {ln.strip() for ln in TOR_EXITS_FILE.read_text("utf-8", "ignore").splitlines() if ln.strip() and not ln.startswith("#")}
        except Exception:
            pass


def _is_toxic_ip(ip: str) -> bool:
    return (ip in _tor_exits) or _in_intervals(ip, _toxic_starts, _toxic_ends)


def _is_cloud_ip(ip: str) -> bool:
    return _in_intervals(ip, _cloud_starts, _cloud_ends)


def _is_stale(path: Path, min_size: int, max_age_s: float) -> bool:
    if not path.exists():
        return True
    try:
        st = path.stat()
        return st.st_size < min_size or (time.time() - st.st_mtime) > max_age_s
    except OSError:
        return True


def _get_mmdb_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lock = _mmdb_lock_loop.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _mmdb_lock_loop[loop] = lock
    return lock


def _open_readers_if_present():
    global _country_reader, _asn_reader
    _load_lists_sync()
    with _reader_lock:
        try:
            if COUNTRY_MMDB.exists() and _country_reader is None:
                _country_reader = maxminddb.open_database(str(COUNTRY_MMDB), mode=maxminddb.MODE_MMAP)
        except Exception:
            _country_reader = None
        try:
            if ASN_MMDB.exists() and _asn_reader is None:
                _asn_reader = maxminddb.open_database(str(ASN_MMDB), mode=maxminddb.MODE_MMAP)
        except Exception:
            _asn_reader = None


async def ensure_mmdb_readers(force_refresh: bool = False) -> tuple[Optional[maxminddb.Reader], Optional[maxminddb.Reader]]:
    global _country_reader, _asn_reader, _toxic_starts, _toxic_ends, _cloud_starts, _cloud_ends, _tor_exits

    def _check_needs():
        return (
            force_refresh or any(_is_stale(p, 100_000, MMDB_MAX_AGE_SECONDS) for p in MMDB_SOURCES),
            force_refresh or _is_stale(BLOCKLIST_FILE, 10_000, LIST_MAX_AGE_SECONDS),
            force_refresh or _is_stale(CLOUD_CIDRS_FILE, 5_000, LIST_MAX_AGE_SECONDS),
            force_refresh or _is_stale(TOR_EXITS_FILE, 1_000, LIST_MAX_AGE_SECONDS),
        )

    need_mmdb, need_toxic, need_cloud, need_tor = _check_needs()
    with _reader_lock:
        readers_ready = (_country_reader is not None and _asn_reader is not None)
    if not (need_mmdb or need_toxic or need_cloud or need_tor) and readers_ready:
        return _country_reader, _asn_reader

    async with _get_mmdb_lock():
        # Re-check staleness inside the lock to prevent duplicate concurrent downloads
        need_mmdb, need_toxic, need_cloud, need_tor = _check_needs()
        GEOIP_DIR.mkdir(parents=True, exist_ok=True)
        if need_mmdb or need_toxic or need_cloud or need_tor:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30.0)) as session:
                if need_mmdb:
                    for target_path, urls in MMDB_SOURCES.items():
                        if not force_refresh and not _is_stale(target_path, 100_000, MMDB_MAX_AGE_SECONDS):
                            continue
                        for url in urls:
                            try:
                                async with session.get(url) as resp:
                                    if resp.status == 200:
                                        raw = await resp.read()
                                        if url.endswith(".gz"):
                                            raw = await asyncio.to_thread(_safe_gunzip, raw)
                                        if len(raw) > 100_000:
                                            # Windows cannot replace an open mmap'd file; close before os.replace() there.
                                            if sys.platform == "win32":
                                                with _reader_lock:
                                                    if target_path == COUNTRY_MMDB:
                                                        old, _country_reader = _country_reader, None
                                                    elif target_path == ASN_MMDB:
                                                        old, _asn_reader = _asn_reader, None
                                                    else:
                                                        old = None
                                                    if old is not None:
                                                        try:
                                                            old.close()
                                                        except Exception:
                                                            pass
                                                    _atomic_write_bytes(target_path, raw)
                                            else:
                                                await asyncio.to_thread(_atomic_write_bytes, target_path, raw)
                                                with _reader_lock:
                                                    if target_path == COUNTRY_MMDB:
                                                        old, _country_reader = _country_reader, None
                                                    elif target_path == ASN_MMDB:
                                                        old, _asn_reader = _asn_reader, None
                                                    else:
                                                        old = None
                                                    if old is not None:
                                                        try:
                                                            old.close()
                                                        except Exception:
                                                            pass
                                            break
                            except Exception:
                                continue
                if need_toxic:
                    collected = []
                    for burl in BLOCKLIST_URLS:
                        try:
                            async with session.get(burl) as resp:
                                if resp.status == 200:
                                    collected.append(await resp.text(errors="ignore"))
                        except Exception:
                            continue
                    if collected:
                        await asyncio.to_thread(_atomic_write_text, BLOCKLIST_FILE, "\n".join(collected))
                        _toxic_starts, _toxic_ends = [], []
                if need_cloud:
                    cloud_lines = await _fetch_cloud_cidrs(session)
                    if cloud_lines:
                        await asyncio.to_thread(_atomic_write_text, CLOUD_CIDRS_FILE, "\n".join(cloud_lines))
                        _cloud_starts, _cloud_ends = [], []
                if need_tor:
                    try:
                        async with session.get(TOR_EXIT_URL) as resp:
                            if resp.status == 200:
                                text = await resp.text(errors="ignore")
                                if len(text) > 1000:
                                    await asyncio.to_thread(_atomic_write_text, TOR_EXITS_FILE, text)
                                    _tor_exits = set()
                    except Exception:
                        pass
        _open_readers_if_present()
    with _reader_lock:
        return _country_reader, _asn_reader


async def _fetch_cloud_cidrs(session: aiohttp.ClientSession) -> list[str]:
    out: list[str] = []
    try:
        async with session.get(CF_RANGES_URL) as r:
            if r.status == 200:
                out.extend((await r.text(errors="ignore")).splitlines())
    except Exception:
        pass
    for url, key in ((AWS_RANGES_URL, "ip_prefix"), (GCP_RANGES_URL, "ipv4Prefix")):
        try:
            async with session.get(url) as r:
                if r.status == 200:
                    data = json.loads(await r.text(errors="ignore"))
                    out.extend(p[key] for p in data.get("prefixes", []) if p.get(key))
        except Exception:
            pass
    return out


def lookup_geo_fields_locked(ip: str) -> tuple[str, str, int]:
    """Thread-safe MMDB read holding _reader_lock so concurrent refreshes can never close mid-lookup."""
    country, org, asn_num = "XX", "", 0
    if not ip:
        return country, org, asn_num
    with _reader_lock:
        if _country_reader is None and _asn_reader is None:
            _open_readers_if_present()
        if _country_reader is not None:
            try:
                c_rec = _country_reader.get(ip)
                if isinstance(c_rec, dict):
                    country = ((c_rec.get("country") or {}).get("iso_code") or (c_rec.get("registered_country") or {}).get("iso_code") or "XX").upper()
            except Exception:
                pass
        if _asn_reader is not None:
            try:
                a_rec = _asn_reader.get(ip)
                if isinstance(a_rec, dict):
                    org = str(a_rec.get("autonomous_system_organization") or "")
                    asn_num = int(a_rec.get("autonomous_system_number") or 0)
            except Exception:
                pass
    return country, org, asn_num


def lookup_country_code_sync(ip: str) -> str:
    return lookup_geo_fields_locked(ip)[0]
