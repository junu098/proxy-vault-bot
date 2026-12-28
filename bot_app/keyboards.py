"""InlineKeyboardMarkup builders for user and admin views."""

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from bot_app.constants import (
    ADVANCED_TIER_LIST,
    AMOUNT_CHOICES,
    AUTH_MODE_LABELS,
    CLEAN_TIER_LIST,
    COUNTRIES_PER_PAGE,
    PROTOCOLS,
    SOURCES_PER_PAGE,
    TIER_DISPLAY,
)
from scraper_worker import (
    STATE,
    get_auth_vault_stats,
    get_country_counts_for_filter,
    get_proto_counts_for_filter,
    get_tier_counts_for_filter,
    get_user_remaining,
)
from sources_pkg import flag_emoji, snapshot_sources


def cancel_kb(back_cb: str = "back_main") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data=back_cb)]])


def main_menu_kb(owner: bool = False) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton("⚡ Quick Grab (25 Best)", callback_data="quick_best")],
        [
            InlineKeyboardButton("🔍 Get Proxies", callback_data="f_tier_menu"),
            InlineKeyboardButton("🧪 Check Proxies", callback_data="help_check"),
        ],
        [
            InlineKeyboardButton("📊 Pool Stats", callback_data="pool_stats"),
            InlineKeyboardButton("🎟️ My Quota", callback_data="my_quota"),
        ],
        [InlineKeyboardButton("ℹ️ Help & Tier Guide", callback_data="help_tiers")],
    ]
    if owner:
        rows.append([InlineKeyboardButton("👑 Admin Panel", callback_data="adm_home")])
    return InlineKeyboardMarkup(rows)


def filter_tier_kb(uid: int, owner: bool, show_advanced: bool = False) -> InlineKeyboardMarkup:
    counts = get_tier_counts_for_filter()
    _, rem_elite = get_user_remaining(uid)
    rows = []
    tiers = CLEAN_TIER_LIST + (ADVANCED_TIER_LIST if (show_advanced or owner) else [])

    for i in range(0, len(tiers), 2):
        row = []
        for cat in tiers[i : i + 2]:
            cnt = counts.get(cat, 0)
            label = f"{TIER_DISPLAY[cat]} ({cnt})"
            if cat == "ELITE-RESIDENTIAL" and not owner:
                label = f"🏆 Elite Res ({cnt} · {rem_elite} left)"
            row.append(InlineKeyboardButton(label, callback_data=f"f_tier_{cat}"))
        rows.append(row)

    if not owner:
        toggle_lbl = "🙈 Hide Advanced Tiers" if show_advanced else "⚙️ Show Toxic / Transparent"
        rows.append([InlineKeyboardButton(toggle_lbl, callback_data="f_adv_toggle")])
    rows.append([InlineKeyboardButton("🏠 Main Menu", callback_data="back_main")])
    return InlineKeyboardMarkup(rows)


def filter_proto_kb(tier: str) -> InlineKeyboardMarkup:
    pcounts = get_proto_counts_for_filter(tier)
    rows = [
        [
            InlineKeyboardButton(f"{label} ({pcounts.get(proto, 0)})", callback_data=f"f_proto_{proto}")
            for label, proto in PROTOCOLS[i : i + 2]
        ]
        for i in range(0, 4, 2)
    ]
    rows.append([InlineKeyboardButton(f"{PROTOCOLS[4][0]} ({pcounts.get('any', 0)})", callback_data="f_proto_any")])
    rows.append([
        InlineKeyboardButton("⬅️ Tiers", callback_data="f_tier_menu"),
        InlineKeyboardButton("🏠 Main Menu", callback_data="back_main"),
    ])
    return InlineKeyboardMarkup(rows)


