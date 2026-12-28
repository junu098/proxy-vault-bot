"""Weekly & manual Archive Channel cleanup: download, re-check, upload combined files, then delete old ones."""

import asyncio
import logging
import time
import uuid
from pathlib import Path

from telegram.constants import ParseMode
from telegram.error import BadRequest, RetryAfter

from bot_app.constants import esc
from bot_app.context import AppContext
from bot_app.notifications import TelegramNotifier, _split_file_chunks
from checker_v2 import check_stream_async
from config import DATA_DIR, utc_today_str
from worker_pkg import (
    delete_channel_archive_entries,
    get_all_channel_archive_entries,
    register_channel_archive,
)

CLEANUP_INTERVAL_SECONDS = 7 * 24 * 60 * 60  # 1 week
_LAST_CLEANUP_SETTING_KEY = "last_archive_cleanup_ts"
_TMP_CLEANUP_DIR = DATA_DIR / "tmp_cleanup"

_cleanup_lock = asyncio.Lock()


def is_cleanup_running() -> bool:
    return _cleanup_lock.locked()


def _get_last_cleanup_ts(ctx: AppContext) -> float:
    try:
        return float(ctx.db.get_setting(_LAST_CLEANUP_SETTING_KEY, 0.0) or 0.0)
    except Exception:
        return 0.0


def _set_last_cleanup_ts(ctx: AppContext, ts: float):
    try:
        ctx.db.set_setting(_LAST_CLEANUP_SETTING_KEY, float(ts))
    except Exception as e:
        ctx.logger.warning(f"[ARCHIVE_CLEANUP] failed to persist last cleanup timestamp: {e}")


async def _delete_message_with_retry(bot, chat_id: str | int, message_id: int, logger: logging.Logger) -> bool:
    for attempt in range(2):
        try:
            await bot.delete_message(chat_id=chat_id, message_id=message_id)
            return True
        except RetryAfter as e:
            if attempt == 0:
                await asyncio.sleep(float(e.retry_after) + 0.5)
                continue
            logger.warning(f"[ARCHIVE_CLEANUP] RetryAfter deleting msg={message_id}: {e}")
            return False
        except BadRequest as e:
            # Message was already deleted or too old to delete via Bot API
            logger.info(f"[ARCHIVE_CLEANUP] could not delete msg={message_id}: {e}")
            return False
        except Exception as e:
            logger.warning(f"[ARCHIVE_CLEANUP] delete msg={message_id} failed: {type(e).__name__}: {e}")
            return False
    return False


