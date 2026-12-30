import logging
import time
from datetime import datetime, timezone
from pyrogram import Client, filters
from pyrogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton, LabeledPrice, PreCheckoutQuery
from database import db
from utils.filters import owner_filter
from utils.helpers import parse_duration, format_duration, notify_log_channel
import config
from utils.guard import db_guard
from utils.helpers import parse_plan_details
from utils.qrcode_util import upi_qr_bytes

log = logging.getLogger(__name__)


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
    except Exception as e:
        log.warning("_resolve_public_url failed for file_id: %s", e)
    return None


async def _photo_meta(url: str):
    """Fetch a public image URL and return (size, width, height) or None.

    The Stars invoice's photo must carry a real size and image dimensions —
    without them pyrogram builds an InputWebDocument with None fields and the
    send fails.
    """
    if not url:
        return None
    try:
        import aiohttp
        async with aiohttp.ClientSession() as session:
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=20)) as resp:
                if resp.status != 200:
                    return None
                data = await resp.read()
        if not data:
            return None
        w = h = None
        try:
            from PIL import Image
            import io
            img = Image.open(io.BytesIO(data))
            w, h = img.size
        except Exception:
            return None  # cannot supply dimensions — drop the photo instead of crashing
        return len(data), w, h
    except Exception as e:
        log.warning("_photo_meta failed for %s: %s", url, e)
        return None

_PLAN_SETUP: dict[int, dict] = {}
_WAITING_SS: set[int] = set()
_SS_COOLDOWN: dict[int, float] = {}
_WAITING_REJECT_REASON: dict[int, dict] = {}  # owner_id -> {target_id, chat_id, message_id}


def _fmt_exp(ts: int) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


# ---------- SHOW PLAN (USER) ----------
def _stored_plan_price(settings: dict, seconds: int) -> int | None:
    for d in (settings.get("plan_durations") or []):
        try:
            if int(d["seconds"]) == seconds:
                price = d.get("price")
                return int(price) if price is not None else None
        except Exception:
            continue
    return None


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


def _plan_durations(settings: dict) -> list[dict]:
    return settings.get("plan_durations") or [
        {"label": "1 Month", "seconds": 30 * 86400, "price": 50},
        {"label": "3 Months", "seconds": 90 * 86400, "price": 125},
        {"label": "6 Months", "seconds": 180 * 86400, "price": 250},
        {"label": "1 Year", "seconds": 365 * 86400, "price": 500},
    ]


def _plan_rows(settings: dict, trial_used: bool = False) -> list[list[InlineKeyboardButton]]:
    """Plan panel rows: plans, 1-day free trial (once), payment, close."""
    rows = []
    row = []
    for d in _plan_durations(settings):
        secs = int(d["seconds"])
        price = d.get("price")
        inr = int(price) if price is not None else _plan_price(secs)[0]
        row.append(InlineKeyboardButton(f"{d['label']} — ₹{inr}", callback_data=f"sel_plan:{secs}:{d['label']}"))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    if not trial_used:
        rows.append([InlineKeyboardButton("🎁 1-Day Free Trial — FREE", callback_data="trial_claim")])
    rows.append([InlineKeyboardButton("Send Payment Screenshot", callback_data="send_payment_ss")])
    rows.append([InlineKeyboardButton("Close", callback_data="close_msg")])
    return rows


