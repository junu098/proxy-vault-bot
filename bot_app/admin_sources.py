"""Sources & Routing admin callback handlers."""

import asyncio

from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ParseMode

from bot_app.archive_cleanup import format_cleanup_report, is_cleanup_running, run_archive_cleanup
from bot_app.constants import PERM_DEAD_RE, clear_awaiting_flags, esc, friendly_tg_error, safe_edit
from bot_app.formatters import format_channel_progress, sources_list_view
from bot_app.keyboards import cancel_kb, owner_channel_kb, owner_sources_kb, sources_remove_kb
from bot_app.notifications import TelegramNotifier
from sources_pkg import (
    SOURCE_HEALTH,
    SOURCE_LAST_ERROR,
    reload_sources,
    remove_source,
    scrape_all_with_health_async,
    snapshot_sources,
)
from worker_pkg import build_summary


async def handle_routing_and_sources(query, ctx, ud: dict, data: str) -> bool:
    notifier = TelegramNotifier(ctx)

    # ---- Routing ----
    if data == "owner_channel":
        log_lbl = f"✅ <code>{esc(ctx.log_group_id)}</code>" if ctx.log_group_id else "⚠️ <i>Not set</i>"
        file_lbl = f"✅ <code>{esc(ctx.file_channel_id)}</code>" if ctx.file_channel_id else "⚠️ <i>Not set</i>"
        await safe_edit(
            query,
            f"📢 <b>Routing Manager</b>\n\n"
            f"• <b>Log Group</b> (alerts &amp; progress): {log_lbl}\n"
            f"• <b>Archive Channel</b> (daily .txt backups): {file_lbl}",
            parse_mode=ParseMode.HTML, reply_markup=owner_channel_kb(),
        )
        return True

    if data == "ch_post_progress":
        if not ctx.log_group_id:
            await safe_edit(query, "⚠️ <code>LOG_GROUP_ID</code> is not set.", parse_mode=ParseMode.HTML, reply_markup=owner_channel_kb())
            return True
        try:
            await ctx.app.bot.send_message(chat_id=ctx.log_group_id, text=format_channel_progress(), parse_mode=ParseMode.HTML)
            await safe_edit(query, "✅ Live progress posted to Log Group!", reply_markup=owner_channel_kb())
        except Exception as e:
            await safe_edit(query, f"❌ Log Group post failed:\n<code>{esc(friendly_tg_error(e))}</code>", parse_mode=ParseMode.HTML, reply_markup=owner_channel_kb())
        return True

    if data == "ch_post_summary":
        if not ctx.file_channel_id:
            await safe_edit(query, "⚠️ <code>FILE_CHANNEL_ID</code> is not set.", parse_mode=ParseMode.HTML, reply_markup=owner_channel_kb())
            return True
        await safe_edit(query, "⏳ Uploading daily summary to Archive Channel…")
        ok = await notifier.on_summary(await asyncio.to_thread(build_summary))
        await safe_edit(query, "✅ Daily summary uploaded to Archive Channel!" if ok else "❌ Failed to post summary (check bot permissions).", reply_markup=owner_channel_kb())
        return True

    if data == "ch_cleanup_archive":
        if not ctx.file_channel_id:
            await safe_edit(query, "⚠️ <code>FILE_CHANNEL_ID</code> is not set.", parse_mode=ParseMode.HTML, reply_markup=owner_channel_kb())
            return True
        if is_cleanup_running():
            await safe_edit(query, "⏳ Archive cleanup &amp; combine is already running. I'll send you the report when it finishes.", parse_mode=ParseMode.HTML, reply_markup=owner_channel_kb())
            return True
        await safe_edit(
            query,
            "🧹 <b>Started Archive Cleanup &amp; Combine</b>\n\n"
            "Downloading all archived files, re-testing proxies, uploading combined alive-only files, "
            "and deleting old files only if every new upload succeeds.\n\n"
            "<i>I'll message you when it's done.</i>",
            parse_mode=ParseMode.HTML,
            reply_markup=owner_channel_kb(),
        )

        async def _run_manual_cleanup():
            res = await run_archive_cleanup(ctx, reason="manual")
            if ctx.owner_id and ctx.app:
                try:
                    await ctx.app.bot.send_message(
                        chat_id=ctx.owner_id,
                        text=format_cleanup_report(res),
                        parse_mode=ParseMode.HTML,
                    )
                except Exception:
                    pass

        asyncio.create_task(_run_manual_cleanup())
        return True

    if data == "ch_test":
        results = []
        for label, cid in (("Log Group", ctx.log_group_id), ("Archive Channel", ctx.file_channel_id)):
            if not cid:
                results.append(f"⚠️ <b>{label}</b>: Not set")
                continue
            try:
                m = await ctx.app.bot.send_message(chat_id=cid, text=f"✅ <b>Proxy Vault</b> — {label} connection verified.", parse_mode=ParseMode.HTML)
                results.append(f"✅ <b>{label}</b> (<code>{esc(cid)}</code>): OK (msg {m.message_id})")
            except Exception as e:
                results.append(f"❌ <b>{label}</b>: {esc(friendly_tg_error(e))}")
        await safe_edit(query, "🧪 <b>Target Check</b>\n\n" + "\n".join(results), parse_mode=ParseMode.HTML, reply_markup=owner_channel_kb())
        return True

    if data == "ch_broadcast":
        clear_awaiting_flags(ud)
        ud["awaiting_broadcast"] = True
        await safe_edit(query, "📢 Send the message to post to the <b>Log Group</b>:", parse_mode=ParseMode.HTML, reply_markup=cancel_kb("owner_channel"))
        return True

    # ---- Sources ----
    if data == "owner_sources":
        clear_awaiting_flags(ud)
        alive = sum(1 for v in SOURCE_HEALTH.values() if v)
        dead = sum(1 for v in SOURCE_HEALTH.values() if not v)
        await safe_edit(query, f"🔌 <b>Sources &amp; Health</b>\nActive: <code>{len(snapshot_sources()[0])}</code> · 🟢 <code>{alive}</code> · 🔴 <code>{dead}</code>", parse_mode=ParseMode.HTML, reply_markup=owner_sources_kb())
        return True

    if data == "src_add":
        clear_awaiting_flags(ud)
        ud["awaiting_source_add"] = True
        await safe_edit(
            query,
            "➕ <b>Add Sources</b>\n\nPaste one or multiple lines, or upload a <code>.txt</code> / <code>.json</code> file:\n"
            "• <code>my-list https://example.com/proxies.txt</code>\n• <code>https://example.com/socks5.txt</code> <i>(auto-named)</i>",
            parse_mode=ParseMode.HTML, reply_markup=cancel_kb("owner_sources"),
        )
        return True

    if data.startswith("src_list_page_"):
        page = int(data[14:]) if data[14:].isdigit() else 0
        text, kb = sources_list_view(page)
        await safe_edit(query, text, parse_mode=ParseMode.HTML, reply_markup=kb)
        return True

    if data.startswith("src_rm_page_"):
        page = int(data[12:]) if data[12:].isdigit() else 0
        text, kb = sources_remove_kb(page)
        await safe_edit(query, text, parse_mode=ParseMode.HTML, reply_markup=kb)
        return True

    if data.startswith("src_del_"):
        name = data[8:]
        if await asyncio.to_thread(remove_source, name):
            text, kb = sources_remove_kb(0)
            await safe_edit(query, f"✅ Removed <code>{esc(name)}</code>.\n\n{text}", parse_mode=ParseMode.HTML, reply_markup=kb)
        else:
            await safe_edit(query, "❌ Source not found.", reply_markup=owner_sources_kb())
        return True

    if data == "src_prune_preview":
        dead_perm = sorted(n for n, err in SOURCE_LAST_ERROR.items() if PERM_DEAD_RE.search(err or ""))
        if not dead_perm:
            await safe_edit(query, "✅ No permanently dead/404 sources found.", reply_markup=owner_sources_kb())
            return True
        preview = "\n".join(f"• <code>{esc(n)}</code> — {esc(SOURCE_LAST_ERROR.get(n, ''))}" for n in dead_perm[:20])
        await safe_edit(
            query, f"🧹 <b>Prune {len(dead_perm)} Dead Source(s)?</b>\n\n{preview}",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton(f"✅ Yes, Prune {len(dead_perm)}", callback_data="src_prune_confirm")],
                [InlineKeyboardButton("❌ Cancel", callback_data="owner_sources")],
            ]),
        )
        return True

    if data == "src_prune_confirm":
        dead_perm = [n for n, err in SOURCE_LAST_ERROR.items() if PERM_DEAD_RE.search(err or "")]
        removed = sum(1 for name in dead_perm if await asyncio.to_thread(remove_source, name))
        await safe_edit(query, f"🧹 Pruned <b>{removed}</b> permanently dead source(s). Remaining: <code>{len(snapshot_sources()[0])}</code>.", parse_mode=ParseMode.HTML, reply_markup=owner_sources_kb())
        return True

    if data == "src_reload":
        await asyncio.to_thread(reload_sources)
        await safe_edit(query, f"🔄 Reloaded <code>{len(snapshot_sources()[0])}</code> sources from disk.", parse_mode=ParseMode.HTML, reply_markup=owner_sources_kb())
        return True

    if data == "owner_health":
        dead = [n for n, ok in SOURCE_HEALTH.items() if not ok]
        alive = [n for n, ok in SOURCE_HEALTH.items() if ok]
        lines = [f"🩺 <b>Source Health</b>\n\n🟢 Online: <code>{len(alive)}</code> · 🔴 Offline: <code>{len(dead)}</code>"]
        if dead:
            lines.append("\n<b>Offline Diagnostics:</b>")
            lines.extend(f"❌ <code>{esc(n)}</code> — <i>{esc(SOURCE_LAST_ERROR.get(n, 'unreachable'))}</i>" for n in dead[:20])
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("🔄 Force Retest All Now", callback_data="owner_retest_sources")],
            [InlineKeyboardButton("⬅️ Sources", callback_data="owner_sources")],
        ])
        await safe_edit(query, "\n".join(lines), parse_mode=ParseMode.HTML, reply_markup=kb)
        return True

    if data == "owner_retest_sources":
        await safe_edit(query, "⏳ Running forced diagnostic sweep across all sources…")
        proxies, _ = await scrape_all_with_health_async(force=True)
        dead = [n for n, ok in SOURCE_HEALTH.items() if not ok]
        alive = [n for n, ok in SOURCE_HEALTH.items() if ok]
        lines = [
            "🩺 <b>Diagnostic Sweep Complete</b>\n",
            f"🟢 Online: <code>{len(alive)}</code> · 🔴 Offline: <code>{len(dead)}</code>",
            f"• Raw proxies fetched: <code>{len(proxies):,}</code>",
        ]
        if dead:
            lines.append("\n<b>Still Offline:</b>")
            lines.extend(f"❌ <code>{esc(n)}</code> — <i>{esc(SOURCE_LAST_ERROR.get(n, 'unreachable'))}</i>" for n in dead[:20])
        await safe_edit(query, "\n".join(lines), parse_mode=ParseMode.HTML, reply_markup=owner_sources_kb())
        return True

    return False
