"""Auth Vault admin callback handlers."""

import asyncio
from pathlib import Path

from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ParseMode

from bot_app.constants import AUTH_MODE_CYCLE, esc, friendly_tg_error, safe_edit
from bot_app.formatters import format_auth_menu
from bot_app.keyboards import admin_auth_kb
from worker_pkg import (
    clear_auth_vault,
    export_auth_vault_file,
    get_auth_notify_mode,
    get_auth_only_alive,
    set_auth_notify_mode,
    set_auth_only_alive,
    verify_auth_vault_async,
)


async def handle_auth_callback(query, ctx, data: str) -> bool:
    if data == "auth_menu":
        await safe_edit(query, format_auth_menu(), parse_mode=ParseMode.HTML, reply_markup=admin_auth_kb())
        return True

    if data == "auth_cycle_mode":
        cur = get_auth_notify_mode()
        idx = (AUTH_MODE_CYCLE.index(cur) + 1) % len(AUTH_MODE_CYCLE) if cur in AUTH_MODE_CYCLE else 0
        await asyncio.to_thread(set_auth_notify_mode, AUTH_MODE_CYCLE[idx])
        await safe_edit(query, format_auth_menu(), parse_mode=ParseMode.HTML, reply_markup=admin_auth_kb())
        return True

    if data == "auth_toggle_alive":
        await asyncio.to_thread(set_auth_only_alive, not get_auth_only_alive())
        await safe_edit(query, format_auth_menu(), parse_mode=ParseMode.HTML, reply_markup=admin_auth_kb())
        return True

    if data in ("auth_get_alive", "auth_get_all"):
        alive_only = data == "auth_get_alive"
        tmp_path = Path("data") / "tmp_deliver" / ("auth_proxies_alive.txt" if alive_only else "auth_proxies_vault.txt")
        count = await asyncio.to_thread(export_auth_vault_file, alive_only, tmp_path)
        if count <= 0:
            await safe_edit(query, f"🔐 No {'verified-alive' if alive_only else 'saved'} authenticated proxies yet.", reply_markup=admin_auth_kb())
            return True
        try:
            with open(tmp_path, "rb") as fh:
                await query.message.reply_document(
                    document=fh, filename=tmp_path.name,
                    caption=f"🔐 Private Auth Vault — {count} ({'alive only' if alive_only else 'full vault'})",
                    reply_markup=admin_auth_kb(),
                )
        finally:
            tmp_path.unlink(missing_ok=True)
        return True

    if data == "auth_push_channel":
        if not ctx.file_channel_id:
            await safe_edit(query, "⚠️ <code>FILE_CHANNEL_ID</code> is not set.", parse_mode=ParseMode.HTML, reply_markup=admin_auth_kb())
            return True
        tmp_path = Path("data") / "tmp_deliver" / "auth_vault_push.txt"
        count = await asyncio.to_thread(export_auth_vault_file, get_auth_only_alive(), tmp_path)
        if count <= 0:
            count = await asyncio.to_thread(export_auth_vault_file, False, tmp_path)
        if count <= 0:
            await safe_edit(query, "🔐 Auth Vault is empty.", reply_markup=admin_auth_kb())
            return True
        try:
            with open(tmp_path, "rb") as fh:
                sent_msg = await ctx.app.bot.send_document(
                    chat_id=ctx.file_channel_id, document=fh, filename="private_auth_vault.txt",
                    caption=f"🔐 Private Auth Vault backup ({count} proxies)",
                )
            if sent_msg and getattr(sent_msg, "message_id", 0):
                fid = sent_msg.document.file_id if getattr(sent_msg, "document", None) else ""
                await asyncio.to_thread(
                    ctx.db.register_auth_channel_msg,
                    str(ctx.file_channel_id),
                    int(sent_msg.message_id),
                    fid,
                    "doc",
                )
            await safe_edit(query, "✅ Sent Auth Vault to Archive Channel.", reply_markup=admin_auth_kb())
        except Exception as e:
            await safe_edit(query, f"❌ Failed to send:\n<code>{esc(friendly_tg_error(e))}</code>", parse_mode=ParseMode.HTML, reply_markup=admin_auth_kb())
        finally:
            tmp_path.unlink(missing_ok=True)
        return True

    if data == "auth_verify":
        await safe_edit(query, "⏳ Verifying up to 500 saved proxies in Auth Vault…", parse_mode=ParseMode.HTML)
        checked, alive_items = await verify_auth_vault_async(max_items=500)
        await safe_edit(
            query, f"🧪 <b>Auth Vault Verified</b>\nChecked: <code>{checked}</code> · Alive: <code>{len(alive_items)}</code>\n\n" + format_auth_menu(),
            parse_mode=ParseMode.HTML, reply_markup=admin_auth_kb(),
        )
        return True

    if data == "auth_clear_confirm":
        await safe_edit(
            query, "⚠️ Permanently clear the entire Auth Vault?",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("✅ Yes, Clear Vault", callback_data="auth_clear_yes")],
                [InlineKeyboardButton("❌ Cancel", callback_data="auth_menu")],
            ]),
        )
        return True

    if data == "auth_clear_yes":
        removed = await asyncio.to_thread(clear_auth_vault)
        await safe_edit(query, f"🗑️ Cleared <code>{removed}</code> Auth Vault entries.\n\n" + format_auth_menu(), parse_mode=ParseMode.HTML, reply_markup=admin_auth_kb())
        return True

    return False
