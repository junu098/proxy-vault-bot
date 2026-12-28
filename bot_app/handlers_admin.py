"""Owner-only commands, callback dispatcher, and text/document handlers."""

import asyncio

from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

from bot_app.admin_ops import handle_ops_callback
from bot_app.admin_sources import handle_routing_and_sources
from bot_app.admin_vault import handle_auth_callback
from bot_app.constants import esc, friendly_tg_error, friendly_tier, safe_reply
from bot_app.context import get_ctx
from bot_app.delivery import deliver_and_commit
from bot_app.formatters import format_auth_menu, format_channel_progress
from bot_app.keyboards import (
    admin_auth_kb,
    admin_home_kb,
    cancel_kb,
    main_menu_kb,
    owner_channel_kb,
    owner_config_kb,
    owner_sources_kb,
)
from config import utc_today_str
from sources_pkg import SOURCES, add_sources_bulk
from storage_pkg import CLEAN_PRIORITY
from worker_pkg import (
    STATE,
    USER_DAILY_TOTAL_LIMIT,
    register_channel_archive,
    set_max_limits,
    set_welcome,
)


async def auth_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not get_ctx(context).is_owner(update.effective_user.id):
        return
    text = await asyncio.to_thread(format_auth_menu)
    await safe_reply(update.message, text, parse_mode=ParseMode.HTML, reply_markup=admin_auth_kb())


async def postprogress_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    ctx = get_ctx(context)
    if not ctx.is_owner(update.effective_user.id):
        return
    if not ctx.log_group_id:
        await safe_reply(update.message, "❌ <code>LOG_GROUP_ID</code> is not configured.", parse_mode=ParseMode.HTML)
        return
    try:
        progress_text = await asyncio.to_thread(format_channel_progress)
        await context.bot.send_message(chat_id=ctx.log_group_id, text=progress_text, parse_mode=ParseMode.HTML)
        await safe_reply(update.message, "✅ Live progress posted to Log Group.", reply_markup=admin_home_kb())
    except Exception as e:
        await safe_reply(update.message, f"❌ Failed to post to Log Group:\n<code>{esc(friendly_tg_error(e))}</code>", parse_mode=ParseMode.HTML)


async def broadcast_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    ctx = get_ctx(context)
    if not ctx.is_owner(update.effective_user.id):
        return
    msg = " ".join(context.args) if context.args else ""
    if not msg:
        await update.message.reply_text("Usage: <code>/broadcast Your message here</code>", parse_mode=ParseMode.HTML)
        return
    if not ctx.log_group_id:
        await update.message.reply_text("❌ <code>LOG_GROUP_ID</code> is not configured.", parse_mode=ParseMode.HTML)
        return
    try:
        await context.bot.send_message(chat_id=ctx.log_group_id, text=esc(msg), parse_mode=ParseMode.HTML)
        await update.message.reply_text("✅ Announcement posted to Log Group.", reply_markup=admin_home_kb())
    except Exception as e:
        await update.message.reply_text(f"❌ Failed to post:\n<code>{esc(friendly_tg_error(e))}</code>", parse_mode=ParseMode.HTML)


async def stats_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not get_ctx(context).is_owner(update.effective_user.id):
        return
    text = await asyncio.to_thread(format_channel_progress)
    await safe_reply(update.message, text, parse_mode=ParseMode.HTML, reply_markup=admin_home_kb())


async def pause_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not get_ctx(context).is_owner(update.effective_user.id):
        return
    STATE["paused"] = True
    await safe_reply(update.message, "⏸️ Scraper <b>PAUSED</b>. Unchecked proxies and logs are preserved; use /resume anytime.", parse_mode=ParseMode.HTML, reply_markup=admin_home_kb())


async def resume_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not get_ctx(context).is_owner(update.effective_user.id):
        return
    STATE["paused"], STATE["done_for_day"] = False, False
    await safe_reply(update.message, "▶️ Scraper <b>RESUMED</b>.", parse_mode=ParseMode.HTML, reply_markup=admin_home_kb())


async def handle_admin_callback(query, context: ContextTypes.DEFAULT_TYPE, data: str):
    ctx = get_ctx(context)
    ud = context.user_data
    if await handle_ops_callback(query, ud, data):
        return
    if await handle_auth_callback(query, ctx, data):
        return
    await handle_routing_and_sources(query, ctx, ud, data)