async def run_archive_cleanup(ctx: AppContext, reason: str = "manual") -> dict:
    """
    Downloads all tracked archive files from FILE_CHANNEL_ID, deduplicates & re-tests proxies,
    uploads combined alive-only files (<= 10 MB chunks), and ONLY if every new upload succeeds,
    deletes the previous messages from FILE_CHANNEL_ID and removes old rows from channel_archive.
    """
    if _cleanup_lock.locked():
        return {"status": "busy", "message": "Archive cleanup is already running."}

    async with _cleanup_lock:
        file_cid = ctx.file_channel_id
        if not ctx.app or not file_cid:
            return {"status": "no_channel", "message": "FILE_CHANNEL_ID is not configured."}

        logger = ctx.logger
        entries = await asyncio.to_thread(get_all_channel_archive_entries)
        if not entries:
            return {"status": "empty", "message": "No archived files tracked yet."}

        logger.info(f"[ARCHIVE_CLEANUP] starting ({reason}): {len(entries)} archived file(s)")
        _TMP_CLEANUP_DIR.mkdir(parents=True, exist_ok=True)
        unique_proxies: list[str] = []
        seen: set[str] = set()
        downloaded_files = 0
        download_errors = 0

        for entry in entries:
            file_id = entry.get("file_id")
            if not file_id:
                continue
            tmp_file = _TMP_CLEANUP_DIR / f"dl_{uuid.uuid4().hex}.txt"
            try:
                tg_file = await ctx.app.bot.get_file(file_id)
                await tg_file.download_to_drive(custom_path=str(tmp_file))
                raw_text = await asyncio.to_thread(tmp_file.read_text, "utf-8", "ignore")
                downloaded_files += 1
                for line in raw_text.splitlines():
                    p = line.strip()
                    if p and not p.startswith("#") and p not in seen:
                        seen.add(p)
                        unique_proxies.append(p)
            except Exception as e:
                download_errors += 1
                logger.warning(f"[ARCHIVE_CLEANUP] download failed file_id={file_id}: {type(e).__name__}: {e}")
            finally:
                tmp_file.unlink(missing_ok=True)

        if not unique_proxies:
            logger.warning("[ARCHIVE_CLEANUP] aborted: 0 proxies downloaded; old files kept untouched.")
            return {
                "status": "no_proxies",
                "downloaded_files": downloaded_files,
                "download_errors": download_errors,
                "message": "No proxies could be downloaded from archive; old files were kept.",
            }

        # Re-test all unique proxies and bucket alive results by their refreshed category
        alive_by_cat: dict[str, list[str]] = {}
        alive_seen: set[str] = set()

        async def _on_result(r: dict):
            label = r.get("label")
            p = r.get("proxy")
            if not p or not label or label == "DEAD" or p in alive_seen:
                return
            alive_seen.add(p)
            alive_by_cat.setdefault(label, []).append(p)

        checked_n, _ = await check_stream_async(unique_proxies, on_result=_on_result)
        total_alive = sum(len(v) for v in alive_by_cat.values())
        dead_removed = max(0, len(unique_proxies) - total_alive)

        if total_alive == 0:
            logger.warning(
                f"[ARCHIVE_CLEANUP] aborted: 0/{len(unique_proxies)} proxies alive (possible network issue); old files kept untouched."
            )
            return {
                "status": "no_alive",
                "downloaded_files": downloaded_files,
                "unique_proxies": len(unique_proxies),
                "checked": checked_n,
                "alive": 0,
                "deleted_old_messages": 0,
                "message": "0 alive proxies found during re-check; aborted safely and kept all old files.",
            }

        # Phase 1: Upload ALL new combined files BEFORE touching any old file
        day_str = utc_today_str()
        notifier = TelegramNotifier(ctx)
        uploaded_new: list[dict] = []
        failed_uploads = 0
        temp_paths: list[Path] = []

        try:
            for cat in sorted(alive_by_cat.keys()):
                proxies_list = sorted(alive_by_cat[cat])
                base_stem = f"{day_str}_combined_{cat}"
                src_path = _TMP_CLEANUP_DIR / f"{base_stem}.txt"
                temp_paths.append(src_path)
                await asyncio.to_thread(src_path.write_text, "\n".join(proxies_list), "utf-8")

                chunks = await asyncio.to_thread(_split_file_chunks, src_path, base_stem)
                for chunk_p, _, _ in chunks:
                    if chunk_p != src_path:
                        temp_paths.append(chunk_p)
                total_parts = len(chunks)

                for idx, (chunk_path, chunk_name, chunk_lines) in enumerate(chunks, 1):
                    part_suffix = f" (part {idx}/{total_parts})" if total_parts > 1 else ""
                    caption = f"🧹 Combined {cat} — {chunk_lines} alive proxies ({day_str}){part_suffix}"
                    try:
                        sent_msg = await notifier._send_document_with_retry(file_cid, chunk_path, chunk_name, caption)
                        if not sent_msg or not sent_msg.document:
                            failed_uploads += 1
                            logger.error(f"[ARCHIVE_CLEANUP] upload returned empty document for {chunk_name}")
                            continue
                        uploaded_new.append({
                            "file_id": sent_msg.document.file_id,
                            "category": cat,
                            "date": day_str,
                            "count": chunk_lines,
                            "filename": chunk_name,
                            "message_id": int(getattr(sent_msg, "message_id", 0) or 0),
                            "chat_id": str(file_cid),
                        })
                    except Exception as e:
                        failed_uploads += 1
                        logger.error(f"[ARCHIVE_CLEANUP] upload failed file={chunk_name}: {type(e).__name__}: {e}")
                    await asyncio.sleep(1.5)
        finally:
            for p in temp_paths:
                p.unlink(missing_ok=True)

        # Strict safety guarantee: if ANY new upload failed, keep ALL old files untouched!
        if failed_uploads > 0 or not uploaded_new:
            logger.error(
                f"[ARCHIVE_CLEANUP] upload incomplete (uploaded={len(uploaded_new)}, failed={failed_uploads}); "
                "keeping ALL old archive files untouched."
            )
            return {
                "status": "upload_failed",
                "downloaded_files": downloaded_files,
                "unique_proxies": len(unique_proxies),
                "alive": total_alive,
                "uploaded_files": len(uploaded_new),
                "failed_uploads": failed_uploads,
                "deleted_old_messages": 0,
                "message": (
                    f"Upload failed ({failed_uploads} error(s), {len(uploaded_new)} uploaded). "
                    "All previous archive files were KEPT safely."
                ),
            }

        # Register all newly uploaded combined files
        for item in uploaded_new:
            await asyncio.to_thread(
                register_channel_archive,
                item["file_id"],
                item["category"],
                item["date"],
                item["count"],
                item["filename"],
                item["message_id"],
                item["chat_id"],
            )

        # Phase 2: Now that every new file is uploaded & indexed, delete the old files
        new_msg_ids = {item["message_id"] for item in uploaded_new if item["message_id"] > 0}
        new_file_ids = {item["file_id"] for item in uploaded_new}
        old_file_ids = [e["file_id"] for e in entries if e.get("file_id") and e["file_id"] not in new_file_ids]

        deleted_msgs = 0
        delete_skipped = 0
        for e in entries:
            if e.get("file_id") in new_file_ids:
                continue
            mid = int(e.get("message_id") or 0)
            cid = str(e.get("chat_id") or file_cid)
            if mid <= 0 or mid in new_msg_ids:
                delete_skipped += 1
                continue
            ok = await _delete_message_with_retry(ctx.app.bot, cid, mid, logger)
            if ok:
                deleted_msgs += 1
            else:
                delete_skipped += 1
            await asyncio.sleep(0.35)

        removed_rows = await asyncio.to_thread(delete_channel_archive_entries, old_file_ids)
        await asyncio.to_thread(_set_last_cleanup_ts, ctx, time.time())

        result = {
            "status": "ok",
            "reason": reason,
            "downloaded_files": downloaded_files,
            "download_errors": download_errors,
            "unique_proxies": len(unique_proxies),
            "alive": total_alive,
            "dead_removed": dead_removed,
            "uploaded_files": len(uploaded_new),
            "deleted_old_messages": deleted_msgs,
            "delete_skipped": delete_skipped,
            "removed_archive_rows": removed_rows,
        }
        logger.info(
            f"[ARCHIVE_CLEANUP] done ({reason}): files={downloaded_files} unique={len(unique_proxies)} "
            f"alive={total_alive} dead={dead_removed} uploaded={len(uploaded_new)} deleted_msgs={deleted_msgs}"
        )
        return result


