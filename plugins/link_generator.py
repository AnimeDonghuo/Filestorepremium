import re
from pyrogram import Client, filters
from pyrogram.types import Message, InlineKeyboardMarkup, InlineKeyboardButton
from database import db
from utils.filters import admin_filter
from utils.helpers import extract_title_name, extract_season_episode, extract_quality, slugify
from utils.anime_api import fetch_anime_info, format_auto_post
from utils.guard import db_guard

# Waiting for missing donghua poster from admin: user_id -> pending post payload
_WAITING_POSTER: dict[int, dict] = {}


def _extract_msg_id(text: str) -> int | None:
    m = re.search(r"t\.me/(?:c/\d+|[A-Za-z0-9_]+)/(\d+)", text)
    if m:
        return int(m.group(1))
    if text.strip().isdigit():
        return int(text.strip())
    return None


def _get_media_name(msg: Message) -> str:
    if msg.document and msg.document.file_name:
        return msg.document.file_name
    if msg.video and msg.video.file_name:
        return msg.video.file_name
    if msg.caption:
        return msg.caption.splitlines()[0]
    return "Untitled Release"


async def _finalize_post(client: Client, message: Message, payload: dict, photo_file_id: str | None = None):
    code = await db.save_post({
        "db_channel_id": payload["db_channel_id"],
        "msg_ids": payload["msg_ids"],
        "title": payload["title"],
        "title_slug": payload["slug"],
        "post_caption": payload["caption"],
        "post_photo": photo_file_id or payload.get("cover", ""),
    })
    link = f"https://t.me/{client.me.username}?start={code}"
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("Download / Watch", url=link)],
        [InlineKeyboardButton("Post to All Channels", callback_data=f"post_all:{code}"),
         InlineKeyboardButton("Share Inline", switch_inline_query=code)],
    ])
    pic = photo_file_id or payload.get("cover", "")
    caption = (
        f"{payload['caption']}\n\n"
        f"<b>Link:</b> <code>{link}</code>\n"
        f"<b>Inline Code:</b> <code>@{client.me.username} {code}</code>"
    )
    if pic:
        try:
            await message.reply_photo(pic, caption=caption, reply_markup=kb)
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


async def _create_auto_post(client: Client, message: Message, db_channel_id: int, msg_ids: list[int], raw_name: str, ep_override: str = ""):
    base_name = extract_title_name(raw_name)
    season, ep = extract_season_episode(raw_name)
    quality = extract_quality(raw_name)
    if ep_override:
        ep = ep_override
    slug = slugify(base_name)
    powered_by = await _channel_powered_by(client, db_channel_id)

    info = await fetch_anime_info(base_name)
    if info:
        title = info["title"]
        title_slug = slugify(title)
        synonyms = [slugify(s) for s in info.get("synonyms", []) if slugify(s)]
        all_aliases = list({slug, title_slug, *synonyms})
        caption = format_auto_post(info, base_name, season=season, episode=ep, quality=quality, powered_by=powered_by)
        pic_doc = await db.find_pic(title_slug, aliases=all_aliases, anilist_id=info.get("anilist_id"))
        cover = info.get("cover", "")
        anilist_id = info.get("anilist_id")
        mal_id = info.get("mal_id")
    else:
        title = base_name
        title_slug = slug
        all_aliases = [slug]
        caption = f"<b>{title}</b>"
        if powered_by:
            caption += f"\n\n🔗 <b>Powered By</b> {powered_by}"
        pic_doc = await db.find_pic(slug)
        cover = ""
        anilist_id = None
        mal_id = None

    payload = {
        "db_channel_id": db_channel_id,
        "msg_ids": msg_ids,
        "title": title,
        "slug": title_slug,
        "aliases": all_aliases,
        "caption": caption,
        "cover": cover,
        "anilist_id": anilist_id,
        "mal_id": mal_id,
    }

    if pic_doc:
        # Auto-merge any newly discovered API synonyms as aliases
        await db.add_aliases(pic_doc["slug"], all_aliases)
        await _finalize_post(client, message, payload, pic_doc["file_id"])
        return

    # No saved pic found -> ask admin to send poster (or /skip for API cover)
    _WAITING_POSTER[message.from_user.id] = payload
    await message.reply_text(
        f"No saved pic found for <b>{title}</b>.\n"
        "Please send the poster photo now so I can save it for future episodes (or send <code>/skip</code> to use the API cover)."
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


@Client.on_message(filters.command(["batch", "nbatch"]) & filters.private & admin_filter)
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
    first_msg = await client.get_messages(db_ch, first_id)
    last_msg = await client.get_messages(db_ch, last_id)
    raw_name = _get_media_name(first_msg) if first_msg else "Batch Release"
    _, ep1 = extract_season_episode(raw_name)
    _, ep2 = extract_season_episode(_get_media_name(last_msg) if last_msg else "")
    ep_range = f"{ep1}-{ep2}" if (ep1 and ep2 and ep1 != ep2) else ep1
    await _create_auto_post(client, message, db_ch, msg_ids, raw_name, ep_override=ep_range)


@Client.on_message(filters.command("custom_batch") & filters.private & admin_filter)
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
    first_msg = await client.get_messages(db_ch, msg_ids[0])
    raw_name = _get_media_name(first_msg) if first_msg else "Custom Batch"
    await _create_auto_post(client, message, db_ch, msg_ids, raw_name)


@Client.on_message(
    filters.private & admin_filter & (filters.document | filters.video | filters.audio),
    group=3,
)
@db_guard
async def direct_file_upload(client: Client, message: Message):
    db_ch = await db.get_primary_db_channel()
    copied = await message.copy(db_ch)
    raw_name = _get_media_name(message)
    await _create_auto_post(client, message, db_ch, [copied.id], raw_name)
