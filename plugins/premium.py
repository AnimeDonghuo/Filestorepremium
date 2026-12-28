import time
from datetime import datetime, timezone
from pyrogram import Client, filters
from pyrogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton, LabeledPrice, PreCheckoutQuery
from database import db
from utils.filters import admin_filter
from utils.helpers import parse_duration, format_duration, parse_plan_durations
import config
from utils.guard import db_guard


async def _resolve_public_url(file_id: str) -> str | None:
    """Resolve a Telegram file_id to a public Bot API URL.

    Uses the Bot API getFile endpoint — the only reliable way to turn a bot
    file_id into a public URL (kurigram has no get_file_path/high-level path
    resolver).
    """
    if not file_id or not config.TG_BOT_TOKEN:
        return None
    try:
        import aiohttp
        async with aiohttp.ClientSession() as session:
            async with session.get(
                f"https://api.telegram.org/bot{config.TG_BOT_TOKEN}/getFile",
                params={"file_id": file_id},
                timeout=aiohttp.ClientTimeout(total=15),
            ) as resp:
                if resp.status != 200:
                    return None
                data = await resp.json()
                if data.get("ok") and data.get("result") and data["result"].get("file_path"):
                    return f"https://api.telegram.org/file/bot{config.TG_BOT_TOKEN}/{data['result']['file_path']}"
    except Exception:
        pass
    return None

_PLAN_SETUP: dict[int, dict] = {}
_WAITING_SS: set[int] = set()
_SS_COOLDOWN: dict[int, float] = {}
_WAITING_REJECT_REASON: dict[int, dict] = {}  # owner_id -> {target_id, chat_id, message_id}


def _fmt_exp(ts: int) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


# ---------- SHOW PLAN (USER) ----------
def _plan_price(seconds: int) -> tuple[int, int]:
    """Return (inr_price, star_price) for a duration in seconds."""
    defaults = {
        30 * 86400: (50, 50),
        90 * 86400: (125, 125),
        180 * 86400: (250, 250),
        365 * 86400: (500, 500),
    }
    if seconds in defaults:
        return defaults[seconds]
    est = max(10, round(seconds / 86400 * 2))
    return est, est


@Client.on_callback_query(filters.regex("^show_plan$"))
@db_guard
async def show_plan_cb(_, query: CallbackQuery):
    settings = await db.get_settings()
    msg = settings.get("plan_msg") or config.DEFAULT_PLAN_MSG
    pic = settings.get("plan_pic") or ""
    durations = settings.get("plan_durations") or [
        {"label": "1mo", "seconds": 30 * 86400},
        {"label": "3mo", "seconds": 90 * 86400},
        {"label": "6mo", "seconds": 180 * 86400},
        {"label": "1y", "seconds": 365 * 86400},
    ]
    rows = []
    row = []
    for d in durations:
        secs = int(d["seconds"])
        inr, _ = _plan_price(secs)
        row.append(InlineKeyboardButton(f"{d['label']} — ₹{inr}", callback_data=f"sel_plan:{secs}:{d['label']}"))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([InlineKeyboardButton("Send Payment Screenshot", callback_data="send_payment_ss")])
    rows.append([InlineKeyboardButton("Close", callback_data="close_msg")])
    kb = InlineKeyboardMarkup(rows)
    if pic:
        await query.message.reply_photo(pic, caption=msg, reply_markup=kb)
    else:
        await query.message.reply_text(msg, reply_markup=kb)
    await query.answer()


