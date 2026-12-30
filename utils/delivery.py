"""Shared post delivery pipeline for the bot.

Used by /start (regular post path), the /search results and the verification
+ v_ callback flow, so every path applies the same rules:
  ForceSub -> VIP/Admin direct -> free-window check -> verification menu.
"""
import asyncio
import time
from pyrogram import Client
from pyrogram.types import Message, InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo

from database import db
from utils.filters import get_missing_fsubs
from utils.helpers import check_access_window, format_duration, sign_token, quality_sort_key, vip_gated_qualities
import config

# Per-user cooldown so clicking a search result / link button quickly after
# receiving a post does not hammer the user with copies.
_DELIVERED_AT: dict[int, float] = {}
DELIVERY_COOLDOWN = 5.0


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


async def _send_vip_prompt(client: Client, message: Message, post: dict, quality_filter: str | None = None):
    """Plan-only prompt — VIP-only posts / VIP-gated qualities.

    Deliberately offers no ads / shortener / verification path: these
    qualities are reserved for VIP plan holders.
    """
    settings = await db.get_settings()
    buttons = []
    if settings.get("plan_enabled"):
        buttons.append([InlineKeyboardButton("⭐ Show VIP Plan", callback_data="show_plan")])
    title = post.get("title", "File")
    if post.get("vip"):
        headline = f"<b>🔒 {title} is VIP-only</b>\n"
        body = "Only VIP plan holders can watch this release — no ads, no verification."
    elif quality_filter:
        headline = f"<b>🔒 {quality_filter} is a VIP-only quality</b>\n"
        body = "The top quality of a release is reserved for VIP plan holders. Lower qualities are free."
    else:
        headline = f"<b>🔒 {title} — the complete release is VIP-only</b>\n"
        body = "Only VIP plan holders can get every file. Lower-quality buttons stay free for everyone."
    await message.reply_text(
        headline + "\n<i>" + body + "</i>",
        reply_markup=InlineKeyboardMarkup(buttons) if buttons else None,
    )


async def _deliver_post(client: Client, user_id: int, message: Message, post: dict, quality_filter: str | None = None, exclude_qualities: set[str] | list | None = None):
    settings = await db.get_settings()
    db_ch = post.get("db_channel_id") or await db.get_primary_db_channel()
    msg_ids = list(post.get("msg_ids") or [])
    if quality_filter:
        msg_qualities = post.get("msg_qualities") or {}
        # Only filter when the post actually recorded per-file qualities
        # (older posts without them fall back to full delivery).
        if msg_qualities:
            msg_ids = [mid for mid in msg_ids if str(msg_qualities.get(str(mid), "")) == quality_filter]
    if exclude_qualities:
        exclude_keys = {quality_sort_key(q) for q in exclude_qualities if q}
        msg_qualities = post.get("msg_qualities") or {}
        msg_ids = [
            mid for mid in msg_ids
            if not msg_qualities or quality_sort_key(msg_qualities.get(str(mid), "")) not in exclude_keys
        ]
    if not msg_ids:
        # Everything left for this user is VIP-gated — show the plan prompt
        # instead of an empty delivery.
        await _send_vip_prompt(client, message, post, quality_filter)
        return False
    protect = settings.get("protect_content", False)
    hide_cap = settings.get("hide_caption", False)
    custom_cap = settings.get("custom_caption", "")
    btn_name = settings.get("button_name", "")
    btn_url = settings.get("button_url", "")
    kb = InlineKeyboardMarkup([[InlineKeyboardButton(btn_name, url=btn_url)]]) if (btn_name and btn_url) else None

    sent_ids = []
    for i, mid in enumerate(msg_ids):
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
            # Small delay between files — avoids hammering Telegram or flooding the user
            if i + 1 < len(msg_ids):
                await asyncio.sleep(0.6)
        except Exception:
            continue

    await db.inc_post_views(post["code"])
    auto_del = int(settings.get("auto_delete") or 0)
    if auto_del > 0 and sent_ids:
        note = await message.reply_text(
            f"<b>Note:</b> These files will be automatically deleted in <b>{format_duration(auto_del)}</b> to prevent copyright issues."
        )
        asyncio.create_task(_auto_delete_later(client, user_id, sent_ids, note.id, post["code"], auto_del))


async def _send_fsub_prompt(client: Client, message: Message, missing: list[dict], start_arg: str, user=None):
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


async def _send_verification_menu(client: Client, message: Message, post: dict, state: str, remaining: int, user=None, quality_filter: str | None = None):
    settings = await db.get_settings()
    buttons = []
    if settings.get("shortener_enabled") and settings.get("shortener_url") and settings.get("shortener_api"):
        uid = (user or message.from_user).id
        tok = sign_token(uid, post["code"], "shortener")
        await db.create_verify_session(tok, uid, post["code"], "shortener", quality_filter=quality_filter)
        buttons.append([InlineKeyboardButton("1. Shortener Verification", url=f"{config.BASE_URL}/go/short/{tok}")])
        if settings.get("shortener_tutorial"):
            buttons.append([InlineKeyboardButton("How to Open Shortener", url=settings["shortener_tutorial"])])
    if settings.get("ads_enabled") and settings.get("ads_url"):
        tok = sign_token((user or message.from_user).id, post["code"], "ads")
        await db.create_verify_session(tok, (user or message.from_user).id, post["code"], "ads", quality_filter=quality_filter)
        ads_count = int(settings.get("ads_count", 2) or 2)
        if config.MINI_APP_URL and "0.0.0.0" not in config.MINI_APP_URL:
            # Open the Mini App and auto-run the ads; the Mini App verifies the
            # session after the ads complete and shows the Get File button.
            buttons.append([InlineKeyboardButton(
                f"2. Watch Ads ({ads_count} Ads)",
                web_app=WebAppInfo(url=f"{config.MINI_APP_URL}?ads={tok}"),
            )])
        else:
            buttons.append([InlineKeyboardButton(f"2. Watch Ads ({ads_count} Ads)", url=f"{config.BASE_URL}/go/ads/{tok}")])
    if settings.get("plan_enabled"):
        buttons.append([InlineKeyboardButton("3. Show Plan (VIP / No Ads)", callback_data="show_plan")])

    if not buttons:
        await _deliver_post(client, (user or message.from_user).id, message, post, quality_filter=quality_filter)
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