@Client.on_callback_query(filters.regex("^show_plan$"))
@db_guard
async def show_plan_cb(_, query: CallbackQuery):
    settings = await db.get_settings()
    msg = settings.get("plan_msg") or config.DEFAULT_PLAN_MSG
    pic = settings.get("plan_pic") or ""
    trial_used = False
    try:
        trial_used = await db.has_trial(query.from_user.id)
    except Exception:
        pass
    rows = _plan_rows(settings, trial_used=trial_used)
    kb = InlineKeyboardMarkup(rows)

    # Back from the payment / selection panel: take the user back in place —
    # edit the current message instead of sending another plan panel.
    if query.message.reply_to_message:
        try:
            if query.message.photo:
                # Replace the current media with the stored plan photo (if any)
                # so the panel ends up showing the plan, not the payment QR.
                if pic:
                    try:
                        from pyrogram.types import InputMediaPhoto
                        await query.message.edit_media(InputMediaPhoto(pic, caption=msg), reply_markup=kb)
                    except Exception:
                        await query.message.edit_caption(msg, reply_markup=kb)
                else:
                    await query.message.edit_caption(msg, reply_markup=kb)
            else:
                await query.message.edit_text(msg, reply_markup=kb)
            await query.answer()
            return
        except Exception:
            pass  # fall through to the fresh-send path

    # Auto-generate the plan QR if none is stored (needs a UPI ID). Saved to
    # settings so the next plan post is instant.
    qr_buf = None
    if not pic:
        upi_id = settings.get("upi_id") or ""
        if upi_id:
            try:
                qr_buf = upi_qr_bytes(upi_id, amount=None, name="VIP Premium", note="VIP Premium")
            except Exception:
                qr_buf = None
    if qr_buf is not None:
        try:
            sent = await query.message.reply_photo(qr_buf, caption=msg, reply_markup=kb)
            if sent and sent.photo and sent.photo.file_id:
                await db.update_settings(plan_pic=sent.photo.file_id)
            await query.answer()
            return
        except Exception:
            pass  # fall through to the text path
    if pic:
        await query.message.reply_photo(pic, caption=msg, reply_markup=kb)
    else:
        await query.message.reply_text(msg, reply_markup=kb)
    await query.answer()


# ---------- 1-DAY FREE TRIAL (once per account) ----------
_TRIAL_SECONDS = 86400  # 1 day


def _trial_buttons(used: bool = False) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("⬅️ Back to Plans", callback_data="show_plan")],
    ]) if used else InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ Claim 1-Day Free Trial", callback_data="trial_use")],
        [InlineKeyboardButton("⬅️ Back to Plans", callback_data="show_plan")],
    ])


@Client.on_callback_query(filters.regex("^trial_claim$"))
@db_guard
async def trial_claim_cb(client: Client, query: CallbackQuery):
    """Show the claim confirmation for the 1-day free trial.

    The trial is visible once per account; if it was already claimed the
    button is hidden and this callback refuses — no exceptions.
    """
    uid = query.from_user.id
    try:
        used = await db.has_trial(uid)
    except Exception:
        used = False
    if used:
        await query.answer("You already claimed your 1-day free trial — it can only be claimed once per account.", show_alert=True)
        # Refresh the plan panel without the trial button.
        try:
            settings = await db.get_settings()
            msg = settings.get("plan_msg") or config.DEFAULT_PLAN_MSG
            if query.message.photo:
                await query.message.edit_caption(msg, reply_markup=InlineKeyboardMarkup(_plan_rows(settings, trial_used=True)))
            else:
                await query.message.edit_text(msg, reply_markup=InlineKeyboardMarkup(_plan_rows(settings, trial_used=True)))
        except Exception:
            pass
        return
    text = (
        "<b>🎁 Free 1-Day VIP Trial</b>\n\n"
        "Tap the button below to claim your <b>1-day VIP trial</b> — no payment, once per account.\n"
        "You get <b>instant VIP</b> for 1 day."
    )
    try:
        if query.message.photo:
            # Keep the existing plan photo; replace the caption only.
            await query.message.edit_caption(text, reply_markup=_trial_buttons())
        else:
            await query.message.edit_text(text, reply_markup=_trial_buttons())
    except Exception:
        await query.message.reply_text(text, reply_markup=_trial_buttons())
    await query.answer()