@Client.on_callback_query(filters.regex(r"^sel_plan:(\d+):(.+)$"))
@db_guard
async def select_plan_cb(_, query: CallbackQuery):
    secs = int(query.matches[0].group(1))
    label = query.matches[0].group(2)
    inr, stars = _plan_price(secs)
    settings = await db.get_settings()
    days = max(1, secs // 86400)

    stars_line = f" OR {stars} ⭐️ TG Stars" if settings.get("stars_invoice_enabled") else ""
    text = (
        f"<b>📦 Selected Plan: {label} Premium</b>\n\n"
        f"<b>⏰ Duration:</b> {days} Days\n"
        f"<b>💰 Pricing:</b> ₹{inr} (UPI){stars_line}\n\n"
        "<b>✨ Premium Benefits:</b>\n"
        "• Instant direct file downloads\n"
        "• Zero ads and zero shortlink verification\n"
        "• Early access to newly uploaded episodes\n"
        "• Stackable with existing active subscriptions\n\n"
        "<b>Choose your payment method below: 👇</b>"
    )
    rows = [[InlineKeyboardButton(f"💳 Pay with UPI (₹{inr})", callback_data=f"pay_upi:{secs}:{inr}")]]
    if settings.get("stars_invoice_enabled"):
        rows.append([InlineKeyboardButton(f"⭐️ Pay with TG Stars ({stars} ⭐️)", callback_data=f"buy_star:{secs}:{stars}")])
    rows.append([
        InlineKeyboardButton("⬅️ Back to Plans", callback_data="show_plan"),
        InlineKeyboardButton("❌ Close", callback_data="close_msg"),
    ])
    kb = InlineKeyboardMarkup(rows)
    try:
        if query.message.photo:
            await query.message.edit_caption(text, reply_markup=kb)
        else:
            await query.message.edit_text(text, reply_markup=kb)
    except Exception:
        await query.message.reply_text(text, reply_markup=kb)
    await query.answer()


@Client.on_callback_query(filters.regex(r"^pay_upi:(\d+):(\d+)$"))
@db_guard
async def pay_upi_cb(_, query: CallbackQuery):
    secs = int(query.matches[0].group(1))
    inr = int(query.matches[0].group(2))
    settings = await db.get_settings()
    upi_id = settings.get("upi_id") or "Not set (scan QR below)"
    pic = settings.get("plan_pic") or ""
    text = (
        f"<b>💳 UPI Payment — ₹{inr} ({format_duration(secs)})</b>\n\n"
        f"<b>UPI ID:</b> <code>{upi_id}</code>\n\n"
        "1. Pay the amount using any UPI app or scan the QR.\n"
        "2. Tap <b>Send Payment Screenshot</b> below.\n"
        "<i>Note: Verification is manual and may take a little time.</i>"
    )
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("Send Payment Screenshot", callback_data="send_payment_ss")],
        [InlineKeyboardButton("⬅️ Back to Plans", callback_data="show_plan")],
    ])
    if pic:
        await query.message.reply_photo(pic, caption=text, reply_markup=kb)
    else:
        await query.message.reply_text(text, reply_markup=kb)
    await query.answer()


@Client.on_message(filters.command("setupi") & filters.private & admin_filter)
@db_guard
async def setupi_cmd(_, message: Message):
    if len(message.command) < 2:
        s = await db.get_settings()
        await message.reply_text(
            f"Current UPI ID: <code>{s.get('upi_id') or 'Not set'}</code>\n"
            "Usage: <code>/setupi yourname@upi</code>"
        )
        return
    upi = message.command[1].strip()
    await db.update_settings(upi_id=upi)
    await message.reply_text(f"UPI ID updated to: <code>{upi}</code>")


# ---------- NATIVE TELEGRAM STARS PAYMENTS (AUTOMATIC) ----------
_DEFAULT_STARS_MAP = {
    30 * 86400: 50,
    90 * 86400: 125,
    180 * 86400: 250,
    365 * 86400: 500,
}


@Client.on_callback_query(filters.regex("^stars_menu$"))
@db_guard
async def stars_menu_cb(_, query: CallbackQuery):
    settings = await db.get_settings()
    durations = settings.get("plan_durations") or [
        {"label": "1mo", "seconds": 30 * 86400},
        {"label": "3mo", "seconds": 90 * 86400},
        {"label": "6mo", "seconds": 180 * 86400},
        {"label": "1y", "seconds": 365 * 86400},
    ]
    rows = []
    for d in durations:
        secs = int(d["seconds"])
        stars = _DEFAULT_STARS_MAP.get(secs) or max(10, round(secs / 86400 * 2))
        rows.append([
            InlineKeyboardButton(
                f"{d['label']} — {stars} Stars",
                callback_data=f"buy_star:{secs}:{stars}",
            )
        ])
    rows.append([InlineKeyboardButton("Close", callback_data="close_msg")])
    await query.message.reply_text(
        "<b>Pay with Telegram Stars</b>\n\n"
        "Select a plan below for <b>instant automatic VIP activation</b>:",
        reply_markup=InlineKeyboardMarkup(rows),
    )
    await query.answer()