async def text_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.message.text:
        return
    ctx = get_ctx(context)
    uid = update.effective_user.id
    if ctx.is_rate_limited(uid):
        return
    ud, owner = context.user_data, ctx.is_owner(uid)

    if ud.get("awaiting_amount"):
        txt = update.message.text.strip()
        if not txt.isdigit() or int(txt) < 1:
            await update.message.reply_text("❌ Enter a valid positive number.", reply_markup=cancel_kb("f_ctry_" + (ud.get("f_country") or "ALL")))
            return
        ud["awaiting_amount"] = False
        amount = int(txt) if owner else min(int(txt), USER_DAILY_TOTAL_LIMIT)
        cc = None if ud.get("f_country") in (None, "ALL") else ud.get("f_country")
        await deliver_and_commit(ctx, update, uid, owner, amount, cc, ud.get("f_tier") or "BEST", ud.get("f_proto"), ud.get("f_speed") or "any", main_menu_kb(owner=owner))
        return

    if not owner:
        return

    if ud.get("awaiting_broadcast"):
        ud["awaiting_broadcast"] = False
        if not ctx.log_group_id:
            await update.message.reply_text("⚠️ <code>LOG_GROUP_ID</code> is not set.", parse_mode=ParseMode.HTML, reply_markup=owner_channel_kb())
            return
        try:
            await context.bot.send_message(chat_id=ctx.log_group_id, text=esc(update.message.text[:4000]), parse_mode=ParseMode.HTML)
            await update.message.reply_text("✅ Posted to Log Group.", reply_markup=owner_channel_kb())
        except Exception as e:
            await update.message.reply_text(f"❌ Failed to post:\n<code>{esc(friendly_tg_error(e))}</code>", parse_mode=ParseMode.HTML, reply_markup=owner_channel_kb())
        return

    if ud.get("awaiting_limits"):
        parts = update.message.text.strip().split()
        if len(parts) != 2 or not all(p.isdigit() and int(p) > 0 for p in parts):
            await update.message.reply_text("❌ Format: <code>&lt;total&gt; &lt;elite&gt;</code> (e.g. <code>50000 50</code>)", parse_mode=ParseMode.HTML, reply_markup=cancel_kb("owner_config"))
            return
        ud["awaiting_limits"] = False
        await asyncio.to_thread(set_max_limits, int(parts[0]), int(parts[1]))
        await update.message.reply_text("✅ Daily caps updated.", reply_markup=owner_config_kb())
        return

    if ud.get("awaiting_source_add"):
        ud["awaiting_source_add"] = False
        try:
            added, skipped = await asyncio.to_thread(add_sources_bulk, update.message.text)
            await update.message.reply_text(f"✅ Added <b>{added}</b> source(s) · Skipped <b>{skipped}</b> invalid/duplicate URL(s).\nTotal active sources: <code>{len(SOURCES)}</code>", parse_mode=ParseMode.HTML, reply_markup=owner_sources_kb())
        except Exception as e:
            await update.message.reply_text(f"❌ Failed to add sources: <code>{esc(e)}</code>", parse_mode=ParseMode.HTML, reply_markup=owner_sources_kb())
        return

    if ud.get("awaiting_welcome"):
        ud["awaiting_welcome"] = False
        await asyncio.to_thread(set_welcome, update.message.text[:2000])
        await update.message.reply_text("✅ Welcome message updated.", reply_markup=owner_config_kb())
        return


def _match_archive_category(filename: str) -> str | None:
    fname = (filename or "").upper()
    if "AUTH" in fname or "PRIVATE" in fname:
        return None
    return next((c for c in CLEAN_PRIORITY + ["TOXIC"] if c in fname), None)


async def channel_document_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Auto-indexes documents posted directly into FILE_CHANNEL_ID."""
    msg = update.channel_post
    if not msg or not msg.document or not msg.chat:
        return
    ctx = get_ctx(context)
    if not ctx.file_channel_id or str(msg.chat.id) != str(ctx.file_channel_id):
        return
    doc = msg.document
    matched_cat = _match_archive_category(doc.file_name or "")
    if not matched_cat or not doc.file_id:
        return
    await asyncio.to_thread(
        register_channel_archive,
        doc.file_id,
        matched_cat,
        utc_today_str(),
        0,
        doc.file_name or "",
        int(msg.message_id or 0),
        str(msg.chat.id),
    )
    ctx.logger.info(f"[ARCHIVE_INDEX] indexed channel post msg={msg.message_id} cat={matched_cat} file={doc.file_name}")


async def document_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.message.document:
        return
    ctx = get_ctx(context)
    if not ctx.is_owner(update.effective_user.id):
        return
    ud, doc = context.user_data, update.message.document

    if not ud.get("awaiting_source_add"):
        matched_cat = _match_archive_category(doc.file_name or "")
        if matched_cat and doc.file_id:
            orig_mid = 0
            orig_cid = ""
            origin = getattr(update.message, "forward_origin", None)
            if origin is not None and getattr(origin, "type", None) == "channel":
                orig_chat = getattr(origin, "chat", None)
                if orig_chat is not None and ctx.file_channel_id and str(orig_chat.id) == str(ctx.file_channel_id):
                    orig_cid = str(orig_chat.id)
                    orig_mid = int(getattr(origin, "message_id", 0) or 0)
            await asyncio.to_thread(
                register_channel_archive,
                doc.file_id,
                matched_cat,
                utc_today_str(),
                0,
                doc.file_name or "",
                orig_mid,
                orig_cid,
            )
            mid_note = f" (msg <code>{orig_mid}</code>)" if orig_mid else ""
            await update.message.reply_text(
                f"☁️ Indexed <code>{esc(doc.file_name)}</code> under <b>{friendly_tier(matched_cat)}</b> archive{mid_note}.",
                parse_mode=ParseMode.HTML,
                reply_markup=admin_home_kb(),
            )
        return

    if (doc.file_size or 0) > 2 * 1024 * 1024:
        await update.message.reply_text("❌ File too large (max 2 MB).", reply_markup=cancel_kb("owner_sources"))
        return

    ud["awaiting_source_add"] = False
    status = await update.message.reply_text("⏳ Importing sources from file…")
    try:
        raw_bytes = await (await doc.get_file()).download_as_bytearray()
        added, skipped = await asyncio.to_thread(add_sources_bulk, bytes(raw_bytes).decode("utf-8", errors="ignore"))
        await status.edit_text(f"📄 Imported <b>{added}</b> source(s) from <code>{esc(doc.file_name or 'file.txt')}</code> · Skipped <b>{skipped}</b>.\nTotal active sources: <code>{len(SOURCES)}</code>", parse_mode=ParseMode.HTML, reply_markup=owner_sources_kb())
    except Exception as e:
        await status.edit_text(f"❌ Error importing file: <code>{esc(e)}</code>", parse_mode=ParseMode.HTML, reply_markup=owner_sources_kb())
