"""Clean notification service eliminating circular imports from scraper_worker."""

import asyncio
import io
from pathlib import Path

from telegram.constants import ParseMode
from telegram.error import NetworkError, RetryAfter, TimedOut

from bot_app.constants import esc
from bot_app.context import AppContext
from config import utc_today_str
from scraper_worker import (
    country_stats,
    export_category_txt,
    get_auth_notify_mode,
    get_max_limits,
    register_channel_archive,
)
from sources_pkg import flag_emoji


_MAX_ARCHIVE_CHUNK_BYTES = 10 * 1024 * 1024


def _split_file_chunks(src_path: Path, base_stem: str, max_bytes: int = _MAX_ARCHIVE_CHUNK_BYTES) -> list[tuple[Path, str, int]]:
    """Splits a large .txt export into <= max_bytes line-aligned chunks so Telegram get_file (20 MB limit) always works."""
    size = src_path.stat().st_size if src_path.exists() else 0
    if size <= max_bytes:
        with src_path.open("rb") as fh:
            lines = sum(1 for _ in fh)
        return [(src_path, f"{base_stem}.txt", lines)]

    chunks: list[tuple[Path, str, int]] = []
    part_idx = 1
    cur_lines: list[bytes] = []
    cur_bytes = 0
    with src_path.open("rb") as fh:
        for line in fh:
            if cur_lines and cur_bytes + len(line) > max_bytes:
                out_name = f"{base_stem}_part{part_idx}.txt"
                out_p = src_path.parent / out_name
                out_p.write_bytes(b"".join(cur_lines))
                chunks.append((out_p, out_name, len(cur_lines)))
                part_idx += 1
                cur_lines = []
                cur_bytes = 0
            cur_lines.append(line)
            cur_bytes += len(line)
    if cur_lines:
        out_name = f"{base_stem}_part{part_idx}.txt"
        out_p = src_path.parent / out_name
        out_p.write_bytes(b"".join(cur_lines))
        chunks.append((out_p, out_name, len(cur_lines)))
    return chunks