@Client.on_callback_query(filters.regex(r"^buy_star:(\d+):(\d+)$"))
@db_guard
async def buy_star_cb(client: Client, query: CallbackQuery):
    secs = int(query.matches[0].group(1))
    stars = int(query.matches[0].group(2))
    dur_label = format_duration(secs)
    settings = await db.get_settings()
    # Resolve the plan picture (stored as a Telegram file_id) to a public URL
    # so the Stars invoice looks exactly like the plan post.
    photo_url = None
    pic = settings.get("plan_pic") or ""
    if pic:
        photo_url = await _resolve_public_url(pic)
    desc = (
        f"Instant VIP Premium — {dur_label}. No ads, no shortlink verification, "
        "direct file downloads, and early access to new uploads."
    )
    try:
        inv = dict(
            chat_id=query.from_user.id,
            title=f"VIP Premium — {dur_label}",
            description=desc,
            payload=f"vip:{query.from_user.id}:{secs}",
            currency="XTR",
            prices=[LabeledPrice(label=f"VIP {dur_label}", amount=stars)],
            provider_token="",
        )
        if photo_url:
            inv["photo_url"] = photo_url
        await client.send_invoice(**inv)
        await query.answer()
    except Exception as e:
        await query.answer(f"Could not create Stars invoice: {e}", show_alert=True)


@Client.on_pre_checkout_query()
async def pre_checkout_handler(_, pre_checkout: PreCheckoutQuery):
    await pre_checkout.answer(ok=True)


@Client.on_message(filters.successful_payment & filters.private)
@db_guard
async def successful_star_payment(client: Client, message: Message):
    sp = message.successful_payment
    payload = sp.invoice_payload or ""
    if not payload.startswith("vip:"):
        return
    try:
        _, uid_str, secs_str = payload.split(":", 2)
        target_id = int(uid_str)
        seconds = int(secs_str)
    except Exception:
        return

    new_exp = await db.add_premium(target_id, seconds)
    dur_str = format_duration(seconds)
    exp_str = _fmt_exp(new_exp)

    pic = (await db.get_settings()).get("plan_pic") or ""
    text = (
        f"<b>Congratulations! Your VIP Premium is Active!</b>\n\n"
        f"<b>Paid:</b> {sp.total_amount} Stars\n"
        f"<b>Plan Duration:</b> {dur_str}\n"
        f"<b>Expires On:</b> {exp_str}\n\n"
        "Enjoy instant, ad-free file access!"
    )
    try:
        if pic:
            await message.reply_photo(pic, caption=text)
        else:
            await message.reply_text(text)
    except Exception:
        await message.reply_text(text)
    try:
        await client.send_message(
            config.LOG_CHANNEL_ID,
            f"<b>TG Stars Payment Received</b>\n"
            f"User: {message.from_user.mention} (<code>{target_id}</code>)\n"
            f"Amount: <b>{sp.total_amount} Stars</b>\n"
            f"Plan: <b>{dur_str}</b> | Expires: {exp_str}",
        )
    except Exception:
        pass


# ---------- SET PLAN (OWNER) ----------
@Client.on_message(filters.command("setplan") & filters.private & admin_filter)
async def setplan_cmd(_, message: Message):
    _PLAN_SETUP[message.from_user.id] = {"step": "msg"}
    await message.reply_text(
        "<b>Set VIP Plan</b>\n\n"
        "Step 1: Send the complete plan message (rates, UPI ID, benefits, durations like <code>1d</code>, <code>7d</code>, <code>30d</code>).\n"
        "The Approve buttons on payment screenshots will automatically match the durations in your message!"
    )


