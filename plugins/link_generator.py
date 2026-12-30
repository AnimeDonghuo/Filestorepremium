import asyncio
import logging
import re
import aiohttp
from pyrogram import Client, filters

log = logging.getLogger(__name__)
from pyrogram.types import Message, InlineKeyboardMarkup
from database import db
from utils.filters import admin_filter
from utils.helpers import (
    extract_title_name, extract_season_episode, extract_ep_total, extract_quality, slugify,
    quality_sort_key, quality_from_height, parse_db_link,
)
from utils.anime_api import fetch_anime_info, format_auto_post, format_minimal_post
from utils.post_kb import post_kb
from utils.delivery import deliver_post
from utils.guard import db_guard

# Waiting for missing donghua poster from admin: user_id -> pending post payload
_WAITING_POSTER: dict[int, dict] = {}

_SEPARATOR = "────────────────────"


def _extract_msg_id(text: str) -> int | None:
    m = re.search(r"t\.me/(?:c/\d+|[A-Za-z0-9_]+)/(\d+)", text)
    if m:
        return int(m.group(1))
    if text.strip().isdigit():
        return int(text.strip())
    return None


def _get_media_name(msg: Message) -> str:
    # Prefer the real description/caption — it carries the anime name,
    # season and episode. Fall back to the filename only when there is none.
    cap = (msg.caption or "").strip()
    if cap:
        return cap.splitlines()[0]
    if msg.document and msg.document.file_name:
        return msg.document.file_name
    if msg.video and msg.video.file_name:
        return msg.video.file_name
    if msg.audio and msg.audio.file_name:
        return msg.audio.file_name
    return "Untitled Release"


def _sorted_qualities(qs: list[str]) -> list[str]:
    return sorted(set(q for q in qs if q), key=quality_sort_key)


def _quality_from_msg(msg: Message) -> str:
    """Quality for one file: from the name/caption first, then actual metadata."""
    if msg is None:
        return ""
    q = extract_quality(_get_media_name(msg))
    if q:
        return q
    # Actual file metadata — no download needed.
    try:
        if msg.video and getattr(msg.video, "height", None):
            return quality_from_height(msg.video.height)
        if msg.photo and getattr(msg.photo, "height", None):
            return quality_from_height(msg.photo.height)
        if msg.document and getattr(msg.document, "height", None):
            return quality_from_height(msg.document.height)
    except Exception:
        pass
    return ""


def _minimal_caption(title: str, season: str, ep: str, quality: str, powered_by: str, audio: str = "Chinese | Eng Sub", ep_total: str = "") -> str:
    """Same layout as format_auto_post — used when the API has no info for the release."""
    return format_minimal_post(title, season, ep, quality, powered_by, audio, ep_total=ep_total)


def _build_kb(code: str, qualities: list[str], link: str) -> InlineKeyboardMarkup:
    """Keyboard for the post-creation message.

    Every known quality gets its own button (two per row, ascending);
    the owner row (Post to All Channels / Share Inline) goes below.
    """
    return post_kb(code, qualities, link, extra_owner_row=True)


async def _download_cover(url: str) -> bytes | None:
    """Best-effort download of the API cover image (poster). Returns bytes or None."""
    if not url:
        return None
    try:
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=30),
            headers={"User-Agent": "FileStorePremium/api"},
        ) as session:
            async with session.get(url) as resp:
                if resp.status != 200:
                    log.warning("poster download HTTP %s for %s", resp.status, url)
                    return None
                data = await resp.read()
                if len(data) < 200 or len(data) > 12 * 1024 * 1024:
                    log.warning("poster download rejected (size %s) for %s", len(data), url)
                    return None
                return data
    except Exception as e:
        log.warning("poster download failed for %s: %s", url, e)
        return None


