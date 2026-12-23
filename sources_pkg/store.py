"""Source catalog persistence, SSRF DNS resolver, and health/cooldown metadata."""

import asyncio
import ipaddress
import os
import re
import socket
import threading
from pathlib import Path
from urllib.parse import urlparse

from aiohttp.abc import AbstractResolver
import orjson

from sources_pkg.parser import VALID_PROTOS, normalize_proto

DATA_DIR = Path("data")
SOURCES_FILE = DATA_DIR / "sources.json"
DEFAULT_SOURCES_FILE = Path(__file__).resolve().parent / "default_sources.json"


def _load_defaults() -> tuple[dict[str, str], dict[str, str]]:
    raw = orjson.loads(DEFAULT_SOURCES_FILE.read_bytes())
    return {k: str(v["url"]) for k, v in raw.items()}, {k: str(v.get("proto") or "http") for k, v in raw.items()}


DEFAULT_SOURCES, DEFAULT_SOURCE_PROTOCOL = _load_defaults()

SOURCE_HEALTH: dict[str, bool] = {}
SOURCE_LAST_ERROR: dict[str, str] = {}
SOURCE_ATTEMPTS: dict[str, int] = {}
SOURCE_PROTOCOL: dict[str, str] = dict(DEFAULT_SOURCE_PROTOCOL)
SOURCE_ETAG: dict[tuple[str, str], str] = {}
SOURCE_MODIFIED: dict[tuple[str, str], str] = {}
SOURCE_NEXT_TRY: dict[str, float] = {}
SOURCE_FAIL_COUNT: dict[str, int] = {}
SOURCE_LAST_COUNT: dict[str, int] = {}
_sources_lock = threading.RLock()
_sources_mtime: float = 0.0


_CGNAT_NET = ipaddress.IPv4Network("100.64.0.0/10")


def _is_forbidden_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    # Unwrap IPv4-mapped IPv6 (e.g. ::ffff:100.64.0.1) so CGNAT/private rules always apply
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        ip_obj = ip_obj.ipv4_mapped
    if isinstance(ip_obj, ipaddress.IPv4Address) and ip_obj in _CGNAT_NET:
        return True
    return (
        ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local
        or ip_obj.is_reserved or ip_obj.is_multicast or ip_obj.is_unspecified
    )


def _infer_proto_from_url(url: str) -> str:
    u = (url or "").lower()
    if "socks5" in u:
        return "socks5"
    if "socks4" in u:
        return "socks4"
    return "https" if "https" in u else "http"


class SafeDNSResolver(AbstractResolver):
    """Pins pre-validated public IPs into aiohttp to eliminate DNS rebinding TOCTOU."""

    async def resolve(self, host: str, port: int = 0, family: int = socket.AF_INET) -> list[dict]:
        clean = (host or "").strip().lower().rstrip(".")
        if not clean or clean in ("localhost", "0.0.0.0", "metadata.google.internal") or clean.endswith((".local", ".internal")):
            raise OSError(f"SSRF blocked host: {host}")
        try:
            ip_obj = ipaddress.ip_address(clean)
            if _is_forbidden_ip(ip_obj):
                raise OSError(f"SSRF blocked IP: {clean}")
            return [{"hostname": host, "host": str(ip_obj), "port": port, "family": socket.AF_INET6 if ip_obj.version == 6 else socket.AF_INET, "proto": socket.IPPROTO_TCP, "flags": socket.AI_NUMERICHOST}]
        except ValueError:
            pass
        infos = await asyncio.get_running_loop().getaddrinfo(clean, port, family=family, type=socket.SOCK_STREAM)
        if not infos:
            raise OSError(f"DNS returned no records for {host}")
        out = []
        for fam, _t, proto, _c, sockaddr in infos:
            if _is_forbidden_ip(ipaddress.ip_address(sockaddr[0])):
                raise OSError(f"SSRF blocked resolved IP {sockaddr[0]} for {host}")
            out.append({"hostname": host, "host": sockaddr[0], "port": port, "family": fam, "proto": proto, "flags": socket.AI_NUMERICHOST})
        return out

    async def close(self):
        pass