@Client.on_message(filters.private & admin_filter & ~filters.command(["cancel", "skip"]), group=4)
@db_guard
async def catch_plan_setup(_, message: Message):
    uid = message.from_user.id
    if uid not in _PLAN_SETUP:
        return
    state = _PLAN_SETUP[uid]
    if state["step"] == "msg" and message.text:
        plan_text = message.text.html if hasattr(message.text, "html") else message.text
        parsed = parse_plan_durations(message.text)
        state["plan_msg"] = plan_text
        state["plan_durations"] = parsed or [
            {"label": "1d", "seconds": 86400},
            {"label": "7d", "seconds": 7 * 86400},
            {"label": "30d", "seconds": 30 * 86400},
        ]
        state["step"] = "qr"
        labels = ", ".join(p["label"] for p in state["plan_durations"])
        await message.reply_text(
            f"Plan message saved!\nDetected Approve buttons: <b>{labels}</b>\n\n"
            "Step 2: Now send your <b>UPI QR image</b> (or send <code>/skip</code> to keep no/previous image)."
        )
        return
    if state["step"] == "qr" and message.photo:
        _PLAN_SETUP.pop(uid)
        await db.update_settings(
            plan_msg=state["plan_msg"],
            plan_pic=message.photo.file_id,
            plan_durations=state["plan_durations"],
        )
        await message.reply_text("Plan message, QR image, and Approve buttons updated successfully!")


# ---------- PAYMENT SCREENSHOT (USER -> OWNER) ----------
@Client.on_callback_query(filters.regex("^send_payment_ss$"))
async def send_ss_cb(_, query: CallbackQuery):
    uid = query.from_user.id
    now = time.time()
    if now - _SS_COOLDOWN.get(uid, 0) < 30:
        await query.answer("Please wait 30 seconds before sending another screenshot.", show_alert=True)
        return
    _WAITING_SS.add(uid)
    await query.message.reply_text(
        "Please send your <b>payment screenshot</b> (UPI or Channel Stars) now.\n"
        "<i>Note: Verification is manual and may take some time.</i>"
    )
    await query.answer()


@Client.on_message(filters.photo & filters.private, group=5)
@db_guard
async def receive_payment_ss(client: Client, message: Message):
    uid = message.from_user.id
    if uid not in _WAITING_SS:
        return
    _WAITING_SS.discard(uid)
    _SS_COOLDOWN[uid] = time.time()

    settings = await db.get_settings()
    durations = settings.get("plan_durations") or [
        {"label": "7d", "seconds": 7 * 86400},
        {"label": "30d", "seconds": 30 * 86400},
    ]
    rows = []
    row = []
    for d in durations:
        row.append(InlineKeyboardButton(f"Approve {d['label']}", callback_data=f"pay_ok:{uid}:{d['seconds']}"))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([InlineKeyboardButton("Reject", callback_data=f"pay_no:{uid}")])

    cap = (
        f"<b>Payment Screenshot Received</b>\n\n"
        f"<b>User:</b> {message.from_user.mention}\n"
        f"<b>ID:</b> <code>{uid}</code>\n"
        f"<b>Username:</b> @{message.from_user.username or 'N/A'}"
    )
    try:
        await client.send_photo(
            config.LOG_CHANNEL_ID,
            message.photo.file_id,
            caption=cap,
            reply_markup=InlineKeyboardMarkup(rows),
        )
    except Exception:
        await client.send_photo(
            config.OWNER_ID,
            message.photo.file_id,
            caption=cap,
            reply_markup=InlineKeyboardMarkup(rows),
        )
    await message.reply_text(
        "Screenshot submitted!\n<i>Verification is manual and may take some time. You will be notified once approved.</i>"
    )


