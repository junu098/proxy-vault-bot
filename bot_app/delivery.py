"""Proxy delivery & Archive Channel fallback with per-user lock to prevent TOCTOU quota bypass."""

import asyncio
import io
import re
import uuid
from pathlib import Path

from telegram.constants import ParseMode

from bot_app.constants import esc, friendly_country, friendly_proto, friendly_tier, safe_edit, safe_reply
from bot_app.context import AppContext
from checker_v2 import proxy_proto
from scraper_worker import (
    get_channel_archive_entries,
    get_proxies_for_user,
    get_user_remaining,
    record_user_usage,
)


async def fetch_proxies_with_channel_fallback(
    ctx: AppContext,
    uid: int,
    owner: bool,
    limit: int,
    country: str | None = None,
    category: str | None = None,
    proto: str | None = None,
    speed: str | None = None,
) -> tuple[list[str], str | None, int]:
    proxies, note, elite_used = await asyncio.to_thread(
        get_proxies_for_user, uid, owner, limit, country, category, proto, speed, False
    )
    if len(proxies) >= limit or country not in (None, "", "ALL") or speed == "fast" or not ctx.app:
        return proxies, note, elite_used

    if not owner:
        rem_total, rem_elite = await asyncio.to_thread(get_user_remaining, uid)
        rem_total -= len(proxies)
        rem_elite -= elite_used
        if rem_total <= 0 or (category == "ELITE-RESIDENTIAL" and rem_elite <= 0):
            return proxies, note, elite_used
        max_extra = min(limit - len(proxies), rem_total)
        if category == "ELITE-RESIDENTIAL":
            max_extra = min(max_extra, rem_elite)
    else:
        rem_elite = limit
        max_extra = limit - len(proxies)

    if max_extra <= 0:
        return proxies, note, elite_used

    entries = await asyncio.to_thread(get_channel_archive_entries, category)
    if not entries:
        return proxies, note, elite_used

    seen = set(proxies)
    extra: list[str] = []
    elite_extra = 0
    tmp_dir = Path("data") / "tmp_channel_dl"
    tmp_dir.mkdir(parents=True, exist_ok=True)

    for entry in entries:
        if len(extra) >= max_extra:
            break
        file_id = entry.get("file_id")
        entry_cat = entry.get("category", "")
        if not owner and entry_cat == "ELITE-RESIDENTIAL" and (rem_elite - elite_extra) <= 0:
            continue

        tmp_file = tmp_dir / f"dl_{uid}_{uuid.uuid4().hex}_{entry_cat}.txt"
        try:
            tg_file = await ctx.app.bot.get_file(file_id)
            await tg_file.download_to_drive(custom_path=str(tmp_file))
            raw_text = await asyncio.to_thread(tmp_file.read_text, "utf-8", "ignore")
            for line in raw_text.splitlines():
                p = line.strip()
                # Defense-in-depth: skip comments and never leak user:pass proxies into public delivery
                if not p or p.startswith("#") or "@" in p.split("://", 1)[-1] or p in seen:
                    continue
                if proto and proto != "any" and proxy_proto(p) != proto.lower():
                    continue
                if not owner and entry_cat == "ELITE-RESIDENTIAL" and (rem_elite - elite_extra) <= 0:
                    break
                seen.add(p)
                extra.append(p)
                if entry_cat == "ELITE-RESIDENTIAL":
                    elite_extra += 1
                if len(extra) >= max_extra:
                    break
        except Exception as e:
            ctx.logger.warning(f"[CHANNEL_FALLBACK ERROR] file_id={file_id} cat={entry_cat}: {type(e).__name__}: {e}")
            continue
        finally:
            tmp_file.unlink(missing_ok=True)

    if extra:
        proxies.extend(extra)
        elite_used += elite_extra
        src_note = f"☁️ Supplemented <b>{len(extra)}</b> from Archive Channel."
        note = f"{note}\n{src_note}" if note else src_note

    return proxies, note, elite_used


async def deliver_proxies(
    query_or_update,
    proxies: list[str],
    title: str,
    reply_markup=None,
    as_file: bool = False,
) -> bool:
    if not proxies:
        msg = f"{title}\n\nNo verified proxies match this filter yet. Try a broader filter or check back shortly."
        if hasattr(query_or_update, "edit_message_text"):
            await safe_edit(query_or_update, msg, parse_mode=ParseMode.HTML, reply_markup=reply_markup)
        else:
            await safe_reply(query_or_update.message, msg, parse_mode=ParseMode.HTML, reply_markup=reply_markup)
        return False

    if len(proxies) <= 30 and not as_file:
        body = esc("\n".join(proxies))
        text = f"{title} • <b>{len(proxies)}</b>\n\n<pre>{body}</pre>\n<i>Tap the box to copy all.</i>"
        if hasattr(query_or_update, "edit_message_text"):
            await safe_edit(query_or_update, text, parse_mode=ParseMode.HTML, reply_markup=reply_markup)
        else:
            await safe_reply(query_or_update.message, text, parse_mode=ParseMode.HTML, reply_markup=reply_markup)
        return True

    fname = f"proxies_{len(proxies)}.txt"
    bio = io.BytesIO("\n".join(proxies).encode("utf-8"))
    bio.name = fname
    plain_caption = re.sub(r"<[^>]+>", "", f"{title} — {len(proxies)} verified proxies")[:900]
    if hasattr(query_or_update, "message") and query_or_update.message:
        await query_or_update.message.reply_document(
            document=bio, filename=fname, caption=plain_caption, reply_markup=reply_markup
        )
    else:
        await query_or_update.reply_document(
            document=bio, filename=fname, caption=plain_caption, reply_markup=reply_markup
        )
    if hasattr(query_or_update, "edit_message_text"):
        try:
            await safe_edit(
                query_or_update,
                f"✅ Sent <code>{fname}</code> ({len(proxies)} proxies) below.",
                parse_mode=ParseMode.HTML,
                reply_markup=reply_markup,
            )
        except Exception:
            # Document was already delivered; never skip quota deduction if the status edit fails
            pass
    return True


async def deliver_and_commit(
    ctx: AppContext,
    query_or_update,
    uid: int,
    owner: bool,
    limit: int,
    country: str | None,
    tier: str,
    proto: str | None,
    speed: str | None,
    reply_markup,
):
    async with ctx.get_user_lock(uid):
        proxies, note, elite_used = await fetch_proxies_with_channel_fallback(
            ctx, uid, owner, limit, country, tier, proto, speed
        )
        if note and not proxies:
            if hasattr(query_or_update, "edit_message_text"):
                await safe_edit(query_or_update, note, parse_mode=ParseMode.HTML, reply_markup=reply_markup)
            else:
                await safe_reply(query_or_update.message, note, parse_mode=ParseMode.HTML, reply_markup=reply_markup)
            return

        title = f"{friendly_country(country)} · <b>{friendly_tier(tier)}</b> · {esc(friendly_proto(proto))}"
        if speed == "fast":
            title += " · ⚡ Fast"
        if note:
            title += f"\n{note}"

        delivered = await deliver_proxies(query_or_update, proxies, title, reply_markup=reply_markup)
        if delivered and proxies and not owner:
            await asyncio.to_thread(record_user_usage, uid, len(proxies), elite_used)
