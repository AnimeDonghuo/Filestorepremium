import time
from datetime import datetime, timezone
from pyrogram import Client, filters
from pyrogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton
from database import db
from utils.filters import admin_filter
from utils.helpers import parse_duration, format_duration, parse_plan_durations
import config

_PLAN_SETUP: dict[int, dict] = {}
_WAITING_SS: set[int] = set()
_SS_COOLDOWN: dict[int, float] = {}
_WAITING_REJECT_REASON: dict[int, int] = {}  # owner_id -> target_user_id


def _fmt_exp(ts: int) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


# ---------- SHOW PLAN (USER) ----------
@Client.on_callback_query(filters.regex("^show_plan$"))
async def show_plan_cb(_, query: CallbackQuery):
    settings = await db.get_settings()
    msg = settings.get("plan_msg") or config.DEFAULT_PLAN_MSG
    pic = settings.get("plan_pic") or ""
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("Send Payment Screenshot", callback_data="send_payment_ss")],
        [InlineKeyboardButton("Close", callback_data="close_msg")],
    ])
    if pic:
        await query.message.reply_photo(pic, caption=msg, reply_markup=kb)
    else:
        await query.message.reply_text(msg, reply_markup=kb)
    await query.answer()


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
        "Please send your <b>payment screenshot</b> (UPI, Channel Stars, or Gift to Owner) now.\n"
        "<i>Note: Verification is manual and may take some time.</i>"
    )
    await query.answer()


@Client.on_message(filters.photo & filters.private, group=5)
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
    await query.message.edit_caption(
        f"{query.message.caption or ''}\n\n<b>APPROVED ({dur_str})</b> by {query.from_user.first_name}",
        reply_markup=None,
    )
    await query.answer("Premium activated!")


@Client.on_callback_query(filters.regex(r"^pay_no:(\d+)$"))
async def pay_reject_cb(_, query: CallbackQuery):
    if query.from_user.id != config.OWNER_ID and not await db.is_admin(query.from_user.id):
        await query.answer("Admin only.", show_alert=True)
        return
    target_id = int(query.matches[0].group(1))
    _WAITING_REJECT_REASON[query.from_user.id] = target_id
    await query.message.reply_text(
        f"Send the <b>rejection reason & warning</b> for user <code>{target_id}</code> (or send <code>default</code> for a standard rejection)."
    )
    await query.answer()


@Client.on_message(filters.text & filters.private & admin_filter, group=6)
async def catch_reject_reason(client: Client, message: Message):
    uid = message.from_user.id
    if uid not in _WAITING_REJECT_REASON:
        return
    if message.text.startswith("/"):
        return
    target_id = _WAITING_REJECT_REASON.pop(uid)
    reason = message.text.strip()
    if reason.lower() == "default":
        text = (
            "<b>Payment Verification Rejected</b>\n\n"
            "We could not verify your payment screenshot. Please double-check your payment and contact the admin if needed."
        )
    else:
        text = f"<b>Payment Verification Rejected</b>\n\n<b>Reason / Warning:</b> {reason}"
    try:
        await client.send_message(target_id, text)
    except Exception:
        pass
    await message.reply_text(f"Rejection sent to user <code>{target_id}</code>.")


# ---------- MANUAL PREMIUM COMMANDS ----------
@Client.on_message(filters.command("addpremium") & filters.private & admin_filter)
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
async def delpremium_cmd(_, message: Message):
    if len(message.command) < 2:
        await message.reply_text("Usage: <code>/delpremium &lt;user_id&gt;</code>")
        return
    await db.del_premium(int(message.command[1]))
    await message.reply_text(f"Removed VIP from <code>{message.command[1]}</code>.")


@Client.on_message(filters.command(["premiumusers", "premium_users"]) & filters.private & admin_filter)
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
