"""Pure proxy text extractors (JSON, NDJSON, HTML, Base64, CSV, TXT, auth URLs). Zero I/O."""

import base64
import binascii
import csv
import html
import io
import ipaddress
import json
import re
from urllib.parse import quote

VALID_PROTOS = ("http", "https", "socks4", "socks5")
_CGNAT_NET = ipaddress.IPv4Network("100.64.0.0/10")

IPV4_PORT_RE = re.compile(r"(?:(?P<scheme>https?|socks[45])://)?(?P<ip>\d{1,3}(?:\.\d{1,3}){3}):(?P<port>\d{1,5})", re.I)
IPV6_PORT_RE = re.compile(r"(?:(?P<scheme>https?|socks[45])://)?\[(?P<ip>[0-9a-fA-F:]+)\]:(?P<port>\d{1,5})", re.I)
USERPASS_AT_RE = re.compile(
    r"(?:(?P<scheme>https?|socks[45])://)?(?P<user>[^:@\s/<>\"']+):(?P<pwd>[^@\s/<>\"']+)@"
    r"(?P<host>\d{1,3}(?:\.\d{1,3}){3}):(?P<port>\d{1,5})",
    re.I,
)
HOSTPORT_USERPASS_RE = re.compile(
    r"(?:(?P<scheme>https?|socks[45])://)?(?P<ip>\d{1,3}(?:\.\d{1,3}){3}):(?P<port>\d{1,5}):(?P<user>[^:\s<>\"']+):(?P<pwd>[^:\s<>\"']+)",
    re.I,
)
SEP_IP_PORT_RE = re.compile(
    r"(?:(?P<scheme>https?|socks[45])://)?(?P<ip>\d{1,3}(?:\.\d{1,3}){3})[\s|,;]+(?P<port>\d{2,5})\b",
    re.I,
)
AUTH_PROXY_RE = re.compile(
    r"(?:(?P<scheme>https?|socks[45])://)?(?P<user>[A-Za-z0-9._~-]+):(?P<pwd>[A-Za-z0-9._~-]+)@(?P<ip>\d{1,3}(?:\.\d{1,3}){3}):(?P<port>\d{2,5})\b",
    re.I,
)
COLON4_PROXY_RE = re.compile(
    r"(?:(?P<scheme>https?|socks[45])://)?(?P<ip>\d{1,3}(?:\.\d{1,3}){3}):(?P<port>\d{2,5}):(?P<user>[A-Za-z0-9._~-]+):(?P<pwd>[A-Za-z0-9._~-]+)\b",
    re.I,
)
HTML_SCRIPT_STYLE_RE = re.compile(r"<(script|style)[^>]*>.*?</\1>", re.I | re.S)
HTML_TAG_RE = re.compile(r"<[^>]+>")


def flag_emoji(code: str) -> str:
    if not code or len(code) != 2 or not code.isalpha():
        return "🌍"
    return chr(ord(code[0].upper()) + 127397) + chr(ord(code[1].upper()) + 127397)


def normalize_proto(proto: str | None, fallback: str = "http") -> str:
    p = (proto or "").strip().lower()
    if "socks5" in p:
        return "socks5"
    if "socks4" in p:
        return "socks4"
    if "https" in p:
        return "https"
    if "http" in p:
        return "http"
    return fallback if fallback in VALID_PROTOS else "http"


def _valid_ipv4(ip: str) -> bool:
    try:
        addr = ipaddress.IPv4Address(ip)
    except ValueError:
        return False
    if addr in _CGNAT_NET:
        return False
    return not (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_reserved
        or addr.is_multicast
        or addr.is_unspecified
    )


def _valid_port(port: str) -> bool:
    return port.isdigit() and 0 < int(port) <= 65535


def _build_url(ip: str, port: str, proto: str, user: str | None = None, pwd: str | None = None) -> str:
    proto = normalize_proto(proto)
    if user and pwd:
        return f"{proto}://{quote(user, safe='')}:{quote(pwd, safe='')}@{ip}:{port}"
    return f"{proto}://{ip}:{port}"


def _is_fake_auth_creds(user: str, pwd: str) -> bool:
    """Rejects comment prefixes (# / %23) and latency tags (e.g. 184ms) mistakenly parsed as user:pass."""
    u = (user or "").strip()
    p = (pwd or "").strip().lower()
    if not u or not p:
        return True
    if u.startswith(("%", "#")) or "%23" in u.lower():
        return True
    if p.endswith("ms") and p[:-2].replace(".", "", 1).isdigit():
        return True
    return False


