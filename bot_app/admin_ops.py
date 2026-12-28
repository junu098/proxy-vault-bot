"""Storage, settings, export, toggle, reset, and progress admin callbacks."""

import asyncio
from pathlib import Path

from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ParseMode

from bot_app.constants import clear_awaiting_flags, esc, safe_edit
from bot_app.formatters import format_admin_home
from bot_app.keyboards import admin_home_kb, cancel_kb, owner_config_kb, owner_storage_kb
from sources_pkg import flag_emoji
from worker_pkg import (
    STATE,
    build_summary,
    clear_all_logs,
    clear_old_logs,
    clear_owner_batches,
    clear_tmp_deliver,
    clear_today_logs,
    country_stats,
    export_group_txt,
    get_max_limits,
    human_size,
    list_countries,
    reset_country_stats,
    storage_report,
)


async def handle_ops_callback(query, ud: dict, data: str) -> bool:
    if data == "adm_home":
        ud.clear()
        await safe_edit(query, format_admin_home(), parse_mode=ParseMode.HTML, reply_markup=admin_home_kb())
        return True

    if data == "progress":
        max_total, max_elite = get_max_limits()
        lines = [
            f"{'✅' if (s := country_stats(code))['done'] else '🔄'} {flag_emoji(code)} <b>{esc(code)}</b>: "
            f"<code>{s['total']}/{max_total}</code> total · <code>{s['elite']}/{max_elite}</code> elite"
            for code in list_countries()
        ]
        text = "📈 <b>Country Quota Progress</b>\n\n" + ("\n".join(lines[:40]) if lines else "No countries logged yet.")
        await safe_edit(query, text, parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Admin Panel", callback_data="adm_home")]]))
        return True

    if data == "owner_config":
        clear_awaiting_flags(ud)
        max_total, max_elite = get_max_limits()
        await safe_edit(query, f"⚙️ <b>Bot Settings</b>\n\n• Per-country cap: <code>{max_total}</code> total / <code>{max_elite}</code> elite", parse_mode=ParseMode.HTML, reply_markup=owner_config_kb())
        return True

    if data == "owner_limits":
        clear_awaiting_flags(ud)
        max_total, max_elite = get_max_limits()
        ud["awaiting_limits"] = True
        await safe_edit(
            query, f"⚙️ Current daily caps per country:\n• Total: <code>{max_total}</code>\n• Elite Residential: <code>{max_elite}</code>\n\nSend <code>&lt;total&gt; &lt;elite&gt;</code> (e.g. <code>50000 50</code>):",
            parse_mode=ParseMode.HTML, reply_markup=cancel_kb("owner_config"),
        )
        return True

    if data == "owner_setwelcome":
        clear_awaiting_flags(ud)
        ud["awaiting_welcome"] = True
        await safe_edit(query, "✏️ Send the new welcome message (HTML tags like <code>&lt;b&gt;</code> supported):", parse_mode=ParseMode.HTML, reply_markup=cancel_kb("owner_config"))
        return True

    if data == "owner_storage":
        await safe_edit(query, "🗑️ <b>Storage Manager</b>", parse_mode=ParseMode.HTML, reply_markup=owner_storage_kb())
        return True

    if data == "storage_report":
        r = await asyncio.to_thread(storage_report)
        text = (
            "📊 <b>Disk Usage</b>\n\n"
            f"• SQLite database: <code>{human_size(r['db_bytes'])}</code>\n"
            f"• Owner batches: <code>{human_size(r['owner_batches'])}</code>\n"
            f"• Temp files: <code>{human_size(r['tmp_deliver'])}</code>\n"
            f"• Total data dir: <code>{human_size(r['total_data'])}</code>"
        )
        await safe_edit(query, text, parse_mode=ParseMode.HTML, reply_markup=owner_storage_kb())
        return True

    storage_actions = {
        "storage_clear_today": (clear_today_logs, "🧹 Deleted <code>{}</code> proxies from today."),
        "storage_clear_old": (clear_old_logs, "🕰️ Deleted <code>{}</code> proxies from previous days."),
        "storage_clear_batches": (clear_owner_batches, "📦 Removed <code>{}</code> batch files."),
        "storage_clear_tmp": (clear_tmp_deliver, "📁 Removed <code>{}</code> temp files."),
        "storage_clear_all_yes": (clear_all_logs, "🗑️ Wiped <code>{}</code> proxies."),
    }
    if data in storage_actions:
        fn, tmpl = storage_actions[data]
        removed = await asyncio.to_thread(fn)
        if data in ("storage_clear_today", "storage_clear_all_yes"):
            STATE["done_for_day"] = False
            STATE["summary_sent_date"] = None
            STATE["owner_batch"] = []
        if data == "storage_clear_all_yes":
            STATE["pending_summary_date"] = None
        await safe_edit(query, tmpl.format(removed), parse_mode=ParseMode.HTML, reply_markup=owner_storage_kb())
        return True

    if data == "storage_clear_all_confirm":
        await safe_edit(
            query, "⚠️ Wipe ALL stored proxies and checked cache?",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("✅ Yes, Wipe All", callback_data="storage_clear_all_yes")],
                [InlineKeyboardButton("❌ Cancel", callback_data="owner_storage")],
            ]),
        )
        return True

    if data == "owner_toggle":
        STATE["paused"] = not STATE.get("paused", False)
        if not STATE["paused"]:
            STATE["done_for_day"] = False
        await safe_edit(query, format_admin_home(), parse_mode=ParseMode.HTML, reply_markup=admin_home_kb())
        return True

    if data == "owner_reset":
        await asyncio.to_thread(reset_country_stats)
        await safe_edit(query, "♻️ Daily per-country stats reset.\n\n" + format_admin_home(), parse_mode=ParseMode.HTML, reply_markup=admin_home_kb())
        return True

    if data == "send_files":
        s = await asyncio.to_thread(build_summary)
        non_empty = [(k, c) for k, c in sorted(s["counts"].items()) if c > 0]
        if not non_empty:
            await safe_edit(query, "📁 No proxies recorded yet today.", reply_markup=admin_home_kb())
            return True
        await safe_edit(query, f"⏳ Exporting <b>{len(non_empty)}</b> file(s)…", parse_mode=ParseMode.HTML)
        tmp_dir = Path("data") / "tmp_deliver"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        sent = 0
        for key, _count in non_empty:
            fname = f"{s['date']}_{key.replace('/', '_')}.txt"
            out_path = tmp_dir / fname
            exported = await asyncio.to_thread(export_group_txt, s["date"], key, out_path)
            if exported > 0:
                try:
                    with open(out_path, "rb") as fh:
                        await query.message.reply_document(document=fh, filename=fname, caption=f"{key} — {exported} proxies")
                    sent += 1
                    if sent % 5 == 0:
                        await asyncio.sleep(1.0)
                finally:
                    out_path.unlink(missing_ok=True)
        await safe_edit(query, f"✅ Exported <b>{sent}</b> file(s).", parse_mode=ParseMode.HTML, reply_markup=admin_home_kb())
        return True

    return False
