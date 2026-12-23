"""Shared UI constants and pure helper functions for Proxy Vault bot."""

import asyncio
import html
import re

from telegram.error import BadRequest, NetworkError, RetryAfter, TimedOut

from sources_pkg import flag_emoji

COOLDOWN_SECONDS = 1.0
MAX_USER_CHECK_PROXIES = 25
COUNTRIES_PER_PAGE = 15
SOURCES_PER_PAGE = 10
AMOUNT_CHOICES = [10, 25, 50, 100, 250]

PROTOCOLS = [
    ("🌐 HTTP", "http"),
    ("🔒 HTTPS (Verified)", "https"),
    ("🧦 SOCKS4", "socks4"),
    ("🧦 SOCKS5", "socks5"),
    ("🎲 Any Protocol", "any"),
]

TIER_DISPLAY = {
    "BEST": "✨ Best Clean",
    "ELITE-RESIDENTIAL": "🏆 Elite Residential",
    "ELITE-MOBILE": "📱 Elite Mobile",
    "ANON-MOBILE": "📲 Anon Mobile",
    "ANON-RESIDENTIAL": "🛡️ Anon Residential",
    "ISP-UNVERIFIED": "🔎 Unverified ISP",
    "ELITE-DATACENTER": "🖥️ Elite Datacenter",
    "ANON-DATACENTER": "🔓 Anon Datacenter",
    "LOW-LIVE": "🐢 Slow / Low-Live",
    "TOXIC": "☣️ Toxic / Flagged",
    "TRANSPARENT": "🫥 Transparent",
}

TIER_DESCRIPTIONS = {
    "BEST": "Auto-sorted mix prioritizing verified Residential & Mobile proxies first.",
    "ELITE-RESIDENTIAL": "Strict allowlist/PTR-verified residential ISP IPs with TLS-verified HTTPS.",
    "ELITE-MOBILE": "Verified cellular/mobile carrier IPs with TLS-verified HTTPS support.",
    "ANON-MOBILE": "Mobile carrier IPs (HTTP-only or slower).",
    "ANON-RESIDENTIAL": "Verified residential ISP IPs (HTTP-only or slower).",
    "ISP-UNVERIFIED": "Non-hosting ASNs not yet confirmed by ISP allowlist or dynamic PTR.",
    "ELITE-DATACENTER": "Fast cloud/hosting IPs with TLS-verified HTTPS tunneling.",
    "ANON-DATACENTER": "Datacenter IPs (HTTP-only).",
    "LOW-LIVE": "Reachable proxies with high latency or unverified anonymity.",
    "TOXIC": "Blocklisted, Tor exit, or high-risk hosting IPs (excluded from Best Clean).",
    "TRANSPARENT": "Proxies that expose your real IP (excluded from Best Clean).",
}

CLEAN_TIER_LIST = [
    "BEST",
    "ELITE-RESIDENTIAL",
    "ELITE-MOBILE",
    "ANON-MOBILE",
    "ANON-RESIDENTIAL",
    "ISP-UNVERIFIED",
    "ELITE-DATACENTER",
    "ANON-DATACENTER",
    "LOW-LIVE",
]
ADVANCED_TIER_LIST = ["TOXIC", "TRANSPARENT"]
VALID_CATEGORIES = set(TIER_DISPLAY.keys())
VALID_PROTOS = {"http", "https", "socks4", "socks5", "any"}
VALID_SPEEDS = {"any", "fast"}

AUTH_MODE_LABELS = {
    "dm": "Owner DM Only",
    "channel": "Archive Channel Only",
    "both": "DM + Archive Channel",
    "off": "Off",
}
AUTH_MODE_CYCLE = ["dm", "channel", "both", "off"]
PERM_DEAD_RE = re.compile(r"permanent|\b(?:404|410)\b", re.I)

ADMIN_CALLBACK_PREFIXES = ("adm_", "owner_", "src_", "ch_", "auth_", "storage_", "cfg_")
ADMIN_CALLBACK_EXACT = {"send_files", "progress"}


def esc(val: object) -> str:
    return html.escape(str(val or ""), quote=False)


def is_admin_callback(data: str) -> bool:
    return data in ADMIN_CALLBACK_EXACT or data.startswith(ADMIN_CALLBACK_PREFIXES)