@Client.on_callback_query(filters.regex("^trial_use$"))
@db_guard
async def trial_use_cb(client: Client, query: CallbackQuery):
    """Claim the 1-day free trial — once per account, enforced server-side."""
    uid = query.from_user.id
    try:
        used = await db.has_trial(uid)
    except Exception:
        used = False
    if used:
        await query.answer("You already claimed your 1-day free trial — it can only be claimed once per account.", show_alert=True)
        return
    new_exp = await db.add_premium(uid, _TRIAL_SECONDS)
    await db.mark_trial_used(uid)
    exp_str = _fmt_exp(new_exp)
    claimed_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    text = (
        "<b>🎉 Free 1-Day VIP Trial — Activated!</b>\n\n"
        f"You now have <b>1 day of VIP</b>, active until <b>{exp_str}</b>.\n\n"
        "<i>Instant direct file access, no ads. Come back anytime — lower-quality buttons stay free for everyone.</i>"
    )
    try:
        user = query.from_user
        mention = getattr(user, "mention", None) or f"<code>{uid}</code>"
        username = getattr(user, "username", None)
        await notify_log_channel(
            client,
            f"🎁 <b>Free 1-Day Trial Claimed</b>\n\n"
            f"<b>User:</b> {mention}\n"
            f"<b>ID:</b> <code>{uid}</code>\n"
            f"<b>Username:</b> {'@' + username if username else '—'}\n"
            f"<b>Plan:</b> 1 day free trial (no payment)\n"
            f"<b>Claimed At:</b> {claimed_at}\n"
            f"<b>Expires On:</b> {exp_str}\n"
            f"<b>Limit:</b> once per account",
        )
    except Exception:
        pass
    try:
        await client.send_message(
            uid,
            "<b>🎉 Welcome to VIP!</b>\n\n"
            "Your free <b>1-day VIP trial</b> is active.\n"
            f"<b>Expires On:</b> {exp_str}",
        )
    except Exception:
        pass
    try:
        if query.message.photo:
            await query.message.edit_caption(text, reply_markup=_trial_buttons(used=True))
        else:
            await query.message.edit_text(text, reply_markup=_trial_buttons(used=True))
    except Exception:
        pass
    await query.answer("Free 1-Day Trial activated!")