def _extract_regex_matches(text: str, default_proto: str = "http") -> list[str]:
    out, seen = [], set()

    def add(u: str):
        if u and u not in seen:
            seen.add(u)
            out.append(u)

    for m in USERPASS_AT_RE.finditer(text):
        host, port = m.group("host"), m.group("port")
        if _valid_ipv4(host) and _valid_port(port):
            proto = normalize_proto(m.group("scheme"), default_proto)
            user, pwd = m.group("user"), m.group("pwd")
            if _is_fake_auth_creds(user, pwd):
                add(_build_url(host, port, proto))
            else:
                add(_build_url(host, port, proto, user, pwd))

    for m in HOSTPORT_USERPASS_RE.finditer(text):
        ip, port = m.group("ip"), m.group("port")
        if _valid_ipv4(ip) and _valid_port(port):
            proto = normalize_proto(m.group("scheme"), default_proto)
            user, pwd = m.group("user"), m.group("pwd")
            if _is_fake_auth_creds(user, pwd):
                add(_build_url(ip, port, proto))
            else:
                add(_build_url(ip, port, proto, user, pwd))

    for m in IPV6_PORT_RE.finditer(text):
        ip, port = m.group("ip"), m.group("port")
        if _valid_port(port) and ":" in ip:
            add(_build_url(f"[{ip}]", port, normalize_proto(m.group("scheme"), default_proto)))

    for m in IPV4_PORT_RE.finditer(text):
        ip, port = m.group("ip"), m.group("port")
        if _valid_ipv4(ip) and _valid_port(port):
            add(_build_url(ip, port, normalize_proto(m.group("scheme"), default_proto)))

    return out


def _try_json(text: str, default_proto: str) -> list[str]:
    try:
        data = json.loads(text)
    except Exception:
        items = []
        for line in text.splitlines():
            line = line.strip()
            if line.startswith("{") and line.endswith("}"):
                try:
                    items.append(json.loads(line))
                except Exception:
                    pass
        if not items:
            return []
        data = items

    IP_KEYS = ("ip", "ipaddress", "ip_address", "host", "addr", "address", "server", "proxy_ip")
    PORT_KEYS = ("port", "proxyport", "proxy_port", "server_port")
    PROTO_KEYS = ("protocols", "protocol", "type", "proto", "scheme", "proxy_type")
    STR_KEYS = ("proxy", "proxy_url", "url", "endpoint", "uri", "socks5", "http")
    out, seen = [], set()

    def _add(ip_val, port_val, proto_val=None):
        ip_s, port_s = str(ip_val or "").strip(), str(port_val or "").strip()
        if not (_valid_ipv4(ip_s) and _valid_port(port_s)):
            return
        protos = proto_val if isinstance(proto_val, list) else [proto_val]
        for pv in (protos or [None]):
            u = _build_url(ip_s, port_s, normalize_proto(str(pv) if pv else None, default_proto))
            if u not in seen:
                seen.add(u)
                out.append(u)

    def _walk(node):
        if isinstance(node, list):
            for item in node:
                _walk(item)
        elif isinstance(node, dict):
            low = {str(k).lower(): v for k, v in node.items()}
            ip_v = next((low[k] for k in IP_KEYS if k in low and low[k]), None)
            port_v = next((low[k] for k in PORT_KEYS if k in low and low[k]), None)
            proto_v = next((low[k] for k in PROTO_KEYS if k in low and low[k]), None)
            if ip_v and port_v:
                _add(ip_v, port_v, proto_v)
            for sk in STR_KEYS:
                val = low.get(sk)
                if isinstance(val, str) and ":" in val:
                    for m in _extract_regex_matches(val, default_proto):
                        if m not in seen:
                            seen.add(m)
                            out.append(m)
            for v in node.values():
                if isinstance(v, (dict, list)):
                    _walk(v)
        elif isinstance(node, str) and ":" in node:
            for m in _extract_regex_matches(node, default_proto):
                if m not in seen:
                    seen.add(m)
                    out.append(m)

    _walk(data)
    return out