def sanitize_country(code: str) -> str:
    cleaned = re.sub(r"[^A-Za-z]", "", (code or "")).upper()
    return cleaned if len(cleaned) == 2 else ""


def friendly_tier(cat: str) -> str:
    return TIER_DISPLAY.get(cat, cat)


def friendly_country(code: str | None) -> str:
    if not code or code == "ALL":
        return "🌍 All Countries"
    if code == "XX":
        return "❓ Unknown (XX)"
    return f"{flag_emoji(code)} {code}"


def friendly_proto(proto: str | None) -> str:
    if not proto or proto == "any":
        return "Any Protocol"
    if proto == "https":
        return "HTTPS (Verified)"
    return proto.upper()


def friendly_tg_error(err: Exception) -> str:
    msg = str(err)
    low = msg.lower()
    if "not enough rights" in low or "have no rights" in low:
        return f"{msg} (Hint: make the bot Admin with Post Messages permission.)"
    if "chat not found" in low:
        return f"{msg} (Hint: double-check the chat ID and ensure the bot is added.)"
    if "bot was kicked" in low or "forbidden" in low:
        return f"{msg} (Hint: re-add the bot to the chat/channel.)"
    return msg


def clear_awaiting_flags(ud: dict):
    for key in [k for k in ud.keys() if k.startswith("awaiting_")]:
        ud.pop(key, None)


def format_filter_breadcrumb(ud: dict) -> str:
    tier = ud.get("f_tier") or "BEST"
    proto = ud.get("f_proto")
    country = ud.get("f_country")
    speed = ud.get("f_speed") or "any"
    parts = [f"<b>{friendly_tier(tier)}</b>"]
    if proto:
        parts.append(f"<b>{esc(friendly_proto(proto))}</b>")
    if country is not None:
        parts.append(f"<b>{friendly_country(country)}</b>")
    if speed == "fast":
        parts.append("<b>⚡ Fast</b>")
    return " › ".join(parts)


def _is_pre_send_timeout(err: Exception) -> bool:
    """True when a send failed before reaching Telegram (safe to retry without duplicate messages)."""
    cause = getattr(err, "__cause__", None) or getattr(err, "__context__", None)
    if cause is not None and type(cause).__name__ in ("ConnectTimeout", "PoolTimeout", "ConnectError"):
        return True
    low = str(err).lower()
    return any(tok in low for tok in ("pool timeout", "connect timeout", "connection pool"))


async def safe_reply(message, text: str, attempts: int = 3, **kwargs):
    for attempt in range(attempts):
        try:
            return await message.reply_text(text, **kwargs)
        except RetryAfter as e:
            if attempt + 1 >= attempts:
                raise
            await asyncio.sleep(float(e.retry_after))
        except BadRequest as e:
            if "Can't parse entities" in str(e) and "parse_mode" in kwargs:
                kwargs = dict(kwargs)
                kwargs.pop("parse_mode", None)
                return await message.reply_text(re.sub(r"<[^>]+>", "", text), **kwargs)
            raise
        except (TimedOut, NetworkError) as e:
            if attempt + 1 >= attempts or not _is_pre_send_timeout(e):
                raise
            await asyncio.sleep(0.8 * (attempt + 1))


async def safe_edit(query, text: str, attempts: int = 3, **kwargs):
    msg_obj = getattr(query, "message", None)
    if msg_obj is not None and not getattr(msg_obj, "text", None):
        await safe_reply(msg_obj, text, attempts=attempts, **kwargs)
        return
    for attempt in range(attempts):
        try:
            await query.edit_message_text(text, **kwargs)
            return
        except RetryAfter as e:
            if attempt + 1 >= attempts:
                raise
            await asyncio.sleep(float(e.retry_after))
        except BadRequest as e:
            msg = str(e)
            if "Message is not modified" in msg:
                return
            if "There is no text in the message to edit" in msg and msg_obj is not None:
                await safe_reply(msg_obj, text, attempts=attempts, **kwargs)
                return
            if "Can't parse entities" in msg and "parse_mode" in kwargs:
                kwargs = dict(kwargs)
                kwargs.pop("parse_mode", None)
                await query.edit_message_text(re.sub(r"<[^>]+>", "", text), **kwargs)
                return
            raise
        except (TimedOut, NetworkError):
            if attempt + 1 >= attempts:
                raise
            await asyncio.sleep(0.8 * (attempt + 1))