def is_safe_public_url(url: str, resolve_dns: bool = True) -> bool:
    try:
        parsed = urlparse((url or "").strip())
        if parsed.scheme not in ("http", "https") or parsed.username or parsed.password:
            return False
        host = (parsed.hostname or "").strip().lower()
        if not host or host in ("localhost", "0.0.0.0", "metadata.google.internal") or host.endswith((".local", ".internal")):
            return False
        try:
            return not _is_forbidden_ip(ipaddress.ip_address(host))
        except ValueError:
            pass
        if resolve_dns:
            try:
                infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
                return bool(infos) and all(not _is_forbidden_ip(ipaddress.ip_address(i[4][0])) for i in infos)
            except socket.gaierror:
                return False
        return True
    except Exception:
        return False


def _parse_sources_payload(raw_data: dict) -> tuple[dict[str, str], dict[str, str]]:
    urls: dict[str, str] = {}
    protos = dict(DEFAULT_SOURCE_PROTOCOL)
    for k, v in raw_data.items():
        name = str(k).strip()
        if not name:
            continue
        if isinstance(v, dict):
            url = str(v.get("url") or "").strip()
            proto = str(v.get("proto") or _infer_proto_from_url(url)).strip().lower()
        else:
            url = str(v).strip()
            proto = protos.get(name) or _infer_proto_from_url(url)
        if url:
            urls[name] = url
            protos[name] = proto if proto in VALID_PROTOS else "http"
    return urls, protos


def load_sources() -> dict[str, str]:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if SOURCES_FILE.exists():
        try:
            data = orjson.loads(SOURCES_FILE.read_bytes())
            if isinstance(data, dict) and data:
                urls, protos = _parse_sources_payload(data)
                if urls:
                    SOURCE_PROTOCOL.clear()
                    SOURCE_PROTOCOL.update(protos)
                    return urls
        except Exception:
            pass
    SOURCE_PROTOCOL.clear()
    SOURCE_PROTOCOL.update(DEFAULT_SOURCE_PROTOCOL)
    return dict(DEFAULT_SOURCES)


def save_sources(sources: dict[str, str]):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    payload = {n: {"url": u, "proto": SOURCE_PROTOCOL.get(n, _infer_proto_from_url(u))} for n, u in sources.items()}
    tmp = SOURCES_FILE.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_bytes(orjson.dumps(payload, option=orjson.OPT_INDENT_2))
    os.replace(tmp, SOURCES_FILE)


SOURCES: dict[str, str] = load_sources()


def _cleanup_source_meta(name: str):
    for d in (SOURCE_PROTOCOL, SOURCE_HEALTH, SOURCE_LAST_ERROR, SOURCE_ATTEMPTS, SOURCE_NEXT_TRY, SOURCE_FAIL_COUNT, SOURCE_LAST_COUNT):
        d.pop(name, None)
    for d in (SOURCE_ETAG, SOURCE_MODIFIED):
        for k in [k for k in d if k[0] == name]:
            d.pop(k, None)


def add_source(name: str, url: str, proto: str | None = None) -> bool:
    name = re.sub(r"[^a-zA-Z0-9_-]", "", name.strip())[:40]
    url = url.strip()
    if not name or not is_safe_public_url(url, resolve_dns=True):
        return False
    with _sources_lock:
        SOURCES[name] = url
        SOURCE_PROTOCOL[name] = normalize_proto(proto, _infer_proto_from_url(url)) if proto else _infer_proto_from_url(url)
        SOURCE_NEXT_TRY.pop(name, None)
        save_sources(SOURCES)
    return True


