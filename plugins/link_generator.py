import asyncio
import re
import aiohttp
from pyrogram import Client, filters
from pyrogram.types import Message, InlineKeyboardMarkup, InlineKeyboardButton
from database import db
from utils.filters import owner_filter
from utils.helpers import (
    extract_title_name, extract_season_episode, extract_quality, slugify,
    quality_sort_key, quality_from_height,
)
from utils.anime_api import fetch_anime_info, format_auto_post, format_minimal_post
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


def _minimal_caption(title: str, season: str, ep: str, quality: str, powered_by: str, audio: str = "Chinese | Eng Sub") -> str:
    """Same layout as format_auto_post — used when the API has no info for the release."""
    return format_minimal_post(title, season, ep, quality, powered_by, audio)


def _build_kb(code: str, qualities: list[str], link: str) -> InlineKeyboardMarkup:
    """Keyboard for the post-creation message.

    Mixed qualities  -> one button per quality (clicking delivers that quality only).
    Single quality / none -> one big Download / Watch button.
    """
    rows = []
    if len(qualities) > 1:
        row = []
        for q in qualities:
            row.append(InlineKeyboardButton(f"🎬 {q}", callback_data=f"qs:{code}:{q}"))
            if len(row) == 2:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
    else:
        rows.append([InlineKeyboardButton("⬇️ Download / Watch", url=link)])
    rows.append([
        InlineKeyboardButton("Post to All Channels", callback_data=f"post_all:{code}"),
        InlineKeyboardButton("Share Inline", switch_inline_query=code),
    ])
    return InlineKeyboardMarkup(rows)


async def _download_cover(url: str) -> bytes | None:
    """Best-effort download of the API cover image (poster). Returns bytes or None."""
    if not url:
        return None
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=25)) as session:
            async with session.get(url) as resp:
                if resp.status != 200:
                    return None
                data = await resp.read()
                if len(data) < 200 or len(data) > 12 * 1024 * 1024:
                    return None
                return data
    except Exception:
        return None


async def _save_and_send_pic(client: Client, message: Message, payload: dict, data: bytes, caption: str, reply_markup: InlineKeyboardMarkup):
    """Send the cover bytes as the poster, save the returned file_id for future posts."""
    sent = await message.reply_photo(data, caption=caption, reply_markup=reply_markup)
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
    return sent


async def _finalize_post(client: Client, message: Message, payload: dict, photo_file_id: str | None = None):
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
        "quality": payload.get("quality") or "",
        "qualities": qualities,
        "msg_qualities": payload.get("msg_qualities") or {},
        "latest_season": payload.get("latest_season") or "",
        "episodes": payload.get("episodes"),
        "anilist_id": payload.get("anilist_id"),
        "mal_id": payload.get("mal_id"),
    })
    link = f"https://t.me/{client.me.username}?start={code}"
    kb = _build_kb(code, qualities, link)
    caption = (
        f"{payload['caption']}\n\n"
        f"<b>Link:</b> <code>{link}</code>\n"
        f"<b>Inline Code:</b> <code>@{client.me.username} {code}</code>"
    )
    if photo_file_id:
        # Saved poster — send as-is (fast path)
        try:
            await message.reply_photo(photo_file_id, caption=caption, reply_markup=kb)
            return
        except Exception:
            pass
    elif payload.get("cover"):
        # API cover (URL) — download, send, and save the poster for future posts
        data = await _download_cover(payload["cover"])
        if data:
            try:
                await _save_and_send_pic(client, message, payload, data, caption, kb)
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
):
    base_name = extract_title_name(raw_name)
    season, ep = extract_season_episode(raw_name)
    if ep_override:
        ep = ep_override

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

    # --- saved poster FIRST (fast path, avoids a slow API fetch entirely) ---
    pic_doc = await db.find_pic(slug)
    # --- AniList API for metadata / info block (skipped when the saved poster
    #     gives everything we need — keeps the flow fast) ---
    info = None if pic_doc else await fetch_anime_info(base_name)
    latest_season = (info or {}).get("latest_season") or ""

    if info:
        title = info["title"]
        title_slug = slugify(title)
        synonyms = [slugify(s) for s in info.get("synonyms", []) if slugify(s)]
        all_aliases = list({slug, title_slug, *synonyms})
        caption = format_auto_post(
            info, base_name,
            season=season,
            episode=ep,
            quality=quality_label,
            powered_by=powered_by,
        )
        if not pic_doc:
            pic_doc = await db.find_pic(title_slug, aliases=all_aliases, anilist_id=info.get("anilist_id"))
        cover = info.get("cover", "")
        anilist_id = info.get("anilist_id")
        mal_id = info.get("mal_id")
    else:
        # API missed — same shape as the usual info block, filename-derived
        title = base_name
        title_slug = slug
        all_aliases = [slug]
        caption = _minimal_caption(title, season, ep, quality_label, powered_by)
        if not pic_doc:
            pic_doc = await db.find_pic(slug)
        cover = ""
        anilist_id = None
        mal_id = None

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
        "quality": quality_label,
        "latest_season": latest_season,
        "episodes": info.get("episodes") if info else None,
    }

    if pic_doc:
        # Auto-merge any newly discovered API synonyms as aliases
        await db.add_aliases(pic_doc["slug"], all_aliases)
        await _finalize_post(client, message, payload, pic_doc["file_id"])
        return

    # No saved pic -> fall back to the API cover (downloaded + saved).
    # If there is no cover either, still send the post (plain text) — no dead-end.
    await _finalize_post(client, message, payload, None)