async def _post_artifacts(client: Client, message: Message, payload: dict, photo_file_id: str | None = None):
    """Save the post to the DB and build (code, link, keyboard, caption)."""
    qualities = payload.get("qualities") or []
    code = await db.save_post({
        "db_channel_id": payload["db_channel_id"],
        "msg_ids": payload["msg_ids"],
        "title": payload["title"],
        "title_slug": payload["slug"],
        "post_caption": payload["caption"],
        "post_photo": photo_file_id or payload.get("cover", ""),
        "aliases": payload.get("aliases") or [],
        "season": payload.get("season") or "",
        "ep": payload.get("ep") or "",
        "ep_total": payload.get("ep_total") or "",
        "quality": payload.get("quality") or "",
        "qualities": qualities,
        "msg_qualities": payload.get("msg_qualities") or {},
        "latest_season": payload.get("latest_season") or "",
        "episodes": payload.get("episodes"),
        "anilist_id": payload.get("anilist_id"),
        "mal_id": payload.get("mal_id"),
        "vip": bool(payload.get("vip")),
    })
    link = f"https://t.me/{client.me.username}?start={code}"
    kb = _build_kb(code, qualities, link)
    caption = (
        f"{payload['caption']}\n\n"
        f"<b>Link:</b> <code>{link}</code>\n"
        f"<b>Inline Code:</b> <code>@{client.me.username} {code}</code>"
    )
    if payload.get("vip"):
        caption = "<b>🔒 VIP-only release — no ads, no verification</b>\n\n" + caption
    return code, link, kb, caption


async def _finalize_post(client: Client, message: Message, payload: dict, photo_file_id: str | None = None):
    code, link, kb, caption = await _post_artifacts(client, message, payload, photo_file_id)
    if photo_file_id:
        # Saved/manual poster — send as-is (fast path)
        try:
            await message.reply_photo(photo_file_id, caption=caption, reply_markup=kb)
            return
        except Exception:
            pass
    await message.reply_text(caption, reply_markup=kb)


async def _channel_powered_by(client: Client, db_channel_id: int) -> str:
    """Build the '🔗 Powered By @channel' footer — the store channel's username."""
    fallback = f"@{client.me.username}" if client.me else ""
    try:
        ch = await client.get_chat(db_channel_id)
        username = getattr(ch, "username", None)
        if username:
            return f"@{username}"
        return fallback
    except Exception:
        return fallback


