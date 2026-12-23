"""URL normalization, IP validation, speed tiers, and proxy label classification."""

import ipaddress
import re
from typing import Optional

from checker_pkg.lists import _is_toxic_ip


def normalize_proxy_url(proxy: str) -> str:
    if not proxy:
        return ""
    p = proxy.strip()
    return p if "://" in p else "http://" + p


def _connector_url(proxy: str) -> str:
    """python_socks / aiohttp_socks accept http/socks4/socks5 schemes (not https)."""
    p = normalize_proxy_url(proxy)
    return ("http://" + p[8:]) if p.lower().startswith("https://") else p


def proxy_proto(proxy: str) -> str:
    p = normalize_proxy_url(proxy)
    scheme = p.split("://", 1)[0].lower() if "://" in p else "http"
    return scheme if scheme in ("http", "https", "socks4", "socks5") else "http"


def _ip_of(proxy: str) -> Optional[str]:
    """Extracts the proxy host IP AFTER stripping any user:pass@ credentials."""
    if not proxy:
        return None
    hostpart = proxy.split("://", 1)[-1].rsplit("@", 1)[-1]
    m = re.search(r"(\d+\.\d+\.\d+\.\d+)", hostpart)
    return m.group(1) if m else None


def _valid_ip_str(text: str) -> Optional[str]:
    val = (text or "").strip()
    if not val or len(val) > 45:
        return None
    try:
        return str(ipaddress.ip_address(val))
    except ValueError:
        return None


def _parse_cf_trace(text: str) -> Optional[str]:
    for line in text.splitlines():
        if line.startswith("ip="):
            return _valid_ip_str(line[3:])
    return None


def _capacity_from_ms(ms: float) -> str:
    if ms <= 0:
        return "DEAD"
    if ms < 1200:
        return "HIGH"
    if ms < 3500:
        return "MEDIUM"
    return "LOW"


def _label_from(anon: str, ip_info: dict, cap: str, https_ok: bool) -> str:
    if anon == "transparent":
        return "TRANSPARENT"
    if ip_info["score"] < 35:
        return "TOXIC"

    ip_type = ip_info["type"]
    clean_score = (not ip_info.get("is_proxy")) and ip_info["score"] >= 80

    if anon == "elite" and https_ok and ip_type == "residential" and clean_score and cap in ("HIGH", "MEDIUM"):
        return "ELITE-RESIDENTIAL"
    if anon == "elite" and https_ok and ip_type == "mobile" and clean_score and cap in ("HIGH", "MEDIUM"):
        return "ELITE-MOBILE"
    if ip_type == "mobile":
        return "ANON-MOBILE" if anon in ("elite", "anonymous", "http-only") else "LOW-LIVE"
    if ip_type == "residential":
        return "ANON-RESIDENTIAL" if anon in ("elite", "anonymous", "http-only") else "LOW-LIVE"
    if ip_type == "unverified":
        return "ISP-UNVERIFIED" if anon in ("elite", "anonymous", "http-only") else "LOW-LIVE"
    if anon == "elite" and https_ok and ip_type == "datacenter":
        return "ELITE-DATACENTER"
    if ip_type == "datacenter" and anon in ("elite", "anonymous", "http-only"):
        return "ANON-DATACENTER"
    return "LOW-LIVE"


def _effective_proto(proxy: str, https_ok: bool) -> str:
    p = proxy_proto(proxy)
    if p in ("socks4", "socks5"):
        return p
    return "https" if https_ok else "http"


def _build_dead_result(p: str) -> dict:
    return {
        "proxy": p, "label": "DEAD", "anonymity": "unknown", "ip_type": "unknown",
        "ip_country": "XX", "ip_grade": "C", "ip_score": -1, "bot_risk": "LOW",
        "capacity": "DEAD", "latency_ms": 0.0, "https_ok": False,
        "asn_org": "", "ptr_hint": "", "proto": proxy_proto(p),
    }


def _finalize_result(p: str, anon: str, ms: float, ip: str, https_ok: bool, ip_map: dict[str, dict]) -> dict:
    entry_ip = _ip_of(p) or ""
    ip_info = dict(ip_map.get(ip, {
        "score": 40, "grade": "C", "type": "unknown", "country": "XX",
        "is_dc": False, "is_proxy": False, "is_mobile": False, "org": "", "ptr_hint": "",
    }))
    if entry_ip and _is_toxic_ip(entry_ip):
        ip_info["score"] = min(ip_info["score"], 10)
        ip_info["grade"] = "D"

    cap = _capacity_from_ms(ms)
    return {
        "proxy": p,
        "label": _label_from(anon, ip_info, cap, https_ok),
        "anonymity": anon,
        "ip_type": ip_info["type"],
        "ip_country": ip_info["country"],
        "ip_grade": ip_info["grade"],
        "ip_score": ip_info["score"],
        "bot_risk": "LOW" if (ip_info["type"] in ("residential", "mobile") and anon == "elite" and https_ok) else "MEDIUM",
        "capacity": cap,
        "latency_ms": round(ms, 1),
        "https_ok": bool(https_ok),
        "asn_org": str(ip_info.get("org") or ""),
        "ptr_hint": str(ip_info.get("ptr_hint") or ""),
        "proto": _effective_proto(p, https_ok),
    }
