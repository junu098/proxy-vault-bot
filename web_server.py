import hmac
import re
import time
from pathlib import Path
from typing import Callable

from aiohttp import web

from config import LOG_RING, get_settings

TEMPLATE_PATH = Path("templates") / "index.html"
_START_TIME = time.time()


def _format_uptime(sec: int) -> str:
    if sec < 60:
        return f"{sec}s"
    m, s = divmod(sec, 60)
    if m < 60:
        return f"{m}m {s}s"
    h, m = divmod(m, 60)
    return f"{h}h {m}m"


def _render_index_html(metrics: dict, uptime_sec: int, requires_token: bool) -> str:
    """Whitespace-tolerant template rendering without Jinja/Flask overhead."""
    if not TEMPLATE_PATH.exists():
        return "<h1>Proxy Vault Online</h1>"
    raw = TEMPLATE_PATH.read_text(encoding="utf-8", errors="ignore")
    state_str = str(metrics.get("scraper_state", "starting")).upper()
    replacements = {
        r"\{\{\s*''\s+if\s+running\s+else\s+'offline'\s*\}\}": "",
        r"\{\{\s*'Online'\s+if\s+running\s+else\s+'Restarting…'\s*\}\}": "Online",
        r"\{\{\s*\(snap\.get\('state',\s*'starting'\)\s+if\s+running\s+else\s+'offline'\)\s*\|\s*upper\s*\}\}": state_str,
        r"\{\{\s*uptime_text\s*\}\}": _format_uptime(uptime_sec),
        r"\{\{\s*snap\.get\('clean_proxies',\s*0\)\s*\}\}": str(metrics.get("clean_proxies", 0)),
        r"\{\{\s*snap\.get\('elite_res',\s*0\)\s*\}\}": str(metrics.get("elite_res", 0)),
        r"\{\{\s*snap\.get\('countries',\s*0\)\s*\}\}": str(metrics.get("countries", 0)),
        r"\{\{\s*snap\.get\('hour_scraped',\s*0\)\s*\}\}": str(metrics.get("hour_scraped", 0)),
        r"\{\{\s*snap\.get\('sources_online',\s*0\)\s*\}\}": str(metrics.get("sources_online", 0)),
        r"\{\{\s*snap\.get\('sources_total',\s*0\)\s*\}\}": str(metrics.get("sources_total", 0)),
        r"\{\{\s*restart_count\s*\}\}": "0",
    }
    for pat, val in replacements.items():
        raw = re.sub(pat, val, raw)
    if requires_token:
        raw = re.sub(r"\{%\s*if\s+requires_token\s*%\}", "", raw)
        raw = re.sub(r"\{%\s*endif\s*%\}", "", raw)
    else:
        raw = re.sub(r"\{%\s*if\s+requires_token\s*%\}.*?\{%\s*endif\s*%\}", "", raw, flags=re.S)
    return raw


def _check_logs_auth(request: web.Request, secret: str, allow_public: bool) -> tuple[bool, int, str]:
    """Fail-closed token verification via X-Logs-Token header only (no query-string leakage)."""
    if not secret:
        if allow_public:
            return True, 200, ""
        return False, 403, "LOGS_SECRET is not configured. Set LOGS_SECRET (or ALLOW_PUBLIC_LOGS=1)."
    token = request.headers.get("X-Logs-Token", "")
    if not token or not hmac.compare_digest(token, secret):
        return False, 401, "Unauthorized. Provide valid X-Logs-Token header."
    return True, 200, ""


@web.middleware
async def _security_headers_middleware(request: web.Request, handler):
    resp = await handler(request)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "no-referrer"
    return resp


def create_web_app(get_metrics: Callable[[], dict]) -> web.Application:
    cfg = get_settings()
    app = web.Application(middlewares=[_security_headers_middleware])

    async def index_handler(_request: web.Request) -> web.Response:
        uptime_sec = int(time.time() - _START_TIME)
        metrics = get_metrics()
        html_body = _render_index_html(metrics, uptime_sec, requires_token=bool(cfg.logs_secret))
        return web.Response(text=html_body, content_type="text/html")

    async def health_handler(_request: web.Request) -> web.Response:
        uptime_sec = int(time.time() - _START_TIME)
        m = get_metrics()
        return web.json_response({
            "status": "ok",
            "bot_running": True,
            "uptime_seconds": uptime_sec,
            "restarts": 0,
            **m,
        })

    async def logs_handler(request: web.Request) -> web.Response:
        ok, code, err = _check_logs_auth(request, cfg.logs_secret, cfg.allow_public_logs)
        if not ok:
            return web.json_response({"error": err}, status=code)
        lines = LOG_RING.get_lines()
        if request.query.get("format") == "json":
            return web.json_response({"count": len(lines), "lines": lines})
        return web.Response(
            text="\n".join(lines) if lines else "No logs captured yet.",
            content_type="text/plain",
        )

    app.router.add_get("/", index_handler)
    app.router.add_get("/health", health_handler)
    app.router.add_get("/api/metrics", health_handler)
    app.router.add_get("/logs", logs_handler)
    return app


async def start_web_server(get_metrics: Callable[[], dict], port: int | None = None) -> web.AppRunner:
    cfg = get_settings()
    app = create_web_app(get_metrics)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, host="0.0.0.0", port=int(port or cfg.port))
    await site.start()
    return runner