@Client.on_callback_query(filters.regex(r"^sel_plan:(\d+):(.+)$"))
@db_guard
async def select_plan_cb(_, query: CallbackQuery):
    secs = int(query.matches[0].group(1))
    label = query.matches[0].group(2)
    settings = await db.get_settings()
    stored = _stored_plan_price(settings, secs)
    inr, stars = (stored, None) if stored is not None else _plan_price(secs)
    if stars is None:
        stars = _plan_price(secs)[1]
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
async def pay_upi_cb(client: Client, query: CallbackQuery):
    secs = int(query.matches[0].group(1))
    inr = int(query.matches[0].group(2))
    settings = await db.get_settings()
    upi_id = settings.get("upi_id") or ""
    label = next((d["label"] for d in (settings.get("plan_durations") or [])
                  if int(d.get("seconds", 0)) == secs), "plan")
    caption = (
        f"<b>💳 UPI Payment — ₹{inr} ({format_duration(secs)})</b>\n\n"
        f"<b>Plan:</b> {label}\n"
        f"<b>Amount:</b> ₹{inr} (scan the QR — only this amount is shown)\n\n"
        "1. Pay the amount using any UPI app or scan the QR.\n"
        "2. Tap <b>Send Payment Screenshot</b> below.\n"
        "<i>Note: Verification is manual and may take a little time.</i>"
    )
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("Send Payment Screenshot", callback_data="send_payment_ss")],
        [InlineKeyboardButton("⬅️ Back to Plans", callback_data="show_plan")],
    ])

    # Payment panel — edit the message in place (no new message sent).
    payment_text = (
        f"<b>💳 UPI Payment — ₹{inr} ({format_duration(secs)})</b>\n\n"
        f"<b>Plan:</b> {label}\n"
        f"<b>Amount:</b> ₹{inr} (only this amount is shown)\n\n"
        f"<b>UPI ID:</b> <code>{upi_id or 'Not set — contact admin'}</code>\n\n"
        "1. Pay the amount using any UPI app, or scan the QR shown above.\n"
        "2. Tap <b>Send Payment Screenshot</b> below.\n"
        "<i>Note: Verification is manual and may take a little time.</i>"
    )
    try:
        # Prefer regenerating the QR right here so the payment state stays in
        # the same message (same QR shows the exact amount).
        qr_img = None
        if upi_id:
            try:
                qr_img = upi_qr_bytes(upi_id, amount=inr, name="VIP Premium", note=f"{label} VIP")
            except Exception:
                qr_img = None
        if qr_img:
            try:
                from pyrogram.types import InputMediaPhoto
                # BytesIO uploads need a filename for pyrogram's upload path.
                try:
                    qr_img.name = "qr.png"
                except Exception:
                    pass
                await query.message.edit_media(InputMediaPhoto(qr_img, caption=payment_text), reply_markup=kb)
                await query.answer()
                return
            except Exception:
                pass
        # Fallback: keep the existing media, edit caption/text in place.
        if query.message.photo:
            await query.message.edit_caption(payment_text, reply_markup=kb)
        else:
            await query.message.edit_text(payment_text, reply_markup=kb)
        await query.answer()
        return
    except Exception:
        pass  # fall through to the fresh-send path

    if upi_id:
        try:
            qr_buf = upi_qr_bytes(upi_id, amount=inr, name="VIP Premium", note=f"{label} VIP")
            await query.message.reply_photo(qr_buf, caption=caption, reply_markup=kb)
            await query.answer()
            return
        except Exception as e:
            # Fall through to the text path if QR generation fails
            print("QR generation failed:", e)
    text = (
        f"<b>💳 UPI Payment — ₹{inr} ({format_duration(secs)})</b>\n\n"
        f"<b>Plan:</b> {label}\n"
        f"<b>UPI ID:</b> <code>{upi_id or 'Not set — contact admin'}</code>\n\n"
        "1. Pay the amount using any UPI app, or scan the QR below.\n"
        "2. Tap <b>Send Payment Screenshot</b> below.\n"
        "<i>Note: Verification is manual and may take a little time.</i>"
    )
    await query.message.reply_text(text, reply_markup=kb)
    await query.answer()


