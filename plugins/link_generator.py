import asyncio
import re
import aiohttp
from pyrogram import Client, filters
from pyrogram.types import Message, InlineKeyboardMarkup, InlineKeyboardButton
from database import db
from utils.filters import owner_filter
from utils.helpers import extract_title_name, extract_season_episode, extract_quality, slugify
from utils.anime_api import fetch_anime_info, format_auto_post
from utils.delivery import deliver_post
from utils.guard import db_guard

# Waiting for missing donghua poster from admin: user_id -> pending post payload
_WAITING_POSTER: dict[int, dict] = {}

_QUALITY_RANK = {"360p": 1, "480p": 2, "720p": 3, "1080p": 4, "2160p": 5}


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
    return sorted(set(q for q in qs if q), key=lambda q: _QUALITY_RANK.get(q, 9))


def _quality_of(name: str) -> str:
    return extract_quality(name) or ""


def _build_kb(code: str, qualities: list[str], counts: dict, link: str) -> InlineKeyboardMarkup:
    """Keyboard for the post-creation message.

    One quality  -> single button carrying the quality name.
    Mixed        -> one button per quality (deliver only that quality on click).
    """
    rows = []
    if len(qualities) > 1:
        for q in qualities:
            n = counts.get(q, 1)
            rows.append([InlineKeyboardButton(
                f"⬇ Download {q} ({n} file{'s' if n != 1 else ''})",
                callback_data=f"qs:{code}:{q}",
            )])
    elif qualities:
        rows.append([InlineKeyboardButton(f"⬇ Download {qualities[0]}", url=link)])
    else:
        rows.append([InlineKeyboardButton("Download / Watch", url=link)])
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
    counts: dict[str, int] = {}
    msg_qualities = payload.get("msg_qualities") or {}
    for q in msg_qualities.values():
        if q:
            counts[q] = counts.get(q, 0) + 1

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
        "msg_qualities": msg_qualities,
        "latest_season": payload.get("latest_season") or "",
        "episodes": payload.get("episodes"),
        "anilist_id": payload.get("anilist_id"),
        "mal_id": payload.get("mal_id"),
    })
    link = f"https://t.me/{client.me.username}?start={code}"
    kb = _build_kb(code, qualities, counts, link)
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


