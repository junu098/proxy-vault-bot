"""Pure-Python two-stage proxy prober (python-socks pre-filter + verified TLS + ECHO_URL)."""

import ssl
import time
from typing import Optional

import aiohttp
from aiohttp_socks import ProxyConnector
from python_socks.async_.asyncio import Proxy as RawProxy

from checker_pkg.classify import _connector_url, _parse_cf_trace, _valid_ip_str, proxy_proto
from config import get_settings

HTTP_PROBE_URL = "http://connectivitycheck.gstatic.com/generate_204"
HTTP_EXIT_IP_URL = "http://checkip.amazonaws.com/"
CF_TRACE_HTTPS = "https://1.1.1.1/cdn-cgi/trace"
PROXY_LEAK_HEADERS = (
    "x-forwarded-for", "via", "forwarded", "client-ip",
    "x-real-ip", "proxy-connection", "x-proxy-id", "x-originating-ip",
)

_CFG = get_settings()
CONNECT_TIMEOUT = _CFG.check_connect_timeout
TOTAL_TIMEOUT = _CFG.check_total_timeout
SOCKS_CONNECT_TIMEOUT = _CFG.socks_connect_timeout
SOCKS_TOTAL_TIMEOUT = _CFG.socks_total_timeout
ECHO_URL = (_CFG.echo_url or "").strip() or None
_SSL_VERIFY_CTX = ssl.create_default_context()

OWN_IP_TTL_SECONDS = 600.0
_own_ip_value = ""
_own_ip_ts = 0.0


async def _get_own_ip() -> str:
    global _own_ip_value, _own_ip_ts
    now = time.monotonic()
    if _own_ip_value and (now - _own_ip_ts) < OWN_IP_TTL_SECONDS:
        return _own_ip_value
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=3.0)) as s:
            async with s.get(CF_TRACE_HTTPS) as r:
                if r.status == 200:
                    ip = _parse_cf_trace(await r.text())
                    if ip:
                        _own_ip_value, _own_ip_ts = ip, now
                        return ip
    except Exception:
        pass
    return _own_ip_value


async def _raw_handshake_ok(proxy: str, is_socks: bool) -> bool:
    try:
        timeout = SOCKS_CONNECT_TIMEOUT if is_socks else CONNECT_TIMEOUT
        raw = RawProxy.from_url(_connector_url(proxy))
        sock = await raw.connect(dest_host="connectivitycheck.gstatic.com", dest_port=80, timeout=timeout)
        sock.close()
        return True
    except Exception:
        return False


async def _probe_echo(session: aiohttp.ClientSession, echo_url: str, public_ip: str) -> Optional[tuple[str, str]]:
    candidates = [echo_url]
    if echo_url.lower().startswith("https://"):
        candidates.append("http://" + echo_url[8:])
    for target in candidates:
        try:
            async with session.get(target, allow_redirects=False) as resp:
                if resp.status != 200:
                    continue
                data = await resp.json(content_type=None)
                exit_ip = _valid_ip_str(str(data.get("ip") or ""))
                if not exit_ip:
                    continue
                if public_ip and exit_ip == public_ip:
                    return "transparent", exit_ip
                hdrs = {str(k).lower(): str(v) for k, v in (data.get("headers") or {}).items()}
                for hk in PROXY_LEAK_HEADERS:
                    hv = hdrs.get(hk, "").strip()
                    if not hv:
                        continue
                    # Cloudflare Workers inject x-real-ip == cf-connecting-ip on every request
                    if hk == "x-real-ip" and hv == exit_ip:
                        continue
                    return ("transparent" if (public_ip and public_ip in hv) else "anonymous"), exit_ip
                return "elite", exit_ip
        except Exception:
            continue
    return None


async def _probe_fast(proxy: str, public_ip: str = "") -> tuple[bool, str, float, str, bool]:
    conn_url = _connector_url(proxy)
    if not conn_url:
        return False, "unknown", 0.0, "", False
    is_socks = proxy_proto(proxy) in ("socks4", "socks5")
    if not await _raw_handshake_ok(conn_url, is_socks):
        return False, "unknown", 0.0, "", False

    timeout = aiohttp.ClientTimeout(
        total=SOCKS_TOTAL_TIMEOUT if is_socks else TOTAL_TIMEOUT,
        connect=SOCKS_CONNECT_TIMEOUT if is_socks else CONNECT_TIMEOUT,
        sock_connect=SOCKS_CONNECT_TIMEOUT if is_socks else CONNECT_TIMEOUT,
    )
    try:
        connector = ProxyConnector.from_url(conn_url, ssl=_SSL_VERIFY_CTX, force_close=True)
    except Exception:
        return False, "unknown", 0.0, "", False

    t0 = time.monotonic()
    try:
        async with aiohttp.ClientSession(connector=connector, timeout=timeout) as session:
            async with session.get(HTTP_PROBE_URL, allow_redirects=False) as resp:
                if resp.status not in (200, 204):
                    return False, "unknown", 0.0, "", False
                lat1 = (time.monotonic() - t0) * 1000.0

            https_ok, exit_ip, lat2 = False, "", lat1
            t1 = time.monotonic()
            try:
                async with session.get(CF_TRACE_HTTPS) as resp2:
                    if resp2.status == 200:
                        parsed_ip = _parse_cf_trace(await resp2.text())
                        if parsed_ip:
                            if public_ip and parsed_ip == public_ip:
                                return True, "transparent", lat1, parsed_ip, False
                            exit_ip, https_ok, lat2 = parsed_ip, True, (time.monotonic() - t1) * 1000.0
            except Exception:
                https_ok = False

            if https_ok:
                return True, "elite", (lat1 + lat2) / 2.0, exit_ip, True

            if ECHO_URL:
                echo_res = await _probe_echo(session, ECHO_URL, public_ip)
                if echo_res:
                    return True, echo_res[0], lat1 * 1.25, echo_res[1], False

            try:
                async with session.get(HTTP_EXIT_IP_URL, allow_redirects=False) as resp3:
                    if resp3.status == 200:
                        parsed_http_ip = _valid_ip_str(await resp3.text())
                        if parsed_http_ip:
                            if public_ip and parsed_http_ip == public_ip:
                                return True, "transparent", lat1, parsed_http_ip, False
                            exit_ip = parsed_http_ip
            except Exception:
                pass

            return True, ("http-only" if exit_ip else "unverified"), lat1 * 1.35, exit_ip, False
    except Exception:
        return False, "unknown", 0.0, "", False