@Client.on_message(filters.command("setupi") & filters.private & owner_filter)
@db_guard
async def setupi_cmd(client: Client, message: Message):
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
    # If a plan is configured but has no QR image, generate one straight from the UPI ID
    try:
        settings = await db.get_settings()
        if settings.get("plan_msg") and not (settings.get("plan_pic") or "").strip():
            qr_buf = upi_qr_bytes(upi, amount=None, name="VIP Premium", note="VIP Premium")
            sent = await message.reply_photo(
                qr_buf,
                caption=f"<b>Auto-generated plan QR</b>\n<b>UPI ID:</b> <code>{upi}</code>",
            )
            if sent and sent.photo and sent.photo.file_id:
                await db.update_settings(plan_pic=sent.photo.file_id)
                await message.reply_text("✅ Plan QR generated from your UPI ID.")
    except Exception:
        pass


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
    stars_text = (
        "<b>Pay with Telegram Stars</b>\n\n"
        "Select a plan below for <b>instant automatic VIP activation</b>:"
    )
    # Edit in place when this was sent as part of the plan flow (no duplicate).
    if query.message.reply_to_message:
        try:
            if query.message.photo:
                await query.message.edit_caption(stars_text, reply_markup=InlineKeyboardMarkup(rows))
            else:
                await query.message.edit_text(stars_text, reply_markup=InlineKeyboardMarkup(rows))
            await query.answer()
            return
        except Exception:
            pass
    await query.message.reply_text(
        stars_text,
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
    # so the Stars invoice looks exactly like the plan post. Auto-generate the
    # QR from the UPI ID when the stored plan pic is missing.
    pic = settings.get("plan_pic") or ""
    if not pic:
        upi_id = settings.get("upi_id") or ""
        if upi_id:
            try:
                qr_buf = upi_qr_bytes(upi_id, amount=None, name="VIP Premium", note="VIP Premium")
                sent = await query.message.reply_photo(qr_buf)
                pic = sent.photo.file_id if sent and sent.photo else ""
                if pic:
                    await db.update_settings(plan_pic=pic)
            except Exception:
                pic = ""
    photo_url = None
    photo_size = photo_width = photo_height = None
    if pic:
        photo_url = await _resolve_public_url(pic)
        if photo_url:
            meta = await _photo_meta(photo_url)
            if meta:
                photo_size, photo_width, photo_height = meta
            else:
                # Photo can't be verified — send the invoice without it rather
                # than crashing on an unsized InputWebDocument.
                photo_url = None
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
            inv["photo_size"] = photo_size
            inv["photo_width"] = photo_width
            inv["photo_height"] = photo_height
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
@Client.on_message(filters.command("setplan") & filters.private & owner_filter)
async def setplan_cmd(_, message: Message):
    uid = message.from_user.id
    _PLAN_SETUP[uid] = {"step": "msg", "plan_msg": "", "durations": None}
    await message.reply_text(
        "<b>Set VIP Plan</b>\n\n"
        "Step 1 of 2: Send the <b>complete plan message</b> — rates/prices, UPI ID, benefits, durations like <code>1d</code>, <code>7d</code>, <code>30d</code>.\n"
        "I'll analyze it and ask you to confirm — nothing is saved until you do."
    )


@Client.on_callback_query(filters.regex(r"^plan_confirm:(yes|edit)$"))
@db_guard
async def plan_confirm_cb(client: Client, query: CallbackQuery):
    uid = query.from_user.id
    state = _PLAN_SETUP.get(uid)
    if not state:
        await query.answer("No pending plan setup. Send /setplan again.", show_alert=True)
        return
    choice = query.matches[0].group(1)
    if choice == "edit":
        state["step"] = "msg"
        await query.message.edit_text("✏️ Take your time — send the updated plan message.", reply_markup=None)
        await query.answer()
        return
    # choice == "yes" → analyze, save, then share the QR as the final step
    parsed = parse_plan_details(state.get("plan_msg", ""))
    if not parsed:
        await query.message.edit_text(
            "⚠️ I couldn't detect any durations (e.g. <code>1d</code>, <code>7d</code>, <code>30d</code>, <code>1mo</code>) in the plan message.\n"
            "Send /setplan again and use clear durations with prices."
        )
        await query.answer("No durations found — nothing saved.", show_alert=True)
        return
    state["durations"] = parsed
    state["step"] = "qr"

    # persist plan message + durations straight away
    await db.update_settings(plan_msg=state["plan_msg"], plan_durations=parsed)
    labels = ", ".join(
        f"{p['label']} — ₹{p['price'] if p['price'] is not None else '?'}" for p in parsed
    )
    await query.message.edit_text(
        f"✅ Plan saved!\nDetected Approve buttons: <b>{labels}</b>\n\n"
        "Generating the UPI QR…"
    )
    await query.answer("Plan saved ✓")

    # ---- FINAL STEP: share the QR (auto-generated from the UPI ID) ----
    settings = await db.get_settings()
    upi_id = settings.get("upi_id") or ""
    if not upi_id:
        await query.message.reply_text(
            "<b>UPI ID is not set — can't generate the QR.</b>\n"
            "Set it with <code>/setupi yourname@upi</code>, then send your own QR photo now and I'll save it."
        )
        return
    try:
        qr_buf = upi_qr_bytes(upi_id, amount=None, name="VIP Premium", note="VIP Premium")
        sent = await query.message.reply_photo(
            qr_buf,
            caption=f"<b>✅ UPI QR (auto-generated)</b>\n\n<b>UPI ID:</b> <code>{upi_id}</code>\n\n"
                    f"<i>Only the plan amounts you set are charged. For a specific plan, tap <b>{labels.split(',')[0]}</b> below to get its amount-specific QR.</i>",
        )
        if sent and sent.photo and sent.photo.file_id:
            await db.update_settings(plan_pic=sent.photo.file_id)
            await query.message.reply_text("QR generated from your UPI ID and saved as the plan QR. 🎉")
        else:
            await query.message.reply_text("QR generated — but the file_id couldn't be stored. Send your own QR photo to keep it.")
    except Exception as e:
        await query.message.reply_text(f"⚠️ Couldn't generate the QR ({e}). Send your own QR photo now and I'll save it.")


@Client.on_message(filters.private & owner_filter & ~filters.command(["cancel", "skip"]), group=4)
@db_guard
async def catch_plan_setup(client: Client, message: Message):
    uid = message.from_user.id
    state = _PLAN_SETUP.get(uid)
    if not state:
        return
    text = message.text or ""

    if state["step"] == "msg":
        if not text:
            await message.reply_text("Please send the plan message text (with durations + prices).")
            return
        plan_text = text.html if hasattr(text, "html") else str(text)
        state["plan_msg"] = plan_text
        await message.reply_text(
            f"Here is what you sent:\n<blockquote>{plan_text}</blockquote>\n\nIs that your final plan message?",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("✅ Yes, analyze & save", callback_data="plan_confirm:yes"),
                InlineKeyboardButton("✏️ Edit", callback_data="plan_confirm:edit"),
            ]]),
        )
        return

    if state["step"] == "qr":
        if message.photo:
            _PLAN_SETUP.pop(uid, None)
            await db.update_settings(plan_pic=message.photo.file_id)
            await message.reply_text("QR image saved. <b>Plan fully set!</b> 🎉")
            return
        await message.reply_text(
            "🖼 I'm waiting for your <b>UPI QR photo</b> — send it now to replace the auto-generated one "
            "(or send <code>/cancel</code> to stop). The plan is already saved ✅"
        )
        return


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
        {"label": "1 Month", "seconds": 30 * 86400},
        {"label": "3 Months", "seconds": 90 * 86400},
        {"label": "6 Months", "seconds": 180 * 86400},
        {"label": "1 Year", "seconds": 365 * 86400},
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
    if query.from_user.id != config.OWNER_ID:
        await query.answer("Only the owner can approve payments.", show_alert=True)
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
    if query.from_user.id != config.OWNER_ID:
        await query.answer("Only the owner can reject payments.", show_alert=True)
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