@Client.on_message(filters.photo & filters.private & owner_filter, group=1)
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


@Client.on_message(filters.command("skip") & filters.private & owner_filter)
@db_guard
async def skip_poster_cmd(client: Client, message: Message):
    uid = message.from_user.id
    if uid not in _WAITING_POSTER:
        await message.reply_text("Nothing waiting for a poster.")
        return
    payload = _WAITING_POSTER.pop(uid)
    await _finalize_post(client, message, payload, None)


@Client.on_message(filters.command("genlink") & filters.private & owner_filter)
@db_guard
async def genlink_cmd(client: Client, message: Message):
    db_ch = await db.get_primary_db_channel()
    if message.reply_to_message:
        copied = await message.reply_to_message.copy(db_ch)
        raw_name = _get_media_name(message.reply_to_message)
        await _create_auto_post(client, message, db_ch, [copied.id], raw_name, msgs=[message.reply_to_message])
        return
    if len(message.command) < 2:
        await message.reply_text("Reply to a file or use: <code>/genlink &lt;db_msg_link_or_id&gt;</code>")
        return
    mid = _extract_msg_id(message.command[1])
    if not mid:
        await message.reply_text("Invalid message link or ID.")
        return
    msg = await client.get_messages(db_ch, mid)
    raw_name = _get_media_name(msg) if msg else "Release"
    await _create_auto_post(client, message, db_ch, [mid], raw_name, msgs=[msg] if msg else None)


@Client.on_message(filters.command(["batch", "nbatch"]) & filters.private & owner_filter)
@db_guard
async def batch_cmd(client: Client, message: Message):
    if len(message.command) < 3:
        await message.reply_text("Usage: <code>/batch &lt;first_msg_id_or_link&gt; &lt;last_msg_id_or_link&gt;</code>")
        return
    first_id = _extract_msg_id(message.command[1])
    last_id = _extract_msg_id(message.command[2])
    if not first_id or not last_id or first_id > last_id:
        await message.reply_text("Invalid message range.")
        return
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
    )


@Client.on_message(filters.command("custom_batch") & filters.private & owner_filter)
@db_guard
async def custom_batch_cmd(client: Client, message: Message):
    if len(message.command) < 2:
        await message.reply_text(
            "Usage: <code>/custom_batch &lt;msg_id_or_link&gt; [more…]</code>\n"
            "Example: <code>/custom_batch 101 105 110</code>\n"
            "Post files by their IDs in any order — qualities are grouped automatically."
        )
        return
    msg_ids = [_extract_msg_id(x) for x in message.command[1:]]
    msg_ids = [m for m in msg_ids if m]
    if not msg_ids:
        await message.reply_text("No valid message IDs provided.")
        return
    db_ch = await db.get_primary_db_channel()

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
    filters.private & owner_filter & (filters.document | filters.video | filters.audio),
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