async def _create_auto_post(client: Client, message: Message, db_channel_id: int, msg_ids: list[int], raw_name: str, ep_override: str = "", quality_override: str = "", extra_line: str = "", msg_qualities: dict | None = None):
    base_name = extract_title_name(raw_name)
    season, ep = extract_season_episode(raw_name)
    quality = quality_override or extract_quality(raw_name)
    if ep_override:
        ep = ep_override
    slug = slugify(base_name)
    powered_by = await _channel_powered_by(client, db_channel_id)

    # --- saved poster FIRST (fast path, avoids a slow API fetch entirely) ---
    pic_doc = await db.find_pic(slug)
    found_saved = bool(pic_doc)

    # --- AniList API for metadata / info block (skipped when the saved poster
    #     gives everything we need — keeps the flow fast) ---
    info = None if found_saved else await fetch_anime_info(base_name)
    latest_season = (info or {}).get("latest_season") or ""   # 'Season 7'
    if info:
        title = info["title"]
        title_slug = slugify(title)
        synonyms = [slugify(s) for s in info.get("synonyms", []) if slugify(s)]
        all_aliases = list({slug, title_slug, *synonyms})
        caption = format_auto_post(info, base_name, season=season, episode=ep, quality=quality, powered_by=powered_by)
        # Re-check the saved poster with the API-derived aliases + anilist id
        if not pic_doc:
            pic_doc = await db.find_pic(title_slug, aliases=all_aliases, anilist_id=info.get("anilist_id"))
        cover = info.get("cover", "")
        anilist_id = info.get("anilist_id")
        mal_id = info.get("mal_id")
    else:
        # API missed — build a minimal caption from the file description
        title = base_name
        title_slug = slug
        all_aliases = [slug]
        caption = f"<b>{title}</b>"
        if quality:
            caption += f"\n<b>Quality:</b> {quality}"
        if season or ep:
            caption += f"\n<b>Season:</b> {season or '-'}  <b>Episode:</b> {ep or '-'}"
        if powered_by:
            caption += f"\n\n🔗 <b>Powered By</b> {powered_by}"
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

    # --- quality-aware payload (mixed batches get one button per quality) ---
    if msg_qualities is None:
        msg_qualities = {}
        for mid in msg_ids:
            name = raw_name if len(msg_ids) <= 1 else ""
            q = quality if len(msg_ids) <= 1 else ""
            msg_qualities[str(mid)] = q
    qualities = _sorted_qualities(list(msg_qualities.values()))
    if not qualities and quality:
        qualities = [quality]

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
        "quality": qualities[0] if qualities else "",
        "latest_season": latest_season,
        "episodes": info.get("episodes") if info else None,
    }

    if extra_line:
        payload["caption"] = (payload["caption"] or "") + "\n" + extra_line

    if pic_doc:
        # Auto-merge any newly discovered API synonyms as aliases
        await db.add_aliases(pic_doc["slug"], all_aliases)
        await _finalize_post(client, message, payload, pic_doc["file_id"])
        return

    # No saved pic found -> try the API cover (auto-downloaded + saved as poster)
    if cover:
        await _finalize_post(client, message, payload, None)
        return

    # No saved pic and no cover -> ask owner to send poster (or /skip)
    _WAITING_POSTER[message.from_user.id] = payload
    await message.reply_text(
        f"No saved pic found for <b>{title}</b>.\n"
        "Please send the poster photo now so I can save it for future episodes (or send <code>/skip</code> to use the API cover)."
    )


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
        await _create_auto_post(client, message, db_ch, [copied.id], raw_name)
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
    await _create_auto_post(client, message, db_ch, [mid], raw_name)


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

    # Speed: ONLY the first file's description is analyzed — other files are
    # only quality-checked (parallel fetch, no anime-info / no caption build).
    async def _safe_get(mid):
        try:
            m = await client.get_messages(db_ch, mid)
            return _get_media_name(m) if m else ""
        except Exception:
            return ""
    names = await asyncio.gather(*[_safe_get(mid) for mid in msg_ids])
    raw_name = names[0] if names and names[0] else "Batch Release"
    _, ep = extract_season_episode(raw_name)

    # Per-file qualities (for the quality-aware buttons)
    msg_qualities = {str(mid): _quality_of(n) for mid, n in zip(msg_ids, names)}
    first_q = _quality_of(names[0]) if names and names[0] else ""

    # Extra info line when other files carry mixed qualities
    extra = ""
    other = _sorted_qualities([_quality_of(n) for n in names[1:]])
    if other and first_q and other not in (first_q,):
        extra = f"<b>Other file qualities:</b> {', '.join(other)}"

    await _create_auto_post(
        client, message, db_ch, msg_ids, raw_name,
        ep_override=ep or None,
        msg_qualities=msg_qualities,
        extra_line=extra,
    )


@Client.on_message(filters.command("custom_batch") & filters.private & owner_filter)
@db_guard
async def custom_batch_cmd(client: Client, message: Message):
    if len(message.command) < 2:
        await message.reply_text("Usage: <code>/custom_batch 101 105 110</code>")
        return
    msg_ids = [_extract_msg_id(x) for x in message.command[1:]]
    msg_ids = [m for m in msg_ids if m]
    if not msg_ids:
        await message.reply_text("No valid message IDs provided.")
        return
    db_ch = await db.get_primary_db_channel()
    # Only the first file's description is analyzed; the rest are quality-only.
    async def _safe_get(mid):
        try:
            m = await client.get_messages(db_ch, mid)
            return _get_media_name(m) if m else ""
        except Exception:
            return ""
    names = await asyncio.gather(*[_safe_get(mid) for mid in msg_ids])
    raw_name = names[0] if names and names[0] else "Custom Batch"
    _, ep = extract_season_episode(raw_name)
    msg_qualities = {str(mid): _quality_of(n) for mid, n in zip(msg_ids, names)}
    first_q = _quality_of(names[0]) if names and names[0] else ""
    other = _sorted_qualities([_quality_of(n) for n in names[1:]])
    extra = ""
    if other and first_q and other not in (first_q,):
        extra = f"<b>Other file qualities:</b> {', '.join(other)}"

    await _create_auto_post(
        client, message, db_ch, msg_ids, raw_name,
        ep_override=ep or None,
        msg_qualities=msg_qualities,
        extra_line=extra,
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
    await _create_auto_post(client, message, db_ch, [copied.id], raw_name)


@Client.on_callback_query(filters.regex(r"^qs:(.+):(.+)$"))
@db_guard
async def quality_button_cb(client: Client, query):
    code = query.matches[0].group(1)
    quality = query.matches[0].group(2)
    post = await db.get_post(code)
    if not post:
        await query.answer("Post not found.", show_alert=True)
        return
    await query.answer(f"⬇ Delivering only {quality} files…")
    await deliver_post(client, query.message, post, user=query.from_user, quality_filter=quality)