@Client.on_message(filters.text & owner_filter & ~filters.command(["cancel", "skip"]), group=6)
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


@Client.on_message(filters.command("cancel") & filters.private & owner_filter)
async def cancel_reject_cmd(_, message: Message):
    uid = message.from_user.id
    if uid in _PLAN_SETUP:
        _PLAN_SETUP.pop(uid, None)
        await message.reply_text("Plan setup aborted. Send /setplan to start over.")
        return
    if uid in _WAITING_REJECT_REASON:
        _WAITING_REJECT_REASON.pop(uid, None)
        await message.reply_text("Rejection aborted.")
    else:
        await message.reply_text("No pending rejection for you.")


# ---------- MANUAL PREMIUM COMMANDS ----------
@Client.on_message(filters.command("addpremium") & filters.private & owner_filter)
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


@Client.on_message(filters.command(["delpremium", "remove_premium"]) & filters.private & owner_filter)
@db_guard
async def delpremium_cmd(_, message: Message):
    if len(message.command) < 2:
        await message.reply_text("Usage: <code>/delpremium &lt;user_id&gt;</code>")
        return
    await db.del_premium(int(message.command[1]))
    await message.reply_text(f"Removed VIP from <code>{message.command[1]}</code>.")


@Client.on_message(filters.command(["premiumusers", "premium_users"]) & filters.private & owner_filter)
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
@Client.on_message(filters.command("genpre") & filters.private & owner_filter)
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
