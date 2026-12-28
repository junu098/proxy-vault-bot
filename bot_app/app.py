"""Application bootstrap wiring AppContext, TelegramNotifier, web server, scraper, and re-checker."""

import asyncio
import os

from telegram import BotCommand, BotCommandScopeChat, BotCommandScopeDefault, Update
from telegram.error import BadRequest, Conflict, NetworkError, RetryAfter, TimedOut
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from bot_app.archive_cleanup import run_weekly_archive_cleanup_forever
from bot_app.constants import is_admin_callback, safe_edit
from bot_app.context import AppContext, get_ctx
from bot_app.handlers_admin import (
    auth_cmd,
    broadcast_cmd,
    channel_document_handler,
    document_handler,
    handle_admin_callback,
    pause_cmd,
    postprogress_cmd,
    resume_cmd,
    stats_cmd,
    text_handler,
)
from bot_app.handlers_user import cancel_cmd, check_cmd, handle_user_callback, help_cmd, start_cmd
from bot_app.keyboards import main_menu_kb
from bot_app.notifications import TelegramNotifier
from config import get_settings, setup_logging
from rechecker import run_rechecker_forever
from scraper_worker import get_live_metrics, run_forever
from storage import get_db
from web_server import start_web_server


async def _button_router(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat and update.effective_chat.type != "private":
        return
    query = update.callback_query
    if not query:
        return
    ctx = get_ctx(context)
    uid = query.from_user.id
    if ctx.is_rate_limited(uid):
        try:
            await query.answer("Slow down a second…", show_alert=False)
        except (BadRequest, TimedOut, NetworkError):
            pass
        return
    try:
        await query.answer()
    except (BadRequest, TimedOut, NetworkError):
        # Never drop the user's button action just because the callback ack timed out
        pass

    data = query.data or ""
    if data == "noop":
        return

    if is_admin_callback(data):
        if not ctx.is_owner(uid):
            await safe_edit(query, "🔒 Owner access only.", reply_markup=main_menu_kb(owner=False))
            return
        await handle_admin_callback(query, context, data)
        return

    await handle_user_callback(query, context, data)


async def _error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    ctx = get_ctx(context)
    err = context.error
    if isinstance(err, RetryAfter):
        ctx.logger.warning(f"[WARN] Telegram flood control: sleep {err.retry_after}s")
        await asyncio.sleep(float(err.retry_after))
        return
    if isinstance(err, BadRequest):
        if "query is too old" in str(err).lower():
            return
        ctx.logger.warning(f"[WARN] Telegram BadRequest: {err}")
        return
    if isinstance(err, Conflict):
        ctx.logger.warning("[WARN] Telegram getUpdates conflict (normal during redeploy overlap); retrying...")
        await asyncio.sleep(3.0)
        return
    if isinstance(err, (TimedOut, NetworkError)):
        ctx.logger.warning(f"[WARN] Telegram timeout/network hiccup: {err}")
        return
    ctx.logger.exception(f"[ERROR] Unhandled Telegram handler exception: {err}", exc_info=err)


def main():
    cfg = get_settings()
    logger = setup_logging()
    token = cfg.telegram_bot_token or os.environ["TELEGRAM_BOT_TOKEN"]
    db = get_db()
    ctx = AppContext(settings=cfg, db=db, logger=logger)
    notifier = TelegramNotifier(ctx)
    web_runner = None
    bg_tasks: list[asyncio.Task] = []

    def _loop_exception_handler(loop, context):
        exc = context.get("exception")
        msg = str(context.get("message", ""))
        if isinstance(exc, RuntimeError) and "unable to perform operation on <TCPTransport" in str(exc):
            return
        if "Fatal error on SSL protocol" in msg:
            return
        loop.default_exception_handler(context)

    async def _supervised_scraper():
        # Let Telegram set_my_commands & initial getUpdates connect before starting heavy fetch/check
        await asyncio.sleep(3)
        while True:
            try:
                await run_forever(
                    on_elite_found=None,
                    on_summary=notifier.on_summary,
                    on_new_country=notifier.on_new_country,
                    on_country_done=notifier.on_country_done,
                    on_day_reset=notifier.on_day_reset,
                    on_source_change=notifier.on_source_change,
                    on_hourly_report=notifier.on_hourly_report,
                    on_send_batch=notifier.send_owner_batch,
                    on_auth_found=notifier.on_auth_proxies,
                )
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.exception(f"[ERROR] Scraper loop crashed ({e}), restarting in 5s…")
                await asyncio.sleep(5)

    async def post_init(application: Application):
        nonlocal web_runner
        asyncio.get_running_loop().set_exception_handler(_loop_exception_handler)
        ctx.app = application
        application.bot_data["ctx"] = ctx

        user_cmds = [
            BotCommand("start", "Open main menu"),
            BotCommand("check", "Test proxies live"),
            BotCommand("help", "Guide & proxy tier legend"),
            BotCommand("cancel", "Cancel current prompt"),
        ]
        try:
            await application.bot.set_my_commands(user_cmds, scope=BotCommandScopeDefault())
            if ctx.owner_id:
                owner_cmds = user_cmds + [
                    BotCommand("auth", "Open private Auth Vault"),
                    BotCommand("stats", "Live pool & country stats"),
                    BotCommand("postprogress", "Post progress to Log Group"),
                    BotCommand("broadcast", "Post announcement to Log Group"),
                    BotCommand("pause", "Pause background scraper"),
                    BotCommand("resume", "Resume background scraper"),
                ]
                await application.bot.set_my_commands(owner_cmds, scope=BotCommandScopeChat(ctx.owner_id))
        except Exception:
            pass

        try:
            web_runner = await start_web_server(get_live_metrics, port=cfg.port)
            logger.info(f"WEB: aiohttp status server listening on :{cfg.port}")
        except Exception as e:
            logger.warning(f"WEB: failed to start status server ({e})")

        bg_tasks.append(asyncio.create_task(_supervised_scraper()))
        bg_tasks.append(asyncio.create_task(run_rechecker_forever(logger)))
        bg_tasks.append(asyncio.create_task(run_weekly_archive_cleanup_forever(ctx, logger)))

    async def post_shutdown(_application: Application):
        for t in bg_tasks:
            t.cancel()
        if bg_tasks:
            await asyncio.gather(*bg_tasks, return_exceptions=True)
        if web_runner is not None:
            await web_runner.cleanup()
        db.close()

    app = (
        Application.builder()
        .token(token)
        .concurrent_updates(8)
        .connection_pool_size(16)
        .connect_timeout(20.0)
        .read_timeout(30.0)
        .write_timeout(30.0)
        .pool_timeout(20.0)
        .get_updates_connection_pool_size(4)
        .get_updates_connect_timeout(20.0)
        .get_updates_read_timeout(35.0)
        .get_updates_write_timeout(20.0)
        .get_updates_pool_timeout(20.0)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )
    app.bot_data["ctx"] = ctx
    ctx.app = app
    app.add_error_handler(_error_handler)

    private_only = filters.ChatType.PRIVATE
    app.add_handler(CommandHandler("start", start_cmd, filters=private_only))
    app.add_handler(CommandHandler("help", help_cmd, filters=private_only))
    app.add_handler(CommandHandler("cancel", cancel_cmd, filters=private_only))
    app.add_handler(CommandHandler("check", check_cmd, filters=private_only))
    app.add_handler(CommandHandler("auth", auth_cmd, filters=private_only))
    app.add_handler(CommandHandler("postprogress", postprogress_cmd, filters=private_only))
    app.add_handler(CommandHandler("broadcast", broadcast_cmd, filters=private_only))
    app.add_handler(CommandHandler("stats", stats_cmd, filters=private_only))
    app.add_handler(CommandHandler("pause", pause_cmd, filters=private_only))
    app.add_handler(CommandHandler("resume", resume_cmd, filters=private_only))
    app.add_handler(CallbackQueryHandler(_button_router))
    app.add_handler(MessageHandler(private_only & filters.TEXT & ~filters.COMMAND, text_handler))
    app.add_handler(MessageHandler(private_only & filters.Document.ALL, document_handler))
    app.add_handler(MessageHandler(filters.UpdateType.CHANNEL_POST & filters.Document.ALL, channel_document_handler))

    app.run_polling(drop_pending_updates=True, bootstrap_retries=-1, timeout=10)
