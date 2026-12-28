from pyrogram import Client, filters
from pyrogram.types import (
    Message,
    CallbackQuery,
    InlineQuery,
    InlineQueryResultArticle,
    InlineQueryResultCachedPhoto,
    InlineQueryResultPhoto,
    InputTextMessageContent,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
)
from database import db
from utils.filters import owner_filter
from utils.guard import db_guard
import config

# Default channel for INLINE results — the link is embedded in the caption
# so inline users land in that channel (inline mode only).
INLINE_DEFAULT_CHANNEL_USERNAME = "@Ayu_bots"
INLINE_DEFAULT_CHANNEL_URL = "https://t.me/+VyE1l3CT45U4ZmU1"


def _inline_caption(cap: str) -> str:
    import re
    lines = (cap or "").splitlines()
    while lines and "Powered By" in lines[-1]:
        lines.pop()
    inline_cap = "\n".join(lines).strip()
    inline_cap = (
        (inline_cap + "\n\n") if inline_cap else ""
    ) + (
        f"🔗 <b>Powered By</b> {INLINE_DEFAULT_CHANNEL_USERNAME} — "
        f"<a href=\"{INLINE_DEFAULT_CHANNEL_URL}\">Join our channel</a>"
    )
    return inline_cap


@Client.on_message(filters.command(["setpostchnl", "addpostchnl"]) & filters.private & owner_filter)
@db_guard
async def set_post_chnl_cmd(client: Client, message: Message):
    if len(message.command) < 2:
        await message.reply_text("Usage: <code>/setpostchnl -1001234567890</code>")
        return
    try:
        cid = int(message.command[1])
        chat = await client.get_chat(cid)
        title = chat.title or str(cid)
    except Exception as e:
        await message.reply_text(f"Failed to access channel: <code>{e}</code>")
        return
    await db.add_post_channel(cid, title=title)
    await message.reply_text(f"Added post channel: <b>{title}</b> (<code>{cid}</code>)")


@Client.on_message(filters.command("delpostchnl") & filters.private & owner_filter)
@db_guard
async def del_post_chnl_cmd(_, message: Message):
    if len(message.command) < 2:
        await message.reply_text("Usage: <code>/delpostchnl -1001234567890</code>")
        return
    cid = int(message.command[1])
    await db.del_post_channel(cid)
    await message.reply_text(f"Removed post channel <code>{cid}</code>.")


@Client.on_message(filters.command("listpostchnl") & filters.private & owner_filter)
@db_guard
async def list_post_chnl_cmd(_, message: Message):
    chs = await db.get_post_channels()
    if not chs:
        await message.reply_text("No post channels configured. Add one with <code>/setpostchnl -100...</code>")
        return
    lines = ["<b>Post Channels:</b>\n"]
    for c in chs:
        lines.append(f"• <b>{c.get('title') or 'Channel'}</b> (<code>{c['channel_id']}</code>)")
    await message.reply_text("\n".join(lines))


@Client.on_callback_query(filters.regex(r"^post_all:(.+)$"))
@db_guard
async def post_all_cb(client: Client, query: CallbackQuery):
    if query.from_user.id != config.OWNER_ID:
        await query.answer("Only the owner can post to channels.", show_alert=True)
        return
    code = query.matches[0].group(1)
    post = await db.get_post(code)
    if not post:
        await query.answer("Post not found.", show_alert=True)
        return
    channels = await db.get_post_channels()
    if not channels:
        await query.answer("No post channels set! Use /setpostchnl first.", show_alert=True)
        return

    link = f"https://t.me/{client.me.username}?start={code}"
    kb = InlineKeyboardMarkup([[InlineKeyboardButton("Download / Watch", url=link)]])
    cap = post.get("post_caption") or f"<b>{post.get('title', 'Release')}</b>"
    pic = post.get("post_photo") or ""

    ok = fail = 0
    for ch in channels:
        try:
            chat = await client.get_chat(ch["channel_id"])
            powered = f"@{chat.username}" if getattr(chat, "username", None) else (ch.get("title") or chat.title or "")
            ch_cap = f"{cap}\n🔗 <b>Powered By</b> {powered}" if powered else cap
            if pic:
                await client.send_photo(ch["channel_id"], pic, caption=ch_cap, reply_markup=kb)
            else:
                await client.send_message(ch["channel_id"], ch_cap, reply_markup=kb)
            ok += 1
        except Exception:
            fail += 1
    await query.answer(f"Posted to {ok} channel(s)" + (f", {fail} failed" if fail else ""), show_alert=True)


@Client.on_inline_query()
@db_guard
async def inline_post_query(client: Client, query: InlineQuery):
    q = (query.query or "").strip()
    results = []

    # Exact post code lookup (like @PostBot 698e9f408f9e7)
    posts = []
    if q:
        exact = await db.get_post(q)
        if exact:
            posts = [exact]
        else:
            posts = await db.search_posts(q, limit=10)
    else:
        posts = [p async for p in db.posts.find({}).sort("uploaded_at", -1).limit(10)]

    for p in posts:
        code = p["code"]
        title = p.get("title", "Release")
        cap = _inline_caption(p.get("post_caption") or f"<b>{title}</b>")
        link = f"https://t.me/{client.me.username}?start={code}"
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("Download / Watch", url=link)]])
        pic = p.get("post_photo") or ""

        if pic and pic.startswith("http"):
            # Cover URL — show it as an external photo so the poster renders
            results.append(
                InlineQueryResultPhoto(
                    photo_url=pic,
                    title=title,
                    description=f"Code: {code}",
                    caption=cap,
                    reply_markup=kb,
                )
            )
        elif pic:
            results.append(
                InlineQueryResultCachedPhoto(
                    photo_file_id=pic,
                    title=title,
                    description=f"Code: {code}",
                    caption=cap,
                    reply_markup=kb,
                )
            )
        else:
            results.append(
                InlineQueryResultArticle(
                    title=title,
                    description=f"Code: {code}",
                    input_message_content=InputTextMessageContent(cap),
                    reply_markup=kb,
                )
            )

    await query.answer(results, cache_time=5, is_personal=False)