async def deliver_post(client: Client, message: Message, post: dict, *, check_delay: bool = False, user=None, quality_filter: str | None = None, verified: bool = False) -> bool:
    """Deliver a post to the user. `user` overrides message.from_user (search-callback flow).

    quality_filter: when set, deliver only the files whose stored quality
    matches (batched posts with mixed qualities).
    verified: the user already completed the shortener/ads verification for
    this post — deliver the file directly instead of showing the
    verification menu again.

    Remembered verification (per user, one post): if the bot already stored a
    completed ads/shortener verification for THIS post, the file is delivered
    directly as well. A verification for a different post never unlocks this
    one — to get a post the user must complete verification for that post.
    """
    user = user or message.from_user
    if not user:
        return False

    if check_delay:
        # Delay between user-triggered deliveries so the bot does not overload
        # Telegram / flood the user with copies on rapid clicks.
        now = time.time()
        last = _DELIVERED_AT.get(user.id, 0)
        wait = DELIVERY_COOLDOWN - (now - last)
        if wait > 0:
            await asyncio.sleep(wait)
        _DELIVERED_AT[user.id] = time.time()

    # 1. ForceSub check
    missing = await get_missing_fsubs(client, user.id)
    if missing:
        await _send_fsub_prompt(client, message, missing, post.get("code", ""), user=user)
        return False

    # Quality list (sorted ascending) and the VIP-gated set:
    # top quality → VIP-only (top two when the top is 4K).
    msg_qualities = post.get("msg_qualities") or {}
    post_qualities = sorted(set(msg_qualities.values()) or set(post.get("qualities") or []), key=quality_sort_key)
    gated = vip_gated_qualities(post_qualities)
    gated_keys = {quality_sort_key(q) for q in gated}
    is_vip = user.id == config.OWNER_ID or await db.is_premium(user.id)

    # 2. VIP-only post (created via /vipbatch) — no free window, no
    # ads/shortener: owner/VIP holders get it directly, everyone else sees
    # the plan prompt.
    if post.get("vip"):
        if is_vip:
            await _deliver_post(client, user.id, message, post, quality_filter=quality_filter)
            return True
        await _send_vip_prompt(client, message, post)
        return True

    # 3. Quality VIP gating — the VIP-gated qualities are never unlocked by
    # ads/shortener/window. Non-VIP users who click one get the plan prompt.
    if quality_filter and quality_sort_key(quality_filter) in gated_keys and not is_vip:
        await _send_vip_prompt(client, message, post, quality_filter=quality_filter)
        return True

    # The plain Download / Watch button delivers the complete release (all
    # files) — reserved for VIP. The per-quality buttons remain available.
    if not quality_filter and gated and not is_vip:
        await _send_vip_prompt(client, message, post)
        return True

    # 4. VIP / Owner direct access
    if is_vip:
        await _deliver_post(client, user.id, message, post, quality_filter=quality_filter)
        return True

    # 5. Verified — the shortener/ads check was already completed for this
    # post; deliver the file right away instead of re-showing the menu.
    # VIP-gated qualities are never delivered through this path.
    if verified:
        await _deliver_post(client, user.id, message, post, quality_filter=quality_filter, exclude_qualities=gated)
        return True

    # 6. Remembered verification — the bot remembers which post this user
    # unlocked via ads/shortener. It delivers ONLY that post — ads for another
    # post never unlock this one, and the record is one post per user (the
    # most recently verified). VIP-gated qualities stay locked.
    try:
        rec = await db.get_user_verified(user.id)
        if rec and rec.get("post_code") == post["code"]:
            if not quality_filter or (rec.get("quality_filter") or "") == quality_filter:
                await _deliver_post(client, user.id, message, post, quality_filter=quality_filter, exclude_qualities=gated)
                return True
    except Exception:
        pass

    # 7. 5h free window → 1 day re-lock
    settings = await db.get_settings()
    state, remaining = check_access_window(
        post.get("uploaded_at", int(time.time())),
        settings.get("free_after_hours", config.FREE_AFTER_HOURS),
        settings.get("relock_after_days", config.RELOCK_AFTER_DAYS),
    )
    if state == "free":
        await _deliver_post(client, user.id, message, post, quality_filter=quality_filter, exclude_qualities=gated)
        return True
    await _send_verification_menu(client, message, post, state, remaining, user=user, quality_filter=quality_filter)
    return True