async def _create_auto_post(
    client: Client,
    message: Message,
    db_channel_id: int,
    msg_ids: list[int],
    raw_name: str,
    msgs: list | None = None,
    ep_override: str = "",
    quality_override: str = "",
    vip: bool = False,
):
    base_name = extract_title_name(raw_name)
    season, ep = extract_season_episode(raw_name)
    ep_total = extract_ep_total(raw_name)
    if ep_override:
        ep = ep_override
        ep_total = "" if str(ep_override) == ep else ep_total

    # Per-file qualities, from the filename first, then actual file metadata.
    msg_qualities: dict[str, str] = {}
    if msgs:
        for mid, m in zip(msg_ids, msgs):
            q = _quality_from_msg(m)
            if q:
                msg_qualities[str(mid)] = q
    qualities = _sorted_qualities(list(msg_qualities.values()))
    if not qualities:
        fallback_q = quality_override or extract_quality(raw_name)
        if fallback_q:
            if len(msg_ids) == 1:
                # Single file — the fallback quality belongs to that file.
                msg_qualities[str(msg_ids[0])] = fallback_q
                qualities = [fallback_q]
            else:
                # Multi-file — keep it as a label only (files stay unlabeled).
                qualities = [fallback_q]
    quality_label = " | ".join(qualities)
    slug = slugify(base_name)
    powered_by = await _channel_powered_by(client, db_channel_id)

    # --- metadata from the API (always fetched — the saved poster is only the
    #     photo source, never a reason to drop the info block) ---
    info = await fetch_anime_info(base_name)
    latest_season = (info or {}).get("latest_season") or ""

    if info:
        # The file description name is used permanently — the API's English
        # title never replaces it (title / slug / caption all use it).
        title = base_name
        title_slug = slug
        synonyms = [slugify(s) for s in info.get("synonyms", []) if slugify(s)]
        all_aliases = list({slug, *synonyms})
        caption = format_auto_post(
            {**info, "title": base_name}, base_name,
            season=season,
            episode=ep,
            quality=quality_label,
            powered_by=powered_by,
            ep_total=ep_total,
        )
        cover = info.get("cover", "")
        anilist_id = info.get("anilist_id")
        mal_id = info.get("mal_id")
    else:
        # API missed — same shape as the usual info block, filename-derived
        title = base_name
        title_slug = slug
        all_aliases = [slug]
        caption = _minimal_caption(title, season, ep, quality_label, powered_by, ep_total=ep_total)
        cover = ""
        anilist_id = None
        mal_id = None

    # Saved poster lookup — base slug first, then API synonyms/anilist id.
    pic_doc = await db.find_pic(slug, aliases=all_aliases, anilist_id=anilist_id)

    # Metadata: filename season wins; otherwise the latest season from the API
    # (e.g. a full-series release post shows 'S7' / 'Season 7', not nothing).
    season_meta = season or latest_season
    if season_meta.startswith("Season "):
        season_meta = f"S{int(season_meta.split()[-1])}"

    payload = {
        "db_channel_id": db_channel_id,
        "msg_ids": msg_ids,
        "msg_qualities": msg_qualities,
        "qualities": qualities,
        "title": title,
        "slug": title_slug,
        "aliases": all_aliases,
        "caption": caption,
        "cover": cover,
        "anilist_id": anilist_id,
        "mal_id": mal_id,
        "season": season_meta,
        "ep": ep,
        "ep_total": ep_total,
        "quality": quality_label,
        "latest_season": latest_season,
        "episodes": info.get("episodes") if info else None,
        "vip": vip,
    }

    if pic_doc:
        # Auto-merge any newly discovered API synonyms as aliases
        await db.add_aliases(pic_doc["slug"], all_aliases)
        await _finalize_post(client, message, payload, pic_doc["file_id"])
        return

    # No saved poster — try the API cover (downloaded + saved).
    cover = payload.get("cover") or ""
    data = await _download_cover(cover) if cover else None
    if data:
        try:
            code, link, kb, caption = await _post_artifacts(client, message, payload)
            sent = await message.reply_photo(data, caption=caption, reply_markup=kb)
            try:
                fid = sent.photo.file_id if sent and sent.photo else None
                if fid:
                    await db.save_pic(
                        payload["slug"], payload["title"], fid,
                        aliases=payload.get("aliases") or [payload["slug"]],
                        anilist_id=payload.get("anilist_id"),
                        mal_id=payload.get("mal_id"),
                    )
            except Exception:
                pass
            return
        except Exception:
            pass

    # No poster found anywhere — ask the user to send one instead of posting
    # as bare text. The post is finalised when they reply with a photo
    # (or force it out with /skip).
    _WAITING_POSTER[message.from_user.id] = payload
    await message.reply_text(
        f"🖼 <b>No poster found</b> for <b>{payload['title']}</b>.\n\n"
        "Send a poster photo now and I'll post with it — or send <code>/skip</code> to post as plain text."
    )


@Client.on_message(filters.photo & filters.private & admin_filter, group=1)
@db_guard
async def handle_waiting_poster(client: Client, message: Message):
    uid = message.from_user.id
    if uid not in _WAITING_POSTER:
        return
    payload = _WAITING_POSTER.pop(uid)
    fid = message.photo.file_id
    await db.save_pic(
        payload["slug"],
        payload["title"],
        fid,
        aliases=payload["aliases"],
        anilist_id=payload.get("anilist_id"),
        mal_id=payload.get("mal_id"),
    )
    await _finalize_post(client, message, payload, fid)