class TelegramNotifier:
    def __init__(self, ctx: AppContext):
        self.ctx = ctx

    async def _send_document_with_retry(self, chat_id, doc_path: Path, filename: str, caption: str):
        attempt = 0
        while True:
            attempt += 1
            try:
                with open(doc_path, "rb") as fh:
                    return await self.ctx.app.bot.send_document(
                        chat_id=chat_id,
                        document=fh,
                        filename=filename,
                        caption=caption,
                        connect_timeout=30.0,
                        read_timeout=120.0,
                        write_timeout=120.0,
                        pool_timeout=30.0,
                    )
            except RetryAfter as e:
                wait = max(1.0, float(e.retry_after) + 1.0)
                self.ctx.logger.warning(
                    f"[UPLOAD_RETRY] {filename} attempt {attempt} flood-controlled; retrying in {wait:.0f}s"
                )
                await asyncio.sleep(wait)
            except (TimedOut, NetworkError) as e:
                wait = min(30.0, 3.0 * attempt)
                self.ctx.logger.warning(
                    f"[UPLOAD_RETRY] {filename} attempt {attempt} failed ({type(e).__name__}); retrying in {wait:.0f}s"
                )
                await asyncio.sleep(wait)

    async def send_owner_batch(self, filename: str, content: bytes, caption: str) -> bool:
        if not self.ctx.owner_id or not self.ctx.app:
            return False
        try:
            bio = io.BytesIO(content)
            bio.name = filename
            await self.ctx.app.bot.send_document(
                chat_id=self.ctx.owner_id,
                document=bio,
                filename=filename,
                caption=caption,
                connect_timeout=30.0,
                read_timeout=120.0,
                write_timeout=120.0,
                pool_timeout=30.0,
            )
            return True
        except Exception as e:
            self.ctx.logger.warning(f"[NOTIFY_OWNER_BATCH ERROR] {filename}: {type(e).__name__}: {e}")
            return False

    async def on_new_country(self, code: str):
        cid = self.ctx.log_group_id
        if not cid or not self.ctx.app:
            return
        try:
            await self.ctx.app.bot.send_message(
                chat_id=cid,
                text=f"🌍 New country unlocked: {flag_emoji(code)} <b>{esc(code)}</b>",
                parse_mode=ParseMode.HTML,
            )
        except Exception:
            pass

    async def on_country_done(self, code: str):
        cid = self.ctx.log_group_id
        if not cid or not self.ctx.app:
            return
        s = country_stats(code)
        max_total, max_elite = get_max_limits()
        try:
            await self.ctx.app.bot.send_message(
                chat_id=cid,
                text=(
                    f"✅ {flag_emoji(code)} <b>{esc(code)}</b> reached daily cap "
                    f"(<code>{s['total']}/{max_total}</code> total, <code>{s['elite']}/{max_elite}</code> elite)."
                ),
                parse_mode=ParseMode.HTML,
            )
        except Exception:
            pass

    async def on_day_reset(self, new_date: str):
        if not self.ctx.owner_id or not self.ctx.app:
            return
        try:
            await self.ctx.app.bot.send_message(
                chat_id=self.ctx.owner_id,
                text=f"🗓️ Daily UTC counters reset for <b>{esc(new_date)}</b>.",
                parse_mode=ParseMode.HTML,
            )
        except Exception:
            pass

    async def on_hourly_report(self, report: dict):
        if not self.ctx.owner_id or not self.ctx.app:
            return
        text = (
            f"⏱️ <b>Hourly Digest</b> (<code>{esc(report['hour'])} UTC</code>)\n"
            f"• Added this hour: <code>{report['hour_scraped']}</code>\n"
            f"• Alive today: <code>{report['total_today']}</code> (<code>{report['elite_today']}</code> elite residential)\n"
            f"• Active countries: <code>{report['countries']}</code>"
        )
        try:
            await self.ctx.app.bot.send_message(
                chat_id=self.ctx.owner_id, text=text, parse_mode=ParseMode.HTML
            )
        except Exception:
            pass

    async def on_auth_proxies(self, items: list[dict]) -> bool:
        mode = get_auth_notify_mode()
        if mode == "off" or not items or not self.ctx.app:
            return False
        send_dm = mode in ("dm", "both") and bool(self.ctx.owner_id)
        send_ch = mode in ("channel", "both") and bool(self.ctx.file_channel_id)
        if not send_dm and not send_ch:
            return False

        header = (
            f"🔐 <b>New Authenticated Proxies ({len(items)})</b>\n"
            "<i>Hidden from public user pools</i>\n\n"
        )
        lines = []
        for it in items[:20]:
            flag = flag_emoji(it.get("cc", "XX"))
            extra = f" · {esc(it['label'])}" if it.get("label") else ""
            lines.append(
                f"• {flag} <b>{esc(it.get('country', 'Unknown'))}</b> "
                f"(<code>{esc(it.get('proto', 'PROXY'))}</code>{extra})\n<code>{esc(it['proxy'])}</code>"
            )
        if len(items) > 20:
            lines.append(f"\n<i>…and {len(items) - 20} more in the attached file.</i>")
        msg_text = header + "\n".join(lines)
        payload = "\n".join(it["proxy"] for it in items).encode("utf-8")

        targets = ([self.ctx.owner_id] if send_dm else []) + ([self.ctx.file_channel_id] if send_ch else [])
        file_cid_str = str(self.ctx.file_channel_id or "")
        sent_any = False
        for cid in targets:
            try:
                notice_msg = await self.ctx.app.bot.send_message(chat_id=cid, text=msg_text, parse_mode=ParseMode.HTML)
                if file_cid_str and str(cid) == file_cid_str and notice_msg and getattr(notice_msg, "message_id", 0):
                    await asyncio.to_thread(
                        self.ctx.db.register_auth_channel_msg,
                        str(cid),
                        int(notice_msg.message_id),
                        "",
                        "notice",
                    )
                if len(items) > 2:
                    bio = io.BytesIO(payload)
                    bio.name = f"auth_new_{len(items)}.txt"
                    doc_msg = await self.ctx.app.bot.send_document(
                        chat_id=cid, document=bio, filename=bio.name,
                        caption=f"🔒 {len(items)} new authenticated proxies",
                    )
                    if file_cid_str and str(cid) == file_cid_str and doc_msg and getattr(doc_msg, "message_id", 0):
                        fid = doc_msg.document.file_id if getattr(doc_msg, "document", None) else ""
                        await asyncio.to_thread(
                            self.ctx.db.register_auth_channel_msg,
                            str(cid),
                            int(doc_msg.message_id),
                            fid,
                            "doc",
                        )
                sent_any = True
            except Exception as e:
                self.ctx.logger.warning(f"[NOTIFY_AUTH ERROR] chat_id={cid} {type(e).__name__}: {e}")
                continue
        return sent_any

    async def on_summary(self, summary: dict) -> bool:
        file_cid = self.ctx.file_channel_id
        log_cid = self.ctx.log_group_id
        if not self.ctx.app or (not file_cid and not log_cid):
            return False
        day_str = str(summary.get("date") or utc_today_str())
        lines = [f"📊 <b>Daily Scrape Summary — {esc(day_str)} (UTC)</b>\n"]
        lines.append(f"Countries tracked: <code>{len(summary['countries'])}</code>\n")
        for code, s in sorted(summary["country_stats"].items()):
            lines.append(
                f"• {flag_emoji(code)} {esc(code)}: <code>{s['total']}</code> total, <code>{s['elite']}</code> elite"
            )
        if len(lines) > 52:
            lines = lines[:52] + [f"\n<i>…and {len(summary['country_stats']) - 50} more countries.</i>"]

        log_ok = False
        if log_cid:
            try:
                await self.ctx.app.bot.send_message(
                    chat_id=log_cid, text="\n".join(lines), parse_mode=ParseMode.HTML
                )
                log_ok = True
            except Exception as e:
                self.ctx.logger.error(f"[NOTIFY_SUMMARY LOG_GROUP ERROR] {type(e).__name__}: {e}")

        present_cats = sorted({k.split("/", 1)[0] for k, c in summary["counts"].items() if c > 0})
        if file_cid and present_cats:
            tmp_dir = Path("data") / "tmp_deliver"
            tmp_dir.mkdir(parents=True, exist_ok=True)
            uploaded_files = 0
            failed_files = 0
            for cat in present_cats:
                base_stem = f"{day_str}_{cat}"
                out_path = tmp_dir / f"{base_stem}.txt"
                chunks: list[tuple[Path, str, int]] = []
                try:
                    count = await asyncio.to_thread(export_category_txt, day_str, cat, out_path)
                    if count <= 0:
                        continue
                    chunks = await asyncio.to_thread(_split_file_chunks, out_path, base_stem)
                    total_parts = len(chunks)
                    for idx, (chunk_path, chunk_name, chunk_lines) in enumerate(chunks, 1):
                        part_suffix = f" (part {idx}/{total_parts})" if total_parts > 1 else ""
                        try:
                            sent_msg = await self._send_document_with_retry(
                                file_cid, chunk_path, chunk_name,
                                f"📦 {cat} — {chunk_lines} verified proxies ({day_str}){part_suffix}",
                            )
                            uploaded_files += 1
                            if sent_msg and sent_msg.document:
                                await asyncio.to_thread(
                                    register_channel_archive,
                                    sent_msg.document.file_id,
                                    cat,
                                    day_str,
                                    chunk_lines,
                                    chunk_name,
                                    int(getattr(sent_msg, "message_id", 0) or 0),
                                    str(file_cid),
                                )
                        except Exception as e:
                            failed_files += 1
                            self.ctx.logger.error(f"[NOTIFY_SUMMARY FILE_CHANNEL ERROR] file={chunk_name} {type(e).__name__}: {e}")
                        await asyncio.sleep(1.5)
                except Exception as e:
                    failed_files += 1
                    self.ctx.logger.error(f"[NOTIFY_SUMMARY FILE_CHANNEL ERROR] cat={cat} {type(e).__name__}: {e}")
                finally:
                    for chunk_path, _, _ in chunks:
                        chunk_path.unlink(missing_ok=True)
                    out_path.unlink(missing_ok=True)
            return failed_files == 0 and uploaded_files > 0

        if file_cid and not present_cats:
            self.ctx.logger.info(f"[NOTIFY_SUMMARY] No proxies found to upload for {day_str}")
        return log_ok

    async def on_source_change(self, change: dict):
        if not self.ctx.owner_id or not self.ctx.app:
            return
        try:
            if not change["now_ok"] and change["was_ok"]:
                text = f"⚠️ Source offline: <code>{esc(change['name'])}</code> ({esc(change.get('error') or 'error')})"
            elif change["now_ok"] and not change["was_ok"]:
                text = f"✅ Source recovered: <code>{esc(change['name'])}</code> (<code>{change['count']}</code> proxies)"
            else:
                return
            await self.ctx.app.bot.send_message(
                chat_id=self.ctx.owner_id, text=text, parse_mode=ParseMode.HTML
            )
        except Exception:
            pass
