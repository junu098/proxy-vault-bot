"""HTML message formatters for Proxy Vault."""

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from bot_app.constants import (
    ADVANCED_TIER_LIST,
    AUTH_MODE_LABELS,
    CLEAN_TIER_LIST,
    SOURCES_PER_PAGE,
    TIER_DESCRIPTIONS,
    TIER_DISPLAY,
    esc,
    format_filter_breadcrumb,
)
from bot_app.keyboards import filter_amount_kb
from config import utc_today_str
from scraper_worker import (
    STATE,
    all_country_stats,
    count_matching_filter,
    get_auth_vault_stats,
    get_fast_count,
    get_live_metrics,
    get_max_limits,
    get_pool_overview,
    list_countries,
)
from sources_pkg import SOURCE_HEALTH, flag_emoji, snapshot_sources
from storage import CLEAN_PRIORITY


def status_line() -> str:
    if STATE.get("paused"):
        return "⏸️ PAUSED"
    if STATE.get("done_for_day"):
        return "✅ DAILY CAP REACHED"
    return "🟢 LIVE & SCANNING"


def format_admin_home() -> str:
    m = get_live_metrics()
    vault = get_auth_vault_stats()
    return (
        "👑 <b>Admin Panel</b>\n\n"
        f"Status: <b>{status_line()}</b>\n"
        f"Clean Pool: <code>{m['clean_proxies']}</code> (Fast: <code>{m['fast_proxies']}</code>)\n"
        f"Countries: <code>{m['countries']}</code> · Sources: <code>{m['sources_online']}/{m['sources_total']}</code> online\n"
        f"Auth Vault: <code>{vault['alive']}</code> alive / <code>{vault['total']}</code> total\n"
        f"Last Sweep: <code>{m['last_sweep_alive']}/{m['last_sweep_checked']}</code> alive"
    )


def format_auth_menu() -> str:
    st = get_auth_vault_stats()
    mode_lbl = AUTH_MODE_LABELS.get(st["notify_mode"], st["notify_mode"])
    return (
        "🔐 <b>Private Auth Vault</b>\n"
        "<i>Hidden from public user pools.</i>\n\n"
        f"• Saved: <code>{st['total']}</code>\n"
        f"• Verified Alive: <code>{st['alive']}</code>\n"
        f"• Auto-Send: <b>{esc(mode_lbl)}</b>\n"
        f"• Alert Alive Only: <b>{'ON' if st['only_alive'] else 'OFF'}</b>"
    )


def format_pool_stats() -> str:
    counts = get_pool_overview()
    clean_total = sum(counts.get(c, 0) for c in CLEAN_PRIORITY)
    return (
        "📊 <b>Live Verified Pool</b>\n\n"
        f"✨ Clean Ready: <b>{clean_total}</b>  (⚡ Fast &lt;1.2s: <b>{get_fast_count()}</b>)\n"
        f"🌍 Active Countries: <b>{len(list_countries())}</b>\n\n"
        f"🏆 Elite Residential: <code>{counts.get('ELITE-RESIDENTIAL', 0)}</code>\n"
        f"📱 Elite Mobile: <code>{counts.get('ELITE-MOBILE', 0)}</code>\n"
        f"📲 Anon Mobile: <code>{counts.get('ANON-MOBILE', 0)}</code>\n"
        f"🛡️ Anon Residential: <code>{counts.get('ANON-RESIDENTIAL', 0)}</code>\n"
        f"🔎 Unverified ISP: <code>{counts.get('ISP-UNVERIFIED', 0)}</code>\n"
        f"🖥️ Elite Datacenter: <code>{counts.get('ELITE-DATACENTER', 0)}</code>\n"
        f"🔓 Anon Datacenter: <code>{counts.get('ANON-DATACENTER', 0)}</code>\n"
        f"🐢 Slow / Low-Live: <code>{counts.get('LOW-LIVE', 0)}</code>\n"
        f"☣️ Filtered Toxic: <code>{counts.get('TOXIC', 0)}</code>"
    )