@Client.on_message(filters.command("skip") & filters.private & admin_filter)
@db_guard
async def skip_poster_cmd(client: Client, message: Message):
    uid = message.from_user.id
    if uid not in _WAITING_POSTER:
        await message.reply_text("Nothing waiting for a poster.")
        return
    payload = _WAITING_POSTER.pop(uid)
    await _finalize_post(client, message, payload, None)


@Client.on_message(filters.command("genlink") & filters.private & admin_filter)
@db_guard
async def genlink_cmd(client: Client, message: Message):
    if message.reply_to_message:
        source = message.reply_to_message
        raw_name = _get_media_name(source)
        # If the replied file lives in a known DB channel — reference it directly
        # instead of copying it into the primary one (no duplicate storage).
        channels = await db.get_db_channels()
        known_ids = {c["channel_id"] for c in channels}
        chat_id = source.chat.id if source.chat and source.chat.id else None
        if chat_id and chat_id in known_ids:
            await _create_auto_post(client, message, chat_id, [source.id], raw_name, msgs=[source])
            return
        db_ch = await db.get_primary_db_channel()
        copied = await source.copy(db_ch)
        await _create_auto_post(client, message, db_ch, [copied.id], raw_name, msgs=[source])
        return
    if len(message.command) < 2:
        await message.reply_text("Reply to a file or use: <code>/genlink &lt;db_msg_link_or_id&gt;</code>")
        return
    mid = _extract_msg_id(message.command[1])
    if not mid:
        await message.reply_text("Invalid message link or ID.")
        return
    # Resolve the link's channel — the post should reference the DB the file
    # actually lives in, not always the primary one. Bare ids (no link) fall
    # back to the primary channel.
    link_chan = parse_db_link(message.command[1])[0]
    db_ch = link_chan if link_chan else await db.get_primary_db_channel()
    msg = await client.get_messages(db_ch, mid)
    raw_name = _get_media_name(msg) if msg else "Release"
    await _create_auto_post(client, message, db_ch, [mid], raw_name, msgs=[msg] if msg else None)


async def _run_batch(client: Client, message: Message, vip: bool = False):
    """Shared /batch + /vipbatch pipeline: one DB channel, one range.

    ``vip=True`` marks the post VIP-only — no free window, no ads/shortener;
    only VIP plan holders (and owners) can watch it.
    """
    cmd = "/vipbatch" if vip else "/batch"
    if len(message.command) < 3:
        await message.reply_text(f"Usage: <code>{cmd} &lt;first_msg_id_or_link&gt; &lt;last_msg_id_or_link&gt;</code>")
        return
    first_chan, first_id = parse_db_link(message.command[1])
    last_chan, last_id = parse_db_link(message.command[2])
    if not first_id:
        first_id = _extract_msg_id(message.command[1])
    if not last_id:
        last_id = _extract_msg_id(message.command[2])
    if not first_id or not last_id or first_id > last_id:
        await message.reply_text("Invalid message range.")
        return
    # A batch spread over two different DB channels — refuse with guidance
    # (one batch = one DB channel; run one batch per channel).
    if first_chan and last_chan and first_chan != last_chan:
        await message.reply_text(
            "These files look like they live in two different DB channels.\n"
            f"A batch spans one DB channel only — run one {cmd} per channel."
        )
        return
    # Same channel (or no links — bare ids) — first link wins, bare ids fall back to primary.
    if first_chan:
        db_ch = first_chan
    elif last_chan:
        db_ch = last_chan
    else:
        db_ch = await db.get_primary_db_channel()
    msg_ids = list(range(first_id, last_id + 1))

    # Speed: analyze the first file; per-file qualities from name or metadata.
    async def _safe_get(mid):
        try:
            m = await client.get_messages(db_ch, mid)
            return m if m and not m.empty else None
        except Exception:
            return None
    raw_msgs = await asyncio.gather(*[_safe_get(mid) for mid in msg_ids])
    msgs = [m for m in raw_msgs]  # keep slots aligned with msg_ids
    first = raw_msgs[0] if raw_msgs else None
    raw_name = _get_media_name(first) if first else "Batch Release"
    _, ep = extract_season_episode(raw_name)

    await _create_auto_post(
        client, message, db_ch, msg_ids, raw_name,
        msgs=msgs,
        ep_override=ep or None,
        vip=vip,
    )


