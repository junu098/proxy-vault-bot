"""Clean notification service eliminating circular imports from scraper_worker."""

import asyncio
import io
from pathlib import Path

from telegram.constants import ParseMode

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


class TelegramNotifier:
    def __init__(self, ctx: AppContext):
        self.ctx = ctx

    async def send_owner_batch(self, filename: str, content: bytes, caption: str):
        if not self.ctx.owner_id or not self.ctx.app:
            return
        try:
            bio = io.BytesIO(content)
            bio.name = filename
            await self.ctx.app.bot.send_document(
                chat_id=self.ctx.owner_id, document=bio, filename=filename, caption=caption
            )
        except Exception:
            pass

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
        sent_any = False
        for cid in targets:
            try:
                await self.ctx.app.bot.send_message(chat_id=cid, text=msg_text, parse_mode=ParseMode.HTML)
                if len(items) > 2:
                    bio = io.BytesIO(payload)
                    bio.name = f"auth_new_{len(items)}.txt"
                    await self.ctx.app.bot.send_document(
                        chat_id=cid, document=bio, filename=bio.name,
                        caption=f"🔒 {len(items)} new authenticated proxies",
                    )
                sent_any = True
            except Exception:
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

        sent_any = False
        try:
            if log_cid:
                await self.ctx.app.bot.send_message(
                    chat_id=log_cid, text="\n".join(lines), parse_mode=ParseMode.HTML
                )
                sent_any = True
            if file_cid:
                tmp_dir = Path("data") / "tmp_deliver"
                tmp_dir.mkdir(parents=True, exist_ok=True)
                present_cats = sorted({k.split("/", 1)[0] for k, c in summary["counts"].items() if c > 0})
                for cat in present_cats:
                    out_name = f"{day_str}_{cat}.txt"
                    out_path = tmp_dir / out_name
                    count = await asyncio.to_thread(export_category_txt, day_str, cat, out_path)
                    if count <= 0:
                        continue
                    try:
                        with open(out_path, "rb") as fh:
                            sent_msg = await self.ctx.app.bot.send_document(
                                chat_id=file_cid, document=fh, filename=out_name,
                                caption=f"📦 {cat} — {count} verified proxies ({day_str})",
                            )
                        sent_any = True
                        if sent_msg and sent_msg.document:
                            await asyncio.to_thread(
                                register_channel_archive, sent_msg.document.file_id, cat, day_str, count, out_name
                            )
                    finally:
                        out_path.unlink(missing_ok=True)
                    await asyncio.sleep(1.5)
            return sent_any
        except Exception as e:
            self.ctx.logger.error(f"[NOTIFY_SUMMARY ERROR] {type(e).__name__}: {e}")
            return sent_any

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