def format_channel_progress() -> str:
    counts = get_pool_overview()
    clean_total = sum(counts.get(c, 0) for c in CLEAN_PRIORITY)
    max_total, max_elite = get_max_limits()
    stats = all_country_stats()

    top_countries = sorted(
        stats.items(),
        key=lambda kv: (kv[1].get("elite", 0), kv[1].get("total", 0)),
        reverse=True,
    )[:10]

    lines = [
        "📊 <b>Proxy Vault — Live Pool Progress</b>",
        f"Status: <b>{status_line()}</b> | Date (UTC): <code>{esc(utc_today_str())}</code>\n",
        f"✨ <b>Clean Ready:</b> <code>{clean_total}</code> (Fast: <code>{get_fast_count()}</code>)",
        f"🏆 Elite Residential: <code>{counts.get('ELITE-RESIDENTIAL', 0)}</code>",
        f"📱 Elite Mobile: <code>{counts.get('ELITE-MOBILE', 0)}</code>",
        f"📲 Anon Mobile: <code>{counts.get('ANON-MOBILE', 0)}</code>",
        f"🛡️ Anon Residential: <code>{counts.get('ANON-RESIDENTIAL', 0)}</code>",
        f"🔎 Unverified ISP: <code>{counts.get('ISP-UNVERIFIED', 0)}</code>",
        f"🖥️ Elite Datacenter: <code>{counts.get('ELITE-DATACENTER', 0)}</code>",
        f"🔓 Anon Datacenter: <code>{counts.get('ANON-DATACENTER', 0)}</code>",
        f"🐢 Slow / Low-Live: <code>{counts.get('LOW-LIVE', 0)}</code>",
        f"☣️ Toxic Filtered: <code>{counts.get('TOXIC', 0)}</code>",
        f"🌍 Active Countries: <code>{len(list_countries())}</code>",
    ]
    if top_countries:
        lines.append("\n<b>Top Countries:</b>")
        for cc, s in top_countries:
            mark = "✅" if s.get("done") else "🔄"
            lines.append(
                f"{mark} {flag_emoji(cc)} <code>{esc(cc)}</code>: "
                f"<code>{s.get('total', 0)}/{max_total}</code> · <code>{s.get('elite', 0)}/{max_elite}</code> elite"
            )
    return "\n".join(lines)


def format_tier_guide() -> str:
    lines = ["ℹ️ <b>Proxy Vault — Guide &amp; Tiers</b>\n"]
    for cat in CLEAN_TIER_LIST[1:] + ADVANCED_TIER_LIST:
        lines.append(f"• <b>{TIER_DISPLAY[cat]}</b> — {esc(TIER_DESCRIPTIONS[cat])}")
    lines.append(
        "\n<b>Commands:</b>\n"
        "• /start — Main menu\n"
        "• /check <code>ip:port ...</code> — Test proxies live\n"
        "• /cancel — Cancel current prompt\n"
        "• /help — This guide"
    )
    return "\n".join(lines)


def render_amount_screen(ud: dict) -> tuple[str, InlineKeyboardMarkup]:
    tier = ud.get("f_tier") or "BEST"
    proto = ud.get("f_proto")
    cc = ud.get("f_country") or "ALL"
    speed = ud.get("f_speed") or "any"
    any_cnt = count_matching_filter(tier, proto, cc, "any")
    fast_cnt = count_matching_filter(tier, proto, cc, "fast")
    avail = fast_cnt if speed == "fast" else any_cnt
    note_spd = "\n<i>Fast mode filters strictly to &lt;1.2s verified proxies.</i>" if speed == "fast" else ""
    text = (
        f"🔍 <b>Step 4/4 — Speed &amp; Amount</b>\n{format_filter_breadcrumb(ud)}\n"
        f"Available in pool: <b>{avail}</b>{note_spd}"
    )
    return text, filter_amount_kb(speed, any_cnt, fast_cnt)


def sources_list_view(page: int) -> tuple[str, InlineKeyboardMarkup]:
    src_map, proto_map = snapshot_sources()
    names = sorted(src_map.keys())
    total_pages = max(1, (len(names) + SOURCES_PER_PAGE - 1) // SOURCES_PER_PAGE)
    page = max(0, min(page, total_pages - 1))
    chunk = names[page * SOURCES_PER_PAGE : (page + 1) * SOURCES_PER_PAGE]
    lines = [f"📋 <b>Active Sources ({len(names)})</b>\n"]
    for n in chunk:
        ok = SOURCE_HEALTH.get(n)
        dot = "🟢" if ok is True else ("🔴" if ok is False else "⚪")
        proto = proto_map.get(n, "http").upper()
        lines.append(f"{dot} <code>{esc(n)}</code> [{proto}]")
    rows = []
    if total_pages > 1:
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton("◀️ Prev", callback_data=f"src_list_page_{page - 1}"))
        nav.append(InlineKeyboardButton(f"Page {page + 1}/{total_pages}", callback_data="noop"))
        if page < total_pages - 1:
            nav.append(InlineKeyboardButton("Next ▶️", callback_data=f"src_list_page_{page + 1}"))
        rows.append(nav)
    rows.append([InlineKeyboardButton("⬅️ Sources", callback_data="owner_sources")])
    return "\n".join(lines), InlineKeyboardMarkup(rows)