def add_sources_bulk(raw_text: str) -> tuple[int, int]:
    added = skipped = 0
    text = (raw_text or "").strip()
    if not text:
        return 0, 0
    norm = lambda u: (u or "").strip().rstrip("/").lower()

    # Parse candidates and run blocking DNS SSRF checks OUTSIDE _sources_lock
    parsed_candidates: list[tuple[str | None, str, str | None]] = []
    if text.startswith("{"):
        try:
            data = orjson.loads(text)
            if isinstance(data, dict):
                for k, v in data.items():
                    cn = re.sub(r"[^a-zA-Z0-9_-]", "", str(k).strip())[:40]
                    url = str(v.get("url") if isinstance(v, dict) else v).strip()
                    pr = str(v.get("proto") if isinstance(v, dict) else _infer_proto_from_url(url)).lower()
                    parsed_candidates.append((cn, url, pr if pr in VALID_PROTOS else "http"))
        except Exception:
            parsed_candidates = []

    if not parsed_candidates and not text.startswith("{"):
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split(None, 1)
            if len(parts) == 2 and parts[1].startswith("http"):
                cn = re.sub(r"[^a-zA-Z0-9_-]", "", parts[0])[:40]
                url = parts[1].strip()
                parsed_candidates.append((cn, url, _infer_proto_from_url(url)))
            elif parts[0].startswith("http"):
                url = parts[0].strip()
                parsed_candidates.append((None, url, _infer_proto_from_url(url)))
            else:
                skipped += 1

    # Snapshot existing URLs briefly, then do DNS validation lock-free
    with _sources_lock:
        existing_snap = {norm(u) for u in SOURCES.values()}

    validated: list[tuple[str | None, str, str]] = []
    seen_batch: set[str] = set()
    for cn, url, pr in parsed_candidates:
        nu = norm(url)
        if not url or nu in existing_snap or nu in seen_batch or (cn is not None and not cn):
            skipped += 1
            continue
        if is_safe_public_url(url, resolve_dns=True):
            seen_batch.add(nu)
            validated.append((cn, url, pr or "http"))
        else:
            skipped += 1

    if not validated:
        return 0, skipped

    with _sources_lock:
        existing = {norm(u) for u in SOURCES.values()}
        for cn, url, pr in validated:
            nu = norm(url)
            if nu in existing:
                skipped += 1
                continue
            if cn is None:
                p = urlparse(url)
                base = re.sub(r"[^a-zA-Z0-9]+", "-", f"{p.netloc}{p.path}").strip("-")[:32] or f"src-{len(SOURCES) + added + 1}"
                name, idx = base, 2
                while name in SOURCES:
                    name, idx = f"{base[:35]}-{idx}", idx + 1
                cn = re.sub(r"[^a-zA-Z0-9_-]", "", name)[:40]
            SOURCES[cn] = url
            SOURCE_PROTOCOL[cn] = pr
            SOURCE_NEXT_TRY.pop(cn, None)
            existing.add(nu)
            added += 1
        if added:
            save_sources(SOURCES)
    return added, skipped


def remove_source(name: str) -> bool:
    with _sources_lock:
        if name in SOURCES:
            del SOURCES[name]
            _cleanup_source_meta(name)
            save_sources(SOURCES)
            return True
    return False


def reload_sources() -> dict[str, str]:
    global _sources_mtime
    with _sources_lock:
        fresh = load_sources()
        SOURCES.clear(); SOURCES.update(fresh)
        try:
            _sources_mtime = SOURCES_FILE.stat().st_mtime if SOURCES_FILE.exists() else 0.0
        except OSError:
            _sources_mtime = 0.0
        return SOURCES


def reload_sources_if_changed() -> bool:
    try:
        cur = SOURCES_FILE.stat().st_mtime if SOURCES_FILE.exists() else 0.0
    except OSError:
        return False
    if cur != _sources_mtime:
        reload_sources()
        return True
    return False


def snapshot_sources() -> tuple[dict[str, str], dict[str, str]]:
    """Thread-safe snapshot of (SOURCES, SOURCE_PROTOCOL) for readers."""
    with _sources_lock:
        return dict(SOURCES), dict(SOURCE_PROTOCOL)