def filter_country_kb(tier: str, proto: str | None, page: int = 0) -> InlineKeyboardMarkup:
    counts = get_country_counts_for_filter(tier, proto)
    total_avail = sum(counts.values())
    stocked = sorted(counts.keys(), key=lambda c: (-counts[c], c))

    total_pages = max(1, (len(stocked) + COUNTRIES_PER_PAGE - 1) // COUNTRIES_PER_PAGE)
    page = max(0, min(page, total_pages - 1))
    chunk = stocked[page * COUNTRIES_PER_PAGE : (page + 1) * COUNTRIES_PER_PAGE]

    rows = [[InlineKeyboardButton(f"🌍 All Countries ({total_avail})", callback_data="f_ctry_ALL")]]
    row = []
    for code in chunk:
        cnt = counts.get(code, 0)
        lbl = f"❓ XX ({cnt})" if code == "XX" else f"{flag_emoji(code)} {code} ({cnt})"
        row.append(InlineKeyboardButton(lbl, callback_data=f"f_ctry_{code}"))
        if len(row) == 3:
            rows.append(row)
            row = []
    if row:
        rows.append(row)

    if total_pages > 1:
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton("◀️ Prev", callback_data=f"f_cpage_{page - 1}"))
        nav.append(InlineKeyboardButton(f"Page {page + 1}/{total_pages}", callback_data="noop"))
        if page < total_pages - 1:
            nav.append(InlineKeyboardButton("Next ▶️", callback_data=f"f_cpage_{page + 1}"))
        rows.append(nav)

    rows.append([
        InlineKeyboardButton("⬅️ Protocols", callback_data=f"f_tier_{tier}"),
        InlineKeyboardButton("🏠 Main Menu", callback_data="back_main"),
    ])
    return InlineKeyboardMarkup(rows)


def filter_amount_kb(speed: str, any_cnt: int, fast_cnt: int) -> InlineKeyboardMarkup:
    spd_any_lbl = f"{'✅ ' if speed != 'fast' else ''}Any Speed ({any_cnt})"
    spd_fast_lbl = f"{'✅ ' if speed == 'fast' else ''}⚡ Fast <1.2s ({fast_cnt})"
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton(spd_any_lbl, callback_data="f_speed_any"),
            InlineKeyboardButton(spd_fast_lbl, callback_data="f_speed_fast"),
        ],
        [InlineKeyboardButton(str(n), callback_data=f"f_amt_{n}") for n in AMOUNT_CHOICES[:3]],
        [InlineKeyboardButton(str(n), callback_data=f"f_amt_{n}") for n in AMOUNT_CHOICES[3:]]
        + [InlineKeyboardButton("✏️ Custom", callback_data="f_amt_custom")],
        [
            InlineKeyboardButton("⬅️ Countries", callback_data="f_cpage_0"),
            InlineKeyboardButton("🏠 Main Menu", callback_data="back_main"),
        ],
    ])


def admin_home_kb() -> InlineKeyboardMarkup:
    pause_lbl = "▶️ Resume Scraper" if STATE.get("paused") else "⏸️ Pause Scraper"
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("📈 Country Progress", callback_data="progress"),
            InlineKeyboardButton("🔐 Auth Vault", callback_data="auth_menu"),
        ],
        [
            InlineKeyboardButton("🔌 Sources", callback_data="owner_sources"),
            InlineKeyboardButton("📢 Routing", callback_data="owner_channel"),
        ],
        [
            InlineKeyboardButton("📁 Export Today", callback_data="send_files"),
            InlineKeyboardButton("🗑️ Storage", callback_data="owner_storage"),
        ],
        [
            InlineKeyboardButton("⚙️ Settings", callback_data="owner_config"),
            InlineKeyboardButton(pause_lbl, callback_data="owner_toggle"),
        ],
        [InlineKeyboardButton("♻️ Reset Daily Country Stats", callback_data="owner_reset")],
        [InlineKeyboardButton("🏠 Main Menu", callback_data="back_main")],
    ])


def admin_auth_kb() -> InlineKeyboardMarkup:
    st = get_auth_vault_stats()
    mode_lbl = AUTH_MODE_LABELS.get(st["notify_mode"], st["notify_mode"])
    alive_lbl = "ON" if st["only_alive"] else "OFF"
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton(f"📥 Get Alive ({st['alive']})", callback_data="auth_get_alive"),
            InlineKeyboardButton(f"📦 Full Vault ({st['total']})", callback_data="auth_get_all"),
        ],
        [
            InlineKeyboardButton("🧪 Verify Vault Now", callback_data="auth_verify"),
            InlineKeyboardButton("✉️ Push → Archive", callback_data="auth_push_channel"),
        ],
        [InlineKeyboardButton(f"🎯 Auto-Send: {mode_lbl}", callback_data="auth_cycle_mode")],
        [InlineKeyboardButton(f"⚡ Alert Alive Only: {alive_lbl}", callback_data="auth_toggle_alive")],
        [InlineKeyboardButton("🗑️ Clear Vault", callback_data="auth_clear_confirm")],
        [InlineKeyboardButton("⬅️ Admin Panel", callback_data="adm_home")],
    ])


