"""User-facing commands and callback handlers."""

import asyncio

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import NetworkError, RetryAfter, TimedOut
from telegram.ext import ContextTypes

from bot_app.constants import (
    MAX_USER_CHECK_PROXIES,
    TIER_DESCRIPTIONS,
    VALID_CATEGORIES,
    VALID_PROTOS,
    VALID_SPEEDS,
    clear_awaiting_flags,
    esc,
    format_filter_breadcrumb,
    friendly_tier,
    safe_edit,
    safe_reply,
    sanitize_country,
)
from bot_app.context import get_ctx
from bot_app.delivery import deliver_and_commit
from bot_app.formatters import format_pool_stats, format_tier_guide, render_amount_screen
from bot_app.keyboards import (
    cancel_kb,
    filter_country_kb,
    filter_proto_kb,
    filter_tier_kb,
    main_menu_kb,
)
from checker_v2 import check_bulk_async
from scraper_worker import (
    USER_DAILY_ELITE_RES_LIMIT,
    USER_DAILY_TOTAL_LIMIT,
    get_user_remaining,
    get_welcome,
)
from sources_pkg import extract_proxies_from_text, flag_emoji


async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    ctx = get_ctx(context)
    uid = update.effective_user.id
    if ctx.is_rate_limited(uid):
        return
    context.user_data.clear()
    kb = main_menu_kb(owner=ctx.is_owner(uid))
    welcome = await asyncio.to_thread(get_welcome)
    await safe_reply(update.message, welcome, parse_mode=ParseMode.HTML, reply_markup=kb)


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    ctx = get_ctx(context)
    uid = update.effective_user.id
    if ctx.is_rate_limited(uid):
        return
    await safe_reply(
        update.message,
        format_tier_guide(),
        parse_mode=ParseMode.HTML,
        reply_markup=main_menu_kb(owner=ctx.is_owner(uid)),
    )


async def cancel_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    ctx = get_ctx(context)
    uid = update.effective_user.id
    context.user_data.clear()
    await safe_reply(
        update.message,
        "Cancelled. Back to the main menu.",
        reply_markup=main_menu_kb(owner=ctx.is_owner(uid)),
    )


async def check_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    ctx = get_ctx(context)
    uid = update.effective_user.id
    if ctx.is_rate_limited(uid):
        return
    raw_text = " ".join(context.args) if context.args else ""
    if not raw_text:
        await update.message.reply_text(
            "🧪 <b>Proxy Checker</b>\n"
            "Send <code>/check ip:port</code> or paste up to 25 proxies separated by spaces/newlines.\n\n"
            "Example:\n<code>/check 1.2.3.4:8080 socks5://5.6.7.8:1080</code>",
            parse_mode=ParseMode.HTML,
            reply_markup=main_menu_kb(owner=ctx.is_owner(uid)),
        )
        return

    proxies = await asyncio.to_thread(extract_proxies_from_text, raw_text)
    if not proxies:
        await update.message.reply_text("❌ No valid proxy formats detected.")
        return

    truncated = False
    if not ctx.is_owner(uid) and len(proxies) > MAX_USER_CHECK_PROXIES:
        proxies = proxies[:MAX_USER_CHECK_PROXIES]
        truncated = True

    status_msg = await safe_reply(
        update.message,
        f"⏳ Testing <code>{len(proxies)}</code> proxies…",
        parse_mode=ParseMode.HTML,
    )
    results = await check_bulk_async(proxies)
    results.sort(key=lambda r: (r["label"] == "DEAD", r.get("latency_ms", 99999) or 99999))

    alive_n = sum(1 for r in results if r["label"] != "DEAD")
    elite_n = sum(1 for r in results if r["label"].startswith("ELITE-"))
    dead_n = len(results) - alive_n

    lines = [f"🧪 <b>Check Complete:</b> {alive_n}/{len(results)} Alive · {elite_n} Elite · {dead_n} Dead"]
    if truncated:
        lines.append(f"<i>(Capped at {MAX_USER_CHECK_PROXIES} proxies per command)</i>")
    lines.append("")

    for r in results[:25]:
        alive = r["label"] != "DEAD"
        icon = "🟢" if alive else "🔴"
        cc = r.get("ip_country", "XX")
        country = f"{flag_emoji(cc)} {esc(cc)}" if cc != "XX" else ""
        ms = f"{int(r['latency_ms'])}ms" if alive and r.get("latency_ms") else ""
        tls = "🔒" if r.get("https_ok") else ""
        tier = friendly_tier(r["label"]) if alive else "Dead"
        lines.append(f"{icon} <code>{esc(r['proxy'])}</code> — <b>{esc(tier)}</b> {tls} {country} {ms}".strip())

    reply_text = "\n".join(lines)
    kb = main_menu_kb(owner=ctx.is_owner(uid))
    for attempt in range(3):
        try:
            await status_msg.edit_text(reply_text, parse_mode=ParseMode.HTML, reply_markup=kb)
            break
        except RetryAfter as e:
            if attempt >= 2:
                raise
            await asyncio.sleep(float(e.retry_after))
        except (TimedOut, NetworkError):
            if attempt >= 2:
                raise
            await asyncio.sleep(0.8 * (attempt + 1))