def format_cleanup_report(res: dict) -> str:
    st = res.get("status")
    if st != "ok":
        return f"⚠️ <b>Archive Cleanup</b>: {esc(res.get('message') or st or 'unknown')}"
    skipped_note = (
        f"\n• Old messages skipped (no message ID / >48h / missing): <code>{res['delete_skipped']}</code>"
        if res.get("delete_skipped")
        else ""
    )
    return (
        f"🧹 <b>Archive Cleanup Complete</b> (<code>{esc(res.get('reason', 'manual'))}</code>)\n\n"
        f"• Files downloaded: <code>{res['downloaded_files']}</code>\n"
        f"• Unique proxies checked: <code>{res['unique_proxies']}</code>\n"
        f"• Alive kept: <code>{res['alive']}</code>\n"
        f"• Dead removed: <code>{res['dead_removed']}</code>\n"
        f"• New combined files uploaded: <code>{res['uploaded_files']}</code>\n"
        f"• Old messages deleted: <code>{res['deleted_old_messages']}</code>"
        f"{skipped_note}"
    )


async def run_weekly_archive_cleanup_forever(ctx: AppContext, logger: logging.Logger):
    """Checks hourly and triggers archive cleanup & combine once every 7 days."""
    await asyncio.sleep(30)
    last_ts = await asyncio.to_thread(_get_last_cleanup_ts, ctx)
    if last_ts <= 0:
        # First boot: start the 7-day clock now instead of immediately re-testing on deploy
        await asyncio.to_thread(_set_last_cleanup_ts, ctx, time.time())
        logger.info("[ARCHIVE_CLEANUP] weekly timer initialized (next run in 7 days)")

    while True:
        try:
            await asyncio.sleep(3600)
            if not ctx.file_channel_id or not ctx.app:
                continue
            last_ts = await asyncio.to_thread(_get_last_cleanup_ts, ctx)
            if (time.time() - last_ts) >= CLEANUP_INTERVAL_SECONDS:
                res = await run_archive_cleanup(ctx, reason="weekly")
                if ctx.owner_id and res.get("status") not in ("empty", "busy", "no_channel"):
                    try:
                        await ctx.app.bot.send_message(
                            chat_id=ctx.owner_id,
                            text=format_cleanup_report(res),
                            parse_mode=ParseMode.HTML,
                        )
                    except Exception:
                        pass
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.warning(f"[ARCHIVE_CLEANUP] weekly loop error: {type(e).__name__}: {e}")