@Client.on_callback_query(filters.regex(r"^pay_ok:(\d+):(\d+)$"))
@db_guard
async def pay_approve_cb(client: Client, query: CallbackQuery):
    if query.from_user.id != config.OWNER_ID and not await db.is_admin(query.from_user.id):
        await query.answer("Admin only.", show_alert=True)
        return
    target_id = int(query.matches[0].group(1))
    seconds = int(query.matches[0].group(2))
    new_exp = await db.add_premium(target_id, seconds)
    dur_str = format_duration(seconds)
    exp_str = _fmt_exp(new_exp)

    try:
        await client.send_message(
            target_id,
            f"<b>Congratulations! Your VIP Premium is Active!</b>\n\n"
            f"<b>Plan Duration:</b> {dur_str}\n"
            f"<b>Expires On:</b> {exp_str}\n\n"
            "Enjoy direct, ad-free file access!",
        )
    except Exception:
        pass
    try:
        await query.message.edit_caption(
            f"{query.message.caption or ''}\n\n<b>APPROVED ({dur_str})</b> by {query.from_user.first_name}",
            reply_markup=None,
        )
    except Exception:
        try:
            await query.message.edit_text(
                f"{query.message.caption or ''}\n\n<b>APPROVED ({dur_str})</b> by {query.from_user.first_name}",
                reply_markup=None,
            )
        except Exception:
            pass
    await query.answer("Premium activated!")


@Client.on_callback_query(filters.regex(r"^pay_no:(\d+)$"))
@db_guard
async def pay_reject_cb(client: Client, query: CallbackQuery):
    if query.from_user.id != config.OWNER_ID and not await db.is_admin(query.from_user.id):
        await query.answer("Admin only.", show_alert=True)
        return
    target_id = int(query.matches[0].group(1))
    uid = query.from_user.id
    _WAITING_REJECT_REASON[uid] = {
        "target_id": target_id,
        "chat_id": query.message.chat.id,
        "message_id": query.message.id,
    }
    prompt = (
        f"<b>Rejection needed for user</b> <code>{target_id}</code>\n\n"
        "Reply directly to this message with the <b>rejection reason &amp; warning</b> "
        "(or send <code>default</code> for a standard rejection).\n"
        "You can also send the reason in a private chat with this bot.\n"
        "Send <code>/cancel</code> to abort the rejection."
    )
    try:
        await query.message.reply_text(prompt)
    except Exception:
        pass
    try:
        await client.send_message(uid, prompt)
    except Exception:
        pass
    await query.answer()


@Client.on_message(filters.text & admin_filter & ~filters.command(["cancel", "skip"]), group=6)
async def catch_reject_reason(client: Client, message: Message):
    uid = message.from_user.id
    state = _WAITING_REJECT_REASON.get(uid)
    if not state:
        return
    text = message.text.strip()
    if text.startswith("/"):
        return
    prompt_chat = state.get("chat_id")
    is_private = message.chat.id == uid  # private chat -> chat.id == user id
    in_same_chat = message.chat.id == prompt_chat
    if not (is_private or in_same_chat):
        return
    _WAITING_REJECT_REASON.pop(uid, None)
    target_id = state["target_id"]
    reason = text
    if reason.lower() == "default":
        text_out = (
            "<b>Payment Verification Rejected</b>\n\n"
            "We could not verify your payment screenshot. Please double-check your payment and contact the admin if needed."
        )
    else:
        text_out = f"<b>Payment Verification Rejected</b>\n\n<b>Reason / Warning:</b> {reason}"
    try:
        await client.send_message(target_id, text_out)
    except Exception:
        pass
    try:
        await message.reply_text(f"✅ Rejection sent to user <code>{target_id}</code>.")
    except Exception:
        pass


@Client.on_message(filters.command("cancel") & filters.private & admin_filter)
async def cancel_reject_cmd(_, message: Message):
    uid = message.from_user.id
    if uid in _WAITING_REJECT_REASON:
        _WAITING_REJECT_REASON.pop(uid, None)
        await message.reply_text("Rejection aborted.")
    else:
        await message.reply_text(f"No pending rejection for you.")