async def handle_user_callback(query, context: ContextTypes.DEFAULT_TYPE, data: str) -> bool:
    """Handles user callbacks. Returns True if handled."""
    ctx = get_ctx(context)
    ud = context.user_data
    uid = query.from_user.id
    owner = ctx.is_owner(uid)
    main_kb = main_menu_kb(owner=owner)

    if data == "back_main":
        ud.clear()
        welcome = await asyncio.to_thread(get_welcome)
        await safe_edit(query, welcome, parse_mode=ParseMode.HTML, reply_markup=main_kb)
        return True

    if data == "help_check":
        clear_awaiting_flags(ud)
        await safe_edit(
            query,
            "🧪 <b>Instant Proxy Checker</b>\n\n"
            "Send <code>/check</code> followed by one or more proxies:\n"
            "<code>/check 1.2.3.4:8080 socks5://5.6.7.8:1080</code>\n\n"
            "Checks liveness, TLS-verified HTTPS tunneling, anonymity, latency, country, PTR, and reputation.",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🏠 Main Menu", callback_data="back_main")]]),
        )
        return True

    if data == "help_tiers":
        clear_awaiting_flags(ud)
        await safe_edit(
            query, format_tier_guide(), parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🏠 Main Menu", callback_data="back_main")]]),
        )
        return True

    if data == "my_quota":
        if owner:
            text = "🎟️ <b>Daily Quota</b>\n\n👑 Owner account: <b>Unlimited</b>"
        else:
            rem_total, rem_elite = await asyncio.to_thread(get_user_remaining, uid)
            text = (
                "🎟️ <b>Your Daily Quota</b>\n\n"
                f"🏆 Elite Residential: <b>{rem_elite} / {USER_DAILY_ELITE_RES_LIMIT}</b> remaining\n"
                f"📦 Total Proxies: <b>{rem_total} / {USER_DAILY_TOTAL_LIMIT}</b> remaining\n\n"
                "<i>Counters reset automatically at UTC midnight.</i>"
            )
        await safe_edit(
            query, text, parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🏠 Main Menu", callback_data="back_main")]]),
        )
        return True

    if data == "pool_stats":
        stats_text = await asyncio.to_thread(format_pool_stats)
        await safe_edit(
            query, stats_text, parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🔄 Refresh", callback_data="pool_stats")],
                [InlineKeyboardButton("🏠 Main Menu", callback_data="back_main")],
            ]),
        )
        return True

    if data == "quick_best":
        clear_awaiting_flags(ud)
        await deliver_and_commit(ctx, query, uid, owner, 25, None, "BEST", None, "any", main_kb)
        return True

    if data == "f_tier_menu":
        clear_awaiting_flags(ud)
        kb = await asyncio.to_thread(filter_tier_kb, uid, owner, bool(ud.get("f_show_adv", False)))
        await safe_edit(
            query, "🔍 <b>Get Proxies</b> — Step 1/4\nSelect a quality tier:",
            parse_mode=ParseMode.HTML, reply_markup=kb,
        )
        return True

    if data == "f_adv_toggle":
        ud["f_show_adv"] = not bool(ud.get("f_show_adv", False))
        kb = await asyncio.to_thread(filter_tier_kb, uid, owner, ud["f_show_adv"])
        await safe_edit(
            query, "🔍 <b>Get Proxies</b> — Step 1/4\nSelect a quality tier:",
            parse_mode=ParseMode.HTML, reply_markup=kb,
        )
        return True

    if data.startswith("f_tier_"):
        tier = data[7:]
        if tier not in VALID_CATEGORIES:
            return True
        ud["f_tier"] = tier
        ud.pop("f_proto", None)
        ud.pop("f_country", None)
        kb = await asyncio.to_thread(filter_proto_kb, tier)
        await safe_edit(
            query,
            f"🔍 <b>Step 2/4 — Protocol</b>\n{format_filter_breadcrumb(ud)}\n<i>{esc(TIER_DESCRIPTIONS.get(tier, ''))}</i>",
            parse_mode=ParseMode.HTML, reply_markup=kb,
        )
        return True

    if data.startswith("f_proto_"):
        proto = data[8:]
        if proto not in VALID_PROTOS:
            return True
        ud["f_proto"] = None if proto == "any" else proto
        ud.pop("f_country", None)
        tier = ud.get("f_tier") or "BEST"
        kb = await asyncio.to_thread(filter_country_kb, tier, ud["f_proto"], 0)
        await safe_edit(
            query, f"🔍 <b>Step 3/4 — Country</b>\n{format_filter_breadcrumb(ud)}",
            parse_mode=ParseMode.HTML, reply_markup=kb,
        )
        return True

    if data.startswith("f_cpage_"):
        page = int(data[8:]) if data[8:].isdigit() else 0
        tier = ud.get("f_tier") or "BEST"
        kb = await asyncio.to_thread(filter_country_kb, tier, ud.get("f_proto"), page)
        await safe_edit(
            query, f"🔍 <b>Step 3/4 — Country</b>\n{format_filter_breadcrumb(ud)}",
            parse_mode=ParseMode.HTML, reply_markup=kb,
        )
        return True

    if data.startswith("f_ctry_"):
        raw_cc = data[7:]
        if raw_cc == "ALL":
            ud["f_country"] = "ALL"
        else:
            code = sanitize_country(raw_cc)
            if not code:
                return True
            ud["f_country"] = code
        ud.setdefault("f_speed", "any")
        text, kb = await asyncio.to_thread(render_amount_screen, ud)
        await safe_edit(query, text, parse_mode=ParseMode.HTML, reply_markup=kb)
        return True

    if data.startswith("f_speed_"):
        spd = data[8:]
        if spd not in VALID_SPEEDS:
            return True
        ud["f_speed"] = spd
        text, kb = await asyncio.to_thread(render_amount_screen, ud)
        await safe_edit(query, text, parse_mode=ParseMode.HTML, reply_markup=kb)
        return True

    if data.startswith("f_amt_"):
        raw = data[6:]
        if raw == "custom":
            ud["awaiting_amount"] = True
            cap_note = "any number" if owner else f"1–{USER_DAILY_TOTAL_LIMIT}"
            await safe_edit(
                query,
                f"✏️ Enter the number of proxies you want ({cap_note}):\n{format_filter_breadcrumb(ud)}",
                parse_mode=ParseMode.HTML,
                reply_markup=cancel_kb("f_ctry_" + (ud.get("f_country") or "ALL")),
            )
            return True
        if not raw.isdigit():
            return True
        amount = int(raw) if owner else max(1, min(int(raw), USER_DAILY_TOTAL_LIMIT))
        tier = ud.get("f_tier") or "BEST"
        cc = None if ud.get("f_country") in (None, "ALL") else ud.get("f_country")
        await deliver_and_commit(ctx, query, uid, owner, amount, cc, tier, ud.get("f_proto"), ud.get("f_speed"), main_kb)
        return True

    return False
