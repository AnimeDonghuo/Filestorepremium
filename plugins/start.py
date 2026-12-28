import asyncio
import random
import time
from pyrogram import Client, filters
from pyrogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton
from database import db
from utils.filters import get_missing_fsubs
from utils.helpers import check_access_window, format_duration, sign_token
import config
from utils.guard import db_guard

_SEARCH_COOLDOWN: dict[int, float] = {}


async def _send_fsub_prompt(client: Client, message: Message, missing: list[dict], start_arg: str):
    settings = await db.get_settings()
    buttons = []
    for ch in missing:
        cid = ch["channel_id"]
        title = ch.get("title") or "Join Channel"
        try:
            if ch.get("request_mode"):
                invite = await client.create_chat_invite_link(cid, creates_join_request=True)
            else:
                invite = await client.create_chat_invite_link(cid)
            url = invite.invite_link
        except Exception:
            url = f"https://t.me/c/{str(cid).removeprefix('-100')}"
        buttons.append([InlineKeyboardButton(f"Join {title}", url=url)])
    buttons.append([InlineKeyboardButton("Try Again", url=f"https://t.me/{client.me.username}?start={start_arg}")])

    text = settings.get("fsub_msg") or config.DEFAULT_FSUB_MSG
    pic = settings.get("fsub_pic") or ""
    if pic:
        try:
            await message.reply_photo(pic, caption=text, reply_markup=InlineKeyboardMarkup(buttons))
            return
        except Exception:
            pass
    await message.reply_text(text, reply_markup=InlineKeyboardMarkup(buttons))


async def _deliver_post(client: Client, user_id: int, message: Message, post: dict):
    settings = await db.get_settings()
    db_ch = post.get("db_channel_id") or await db.get_primary_db_channel()
    msg_ids = post.get("msg_ids") or []
    protect = settings.get("protect_content", False)
    hide_cap = settings.get("hide_caption", False)
    custom_cap = settings.get("custom_caption", "")
    btn_name = settings.get("button_name", "")
    btn_url = settings.get("button_url", "")
    kb = InlineKeyboardMarkup([[InlineKeyboardButton(btn_name, url=btn_url)]]) if (btn_name and btn_url) else None

    sent_ids = []
    for mid in msg_ids:
        try:
            src = await client.get_messages(db_ch, mid)
            if not src or src.empty:
                continue
            cap = None if hide_cap else (custom_cap or (src.caption.html if src.caption else None))
            copied = await src.copy(
                chat_id=user_id,
                caption=cap,
                protect_content=protect,
                reply_markup=kb,
            )
            sent_ids.append(copied.id)
        except Exception:
            continue

    await db.inc_post_views(post["code"])
    auto_del = int(settings.get("auto_delete") or 0)
    if auto_del > 0 and sent_ids:
        note = await message.reply_text(
            f"<b>Note:</b> These files will be automatically deleted in <b>{format_duration(auto_del)}</b> to prevent copyright issues."
        )
        asyncio.create_task(_auto_delete_later(client, user_id, sent_ids, note.id, post["code"], auto_del))


async def _auto_delete_later(client: Client, chat_id: int, msg_ids: list[int], note_id: int, code: str, delay: int):
    await asyncio.sleep(delay)
    for mid in msg_ids:
        try:
            await client.delete_messages(chat_id, mid)
        except Exception:
            pass
    try:
        await client.edit_message_text(
            chat_id,
            note_id,
            "<b>Previous file(s) were deleted.</b>\nTap below to retrieve them again.",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("Get File Again", url=f"https://t.me/{client.me.username}?start={code}")]
            ]),
        )
    except Exception:
        pass