def _try_html(text: str, default_proto: str = "http") -> list[str]:
    lower_head = text[:500].lower()
    if not any(tag in lower_head for tag in ("<html", "<table", "<td", "<div")):
        return []
    cleaned = html.unescape(HTML_SCRIPT_STYLE_RE.sub(" ", text))
    out, seen = [], set()

    def add(u: str):
        if u and u not in seen:
            seen.add(u)
            out.append(u)

    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", cleaned, flags=re.I | re.S):
        cells = [HTML_TAG_RE.sub("", td).strip() for td in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", tr, flags=re.I | re.S)]
        cells = [c for c in cells if c]
        if not cells:
            continue
        row_proto = next((c.lower() for c in cells if c.lower() in VALID_PROTOS), default_proto)
        for i in range(len(cells) - 1):
            if _valid_ipv4(cells[i]) and _valid_port(cells[i + 1]):
                add(_build_url(cells[i], cells[i + 1], row_proto))
                break

    for u in _extract_regex_matches(HTML_TAG_RE.sub(" ", cleaned), default_proto):
        add(u)
    return out


def _try_base64(text: str, default_proto: str = "http") -> list[str]:
    stripped = text.strip()
    if len(stripped) < 12 or not re.match(r"^[A-Za-z0-9+/=\s]+$", stripped[:200]):
        return []
    try:
        decoded = base64.b64decode(stripped, validate=False).decode("utf-8", errors="ignore")
        if decoded and any(ch.isdigit() for ch in decoded):
            return extract_proxies_from_text(decoded, default_proto, _allow_b64=False)
    except (binascii.Error, ValueError):
        pass
    return []


def _try_csv(text: str, default_proto: str) -> list[str]:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if len(lines) < 2:
        return []
    sep = "\t" if "\t" in lines[0] else (";" if ";" in lines[0] else ",")
    if sep not in lines[0]:
        return []
    rows = list(csv.reader(io.StringIO("\n".join(lines)), delimiter=sep))
    if not rows:
        return []

    header = [c.strip().lower() for c in rows[0]]
    ip_idx = next((i for i, h in enumerate(header) if h in ("ip", "host", "address", "ip_address", "proxy_ip")), None)
    port_idx = next((i for i, h in enumerate(header) if h in ("port", "proxy_port", "server_port")), None)
    proto_idx = next((i for i, h in enumerate(header) if h in ("proto", "protocol", "protocols", "type", "scheme")), None)
    start_row = 1 if (ip_idx is not None and port_idx is not None) else 0

    out, seen = [], set()
    for parts in rows[start_row:]:
        parts = [c.strip().strip('"').strip("'") for c in parts]
        if len(parts) < 2:
            continue
        ip_cand = port_cand = proto_cand = None
        if ip_idx is not None and port_idx is not None and max(ip_idx, port_idx) < len(parts):
            if _valid_ipv4(parts[ip_idx]) and _valid_port(parts[port_idx]):
                ip_cand, port_cand = parts[ip_idx], parts[port_idx]
            if proto_idx is not None and proto_idx < len(parts):
                proto_cand = parts[proto_idx]
        else:
            for i in range(len(parts) - 1):
                if _valid_ipv4(parts[i]) and _valid_port(parts[i + 1]):
                    ip_cand, port_cand = parts[i], parts[i + 1]
                    break
            proto_cand = next((p for p in parts if p.lower() in VALID_PROTOS), None)
        if ip_cand and port_cand:
            u = _build_url(ip_cand, port_cand, normalize_proto(proto_cand, default_proto))
            if u not in seen:
                seen.add(u)
                out.append(u)
    return out


def extract_auth_proxies(text: str, default_proto: str = "http") -> list[str]:
    if not text:
        return []
    out, seen = [], set()
    for rx in (AUTH_PROXY_RE, COLON4_PROXY_RE):
        for m in rx.finditer(text):
            ip, port = m.group("ip"), m.group("port")
            user, pwd = m.group("user"), m.group("pwd")
            if not (_valid_ipv4(ip) and _valid_port(port)):
                continue
            if _is_fake_auth_creds(user, pwd):
                continue
            u = _build_url(ip, port, normalize_proto(m.group("scheme"), default_proto), user, pwd)
            if u not in seen:
                seen.add(u)
                out.append(u)
    return out


def extract_proxies_from_text(text: str, default_proto: str = "http", _allow_b64: bool = True) -> list[str]:
    if not text or not isinstance(text, str):
        return []
    stripped = text.lstrip("\ufeff\r\n\t ")
    if not stripped:
        return []

    if stripped.startswith(("{", "[")):
        res = _try_json(stripped, default_proto)
        if res:
            return res

    if r'\"' in stripped or r"\/" in stripped:
        unescaped = stripped.replace(r'\"', '"').replace(r"\/", "/")
        if unescaped.startswith(("{", "[")):
            res = _try_json(unescaped, default_proto)
            if res:
                return res
        stripped = unescaped

    if stripped.startswith("<") or "<td" in stripped[:2000].lower():
        res = _try_html(stripped, default_proto)
        if res:
            return res

    if _allow_b64:
        res = _try_base64(stripped, default_proto)
        if res:
            return res

    res = _try_csv(stripped, default_proto)
    if res:
        return res

    auth_found = extract_auth_proxies(stripped, default_proto)
    masked = COLON4_PROXY_RE.sub(" ", AUTH_PROXY_RE.sub(" ", stripped))
    res = _extract_regex_matches(masked, default_proto)
    if auth_found:
        res = list(dict.fromkeys(res + auth_found))
    if res:
        return res

    out, seen = [], set()
    for m in SEP_IP_PORT_RE.finditer(stripped):
        ip, port = m.group("ip"), m.group("port")
        if _valid_ipv4(ip) and _valid_port(port):
            u = _build_url(ip, port, normalize_proto(m.group("scheme"), default_proto))
            if u not in seen:
                seen.add(u)
                out.append(u)
    return out