# ---------- MANUAL PREMIUM COMMANDS ----------
@Client.on_message(filters.command("addpremium") & filters.private & admin_filter)
@db_guard
async def addpremium_cmd(client: Client, message: Message):
    if len(message.command) < 3:
        await message.reply_text("Usage: <code>/addpremium &lt;user_id&gt; &lt;duration e.g. 7d, 30d, 1d&gt;</code>")
        return
    try:
        target_id = int(message.command[1])
    except ValueError:
        await message.reply_text("Invalid user ID.")
        return
    secs = parse_duration(message.command[2])
    if not secs:
        await message.reply_text("Invalid duration. Examples: <code>1d</code>, <code>7d</code>, <code>30d</code>, <code>1y</code>")
        return
    new_exp = await db.add_premium(target_id, secs)
    try:
        await client.send_message(
            target_id,
            f"<b>Congratulations! You received VIP Premium!</b>\n\n"
            f"<b>Duration:</b> {format_duration(secs)}\n"
            f"<b>Expires On:</b> {_fmt_exp(new_exp)}",
        )
    except Exception:
        pass
    await message.reply_text(f"Added <b>{format_duration(secs)}</b> VIP to <code>{target_id}</code>.\nExpires: {_fmt_exp(new_exp)}")


@Client.on_message(filters.command(["delpremium", "remove_premium"]) & filters.private & admin_filter)
@db_guard
async def delpremium_cmd(_, message: Message):
    if len(message.command) < 2:
        await message.reply_text("Usage: <code>/delpremium &lt;user_id&gt;</code>")
        return
    await db.del_premium(int(message.command[1]))
    await message.reply_text(f"Removed VIP from <code>{message.command[1]}</code>.")


@Client.on_message(filters.command(["premiumusers", "premium_users"]) & filters.private & admin_filter)
@db_guard
async def list_premium_cmd(_, message: Message):
    users = await db.list_premium()
    if not users:
        await message.reply_text("No active VIP users.")
        return
    lines = [f"<b>Active VIP Users ({len(users)}):</b>\n"]
    for u in users[:50]:
        lines.append(f"• <code>{u['user_id']}</code> — expires {_fmt_exp(u['expires_at'])}")
    await message.reply_text("\n".join(lines))


# ---------- REDEEM CODES ----------
@Client.on_message(filters.command("genpre") & filters.private & admin_filter)
@db_guard
async def genpre_cmd(_, message: Message):
    if len(message.command) < 2:
        await message.reply_text("Usage: <code>/genpre &lt;duration&gt; [count] [max_uses]</code>\nExample: <code>/genpre 7d 5 1</code>")
        return
    secs = parse_duration(message.command[1])
    if not secs:
        await message.reply_text("Invalid duration. Examples: <code>1d</code>, <code>7d</code>, <code>100d</code>")
        return
    count = int(message.command[2]) if len(message.command) > 2 and message.command[2].isdigit() else 1
    max_uses = int(message.command[3]) if len(message.command) > 3 and message.command[3].isdigit() else 1
    count = max(1, min(count, 50))
    max_uses = max(1, min(max_uses, 1000))

    codes = await db.create_redeem_codes(secs, count=count, max_uses=max_uses)
    code_lines = "\n".join(f"<code>/redeem {c}</code>" for c in codes)
    await message.reply_text(
        f"<b>Generated {len(codes)} Redeem Code(s)</b>\n"
        f"Duration: <b>{format_duration(secs)}</b> | Max uses/code: <b>{max_uses}</b> (1 per user)\n\n"
        f"{code_lines}"
    )


@Client.on_message(filters.command("redeem") & filters.private)
@db_guard
async def redeem_cmd(_, message: Message):
    if len(message.command) < 2:
        await message.reply_text("Usage: <code>/redeem VIP-XXXXXXXX</code>")
        return
    ok, msg, new_exp = await db.redeem_code(message.command[1], message.from_user.id)
    if not ok:
        await message.reply_text(f"{msg}")
        return
    await message.reply_text(
        f"<b>Congratulations! {msg}</b>\n\n"
        f"Your VIP Premium is active until <b>{_fmt_exp(new_exp)}</b>."
    )