def owner_sources_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("➕ Add Sources", callback_data="src_add"),
            InlineKeyboardButton("🗑️ Remove Source", callback_data="src_rm_page_0"),
        ],
        [
            InlineKeyboardButton("📋 List Sources", callback_data="src_list_page_0"),
            InlineKeyboardButton("🩺 Health & Retest", callback_data="owner_health"),
        ],
        [
            InlineKeyboardButton("🧹 Prune Dead/404s", callback_data="src_prune_preview"),
            InlineKeyboardButton("🔄 Reload Disk", callback_data="src_reload"),
        ],
        [InlineKeyboardButton("⬅️ Admin Panel", callback_data="adm_home")],
    ])


def owner_config_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("✏️ Edit Welcome Text", callback_data="owner_setwelcome")],
        [InlineKeyboardButton("⚙️ Set Daily Country Caps", callback_data="owner_limits")],
        [InlineKeyboardButton("⬅️ Admin Panel", callback_data="adm_home")],
    ])


def owner_channel_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📊 Post Progress → Log Group", callback_data="ch_post_progress")],
        [InlineKeyboardButton("📦 Post Summary → Archive Channel", callback_data="ch_post_summary")],
        [InlineKeyboardButton("🧹 Clean & Combine Archive", callback_data="ch_cleanup_archive")],
        [
            InlineKeyboardButton("📢 Custom Log Post", callback_data="ch_broadcast"),
            InlineKeyboardButton("🧪 Test Targets", callback_data="ch_test"),
        ],
        [InlineKeyboardButton("⬅️ Admin Panel", callback_data="adm_home")],
    ])


def owner_storage_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📊 Disk Usage Report", callback_data="storage_report")],
        [
            InlineKeyboardButton("🧹 Clear Today", callback_data="storage_clear_today"),
            InlineKeyboardButton("🕰️ Clear Old Days", callback_data="storage_clear_old"),
        ],
        [
            InlineKeyboardButton("📦 Clear Batches", callback_data="storage_clear_batches"),
            InlineKeyboardButton("📁 Clear Temp", callback_data="storage_clear_tmp"),
        ],
        [InlineKeyboardButton("⚠️ Wipe All Proxies", callback_data="storage_clear_all_confirm")],
        [InlineKeyboardButton("⬅️ Admin Panel", callback_data="adm_home")],
    ])


def sources_remove_kb(page: int) -> tuple[str, InlineKeyboardMarkup]:
    src_map, _ = snapshot_sources()
    names = sorted(src_map.keys())
    total_pages = max(1, (len(names) + SOURCES_PER_PAGE - 1) // SOURCES_PER_PAGE)
    page = max(0, min(page, total_pages - 1))
    chunk = names[page * SOURCES_PER_PAGE : (page + 1) * SOURCES_PER_PAGE]
    rows = [[InlineKeyboardButton(f"🗑️ {n}", callback_data=f"src_del_{n}")] for n in chunk]
    if total_pages > 1:
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton("◀️ Prev", callback_data=f"src_rm_page_{page - 1}"))
        nav.append(InlineKeyboardButton(f"Page {page + 1}/{total_pages}", callback_data="noop"))
        if page < total_pages - 1:
            nav.append(InlineKeyboardButton("Next ▶️", callback_data=f"src_rm_page_{page + 1}"))
        rows.append(nav)
    rows.append([InlineKeyboardButton("⬅️ Sources", callback_data="owner_sources")])
    return f"🗑️ <b>Remove Source</b> ({len(names)} total)\nTap a source to delete it:", InlineKeyboardMarkup(rows)