async def _send_verification_menu(client: Client, message: Message, post: dict, state: str, remaining: int):
    settings = await db.get_settings()
    buttons = []
    if settings.get("shortener_enabled") and settings.get("shortener_url") and settings.get("shortener_api"):
        tok = sign_token(message.from_user.id, post["code"], "shortener")
        await db.create_verify_session(tok, message.from_user.id, post["code"], "shortener")
        buttons.append([InlineKeyboardButton("1. Shortener Verification", url=f"{config.BASE_URL}/go/short/{tok}")])
        if settings.get("shortener_tutorial"):
            buttons.append([InlineKeyboardButton("How to Open Shortener", url=settings["shortener_tutorial"])])
    if settings.get("ads_enabled") and settings.get("ads_url"):
        tok = sign_token(message.from_user.id, post["code"], "ads")
        await db.create_verify_session(tok, message.from_user.id, post["code"], "ads")
        ads_count = int(settings.get("ads_count", 2) or 2)
        buttons.append([InlineKeyboardButton(f"2. Watch Ads ({ads_count} Ads)", url=f"{config.BASE_URL}/go/ads/{tok}")])
    if settings.get("plan_enabled"):
        buttons.append([InlineKeyboardButton("3. Show Plan (VIP / No Ads)", callback_data="show_plan")])

    if not buttons:
        await _deliver_post(client, message.from_user.id, message, post)
        return

    if state == "locked_new":
        timer_line = (
            f"\n<b>You are on the Free Plan.</b>\n"
            f"Wait <b>{format_duration(remaining)}</b> to get this file directly for free, "
            "complete any option below to unlock now, or buy a <b>VIP Plan</b>."
        )
    else:
        timer_line = (
            "\n<b>You are on the Free Plan.</b>\n"
            "<i>This older release requires verification for free users.</i>\n"
            "Complete any option below or buy a <b>VIP Plan</b> for instant access."
        )

    text = f"<b>{post.get('title', 'File')}</b>\n{timer_line}"
    await message.reply_text(text, reply_markup=InlineKeyboardMarkup(buttons))


@Client.on_message(filters.command("start") & filters.private)
@db_guard
async def start_cmd(client: Client, message: Message):
    user = message.from_user
    if not user:
        return
    await db.add_user(user.id, user.first_name or "")
    if await db.is_banned(user.id):
        await message.reply_text("You are banned from using this bot.")
        return

    args = message.command[1:] if len(message.command) > 1 else []
    if not args:
        settings = await db.get_settings()
        text = (settings.get("start_msg") or config.DEFAULT_START_MSG).format(
            mention=user.mention, first=user.first_name or "", id=user.id
        )
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("Search Donghua", switch_inline_query_current_chat=""),
             InlineKeyboardButton("VIP Plans", callback_data="show_plan")],
            [InlineKeyboardButton("About", callback_data="about_bot")],
        ])
        pics = settings.get("start_pics") or []
        pic = random.choice(pics) if pics else (settings.get("start_pic") or "")
        if pic:
            try:
                await message.reply_photo(pic, caption=text, reply_markup=kb)
                return
            except Exception:
                pass
        await message.reply_text(text, reply_markup=kb)
        return

    arg = args[0]

    # Callback from verified shortener or 2-ad session
    if arg.startswith("v_"):
        token = arg[2:]
        sess = await db.get_verify_session(token)
        if not sess or sess.get("user_id") != user.id:
            await message.reply_text("Invalid or expired verification token (tokens are locked to your account).")
            return
        if not sess.get("verified"):
            await message.reply_text("Verification is not completed yet.")
            return
        post = await db.get_post(sess["post_code"])
        if not post:
            await message.reply_text("Post not found or deleted.")
            return
        await db.verify.delete_one({"token": token})
        await _deliver_post(client, user.id, message, post)
        return

    # Regular file post code
    post = await db.get_post(arg)
    if not post:
        await message.reply_text("This link is invalid or the file has been removed.")
        return

    # 1. ForceSub check
    missing = await get_missing_fsubs(client, user.id)
    if missing:
        await _send_fsub_prompt(client, message, missing, arg)
        return

    # 2. VIP / Admin direct access
    if user.id == config.OWNER_ID or await db.is_admin(user.id) or await db.is_premium(user.id):
        await _deliver_post(client, user.id, message, post)
        return

    # 3. 0-3h locked -> 3h-20d free -> 20d+ locked
    settings = await db.get_settings()
    state, remaining = check_access_window(
        post.get("uploaded_at", int(time.time())),
        settings.get("free_after_hours", config.FREE_AFTER_HOURS),
        settings.get("relock_after_days", config.RELOCK_AFTER_DAYS),
    )
    if state == "free":
        await _deliver_post(client, user.id, message, post)
        return
    await _send_verification_menu(client, message, post, state, remaining)