@Client.on_message(filters.command(["batch", "nbatch"]) & filters.private & admin_filter)
@db_guard
async def batch_cmd(client: Client, message: Message):
    await _run_batch(client, message, vip=False)


@Client.on_message(filters.command("vipbatch") & filters.private & admin_filter)
@db_guard
async def vipbatch_cmd(client: Client, message: Message):
    await _run_batch(client, message, vip=True)


@Client.on_message(filters.command("custom_batch") & filters.private & admin_filter)
@db_guard
async def custom_batch_cmd(client: Client, message: Message):
    if len(message.command) < 2:
        await message.reply_text(
            "Usage: <code>/custom_batch &lt;msg_id_or_link&gt; [more…]</code>\n"
            "Example: <code>/custom_batch 101 105 110</code>\n"
            "Post files by their IDs in any order — qualities are grouped automatically."
        )
        return
    # Resolve each arg to its DB channel — URLs pin files to the DB they
    # live in; bare ids default to the primary channel.
    primary_ch = await db.get_primary_db_channel()

    resolved: list[tuple[int, int]] = []   # (msg_id, channel_id)
    for x in message.command[1:]:
        cid, mid = parse_db_link(x)
        if not mid:
            mid = _extract_msg_id(x)
        if not mid:
            continue
        resolved.append((mid, cid or primary_ch))
    if not resolved:
        await message.reply_text("No valid message IDs provided.")
        return

    # One DB per command — a mix of channels is rejected (run one /custom_batch
    # per channel). Bare ids count as the primary channel.
    channels_in_use = {cid for _, cid in resolved}
    if len(channels_in_use) > 1:
        await message.reply_text(
            "These files live in two or more different DB channels.\n"
            "A custom batch spans one DB channel only — run one /custom_batch per channel."
        )
        return
    db_ch = next(iter(channels_in_use))

    msg_ids = list(dict.fromkeys(mid for mid, _ in resolved))  # dedupe, keep order

    async def _safe_get(mid):
        try:
            m = await client.get_messages(db_ch, mid)
            return m if m and not m.empty else None
        except Exception:
            return None

    raw_msgs = await asyncio.gather(*[_safe_get(mid) for mid in msg_ids])
    msgs = [m for m in raw_msgs]  # keep slots aligned with msg_ids
    first = raw_msgs[0] if raw_msgs else None
    raw_name = _get_media_name(first) if first else "Custom Batch"
    _, ep = extract_season_episode(raw_name)

    await _create_auto_post(
        client, message, db_ch, msg_ids, raw_name,
        msgs=msgs,
        ep_override=ep or None,
    )


@Client.on_message(
    filters.private & admin_filter & (filters.document | filters.video | filters.audio),
    group=3,
)
@db_guard
async def direct_file_upload(client: Client, message: Message):
    db_ch = await db.get_primary_db_channel()
    copied = await message.copy(db_ch)
    raw_name = _get_media_name(message)
    await _create_auto_post(client, message, db_ch, [copied.id], raw_name, msgs=[message])


@Client.on_callback_query(filters.regex(r"^qs:(.+):(.+)$"))
@db_guard
async def quality_button_cb(client: Client, query):
    code = query.matches[0].group(1)
    quality = query.matches[0].group(2)
    post = await db.get_post(code)
    if not post:
        await query.answer("Post not found.", show_alert=True)
        return
    await query.answer(f"🎬 Delivering only {quality} files…")
    await deliver_post(client, query.message, post, user=query.from_user, quality_filter=quality)