@Client.on_callback_query(filters.regex("^about_bot$"))
@db_guard
async def about_cb(_, query: CallbackQuery):
    settings = await db.get_settings()
    await query.message.edit_text(
        settings.get("about_msg") or config.DEFAULT_ABOUT_MSG,
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Close", callback_data="close_msg")]]),
    )


@Client.on_callback_query(filters.regex("^close_msg$"))
async def close_cb(_, query: CallbackQuery):
    try:
        await query.message.delete()
    except Exception:
        await query.answer()


@Client.on_message(filters.command("search") & filters.private)
@db_guard
async def search_cmd(client: Client, message: Message):
    user_id = message.from_user.id
    if await db.is_banned(user_id):
        return
    now = time.time()
    if now - _SEARCH_COOLDOWN.get(user_id, 0) < 3:
        await message.reply_text("Please wait a moment before searching again.")
        return
    _SEARCH_COOLDOWN[user_id] = now

    if len(message.command) < 2:
        await message.reply_text("Usage: <code>/search Donghua Name</code>")
        return
    query = message.text.split(None, 1)[1].strip()
    results = await db.search_posts(query, limit=6)
    if not results:
        await message.reply_text(f"No posts found for <b>{query}</b>.")
        return

    # Send matching post(s) directly with Get File button (enforces 0-3h / 3h-20d / 20d+ rules)
    for post in results:
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("Get Files", url=f"https://t.me/{client.me.username}?start={post['code']}")]
        ])
        cap = post.get("post_caption") or f"<b>{post.get('title', 'Release')}</b>"
        pic = post.get("post_photo") or ""
        if pic:
            try:
                await message.reply_photo(pic, caption=cap, reply_markup=kb)
                continue
            except Exception:
                pass
        await message.reply_text(cap, reply_markup=kb)


@Client.on_message(filters.command(["profile", "myplan"]) & filters.private)
@db_guard
async def profile_cmd(_, message: Message):
    user = message.from_user
    owner = user.id == config.OWNER_ID
    admin = owner or await db.is_admin(user.id)
    prem = await db.get_premium(user.id)
    role = "Owner" if owner else ("Admin" if admin else "User")
    if prem:
        rem = max(0, prem["expires_at"] - int(time.time()))
        status = f"VIP Active ({format_duration(rem)} left)"
    elif owner:
        status = "Owner — direct access"
    elif admin:
        status = "Admin — direct access"
    else:
        status = "Free User"
    await message.reply_text(
        f"<b>Your Profile</b>\n\n"
        f"<b>ID:</b> <code>{user.id}</code>\n"
        f"<b>Name:</b> {user.mention}\n"
        f"<b>Role:</b> {role}\n"
        f"<b>Plan:</b> {status}",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("View VIP Plans", callback_data="show_plan")]]),
    )


@Client.on_message(filters.command("request") & filters.private)
async def request_cmd(client: Client, message: Message):
    if len(message.command) < 2:
        await message.reply_text("Usage: <code>/request Donghua / Anime Name</code>")
        return
    req_text = message.text.split(None, 1)[1].strip()
    try:
        await client.send_message(
            config.LOG_CHANNEL_ID,
            f"<b>New Request</b>\nFrom: {message.from_user.mention} (<code>{message.from_user.id}</code>)\n\n{req_text}",
        )
    except Exception:
        pass
    await message.reply_text("Your request has been sent to the admin!")
