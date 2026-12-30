from pyrogram import Client, filters
from pyrogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton
from database import db
from utils.filters import admin_filter, owner_filter
import config
from utils.helpers import parse_duration, format_duration, md_urls, notify_log_channel
from utils.guard import db_guard


def _settings_kb(s: dict) -> InlineKeyboardMarkup:
    on = lambda k: "ON" if s.get(k) else "OFF"
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(f"Shortener: {on('shortener_enabled')}", callback_data="tog:shortener_enabled"),
         InlineKeyboardButton(f"Watch Ads: {on('ads_enabled')}", callback_data="tog:ads_enabled")],
        [InlineKeyboardButton(f"Show Plan: {on('plan_enabled')}", callback_data="tog:plan_enabled"),
         InlineKeyboardButton(f"Stars Invoice: {on('stars_invoice_enabled')}", callback_data="tog:stars_invoice_enabled")],
        [InlineKeyboardButton(f"Protect Content: {on('protect_content')}", callback_data="tog:protect_content"),
         InlineKeyboardButton(f"Hide Caption: {on('hide_caption')}", callback_data="tog:hide_caption")],
        [InlineKeyboardButton("Close", callback_data="close_msg")],
    ])


@Client.on_message(filters.command("settings") & filters.private & admin_filter)
@db_guard
async def settings_cmd(client: Client, message: Message):
    s = await db.get_settings()
    text = (
        "<b>Bot Settings Panel</b>\n\n"
        f"• Auto-Delete: <b>{format_duration(s.get('auto_delete', 0)) if s.get('auto_delete') else 'OFF'}</b>\n"
        f"• Shortener URL: <code>{s.get('shortener_url') or 'Not set'}</code>\n"
        f"• Ads URL: <code>{s.get('ads_url') or 'Not set'}</code> ({s.get('ads_count', 2)} ads × {s.get('ads_seconds', 8)}s)\n"
        f"• Free Window: <b>{s.get('free_after_hours', 5)}h → {s.get('relock_after_days', 1)}d</b>\n\n"
        "Tap any button below to toggle:"
    )
    await message.reply_text(text, reply_markup=_settings_kb(s))


@Client.on_callback_query(filters.regex(r"^tog:([a-z_]+)$"))
@db_guard
async def toggle_setting_cb(client: Client, query: CallbackQuery):
    uid_q = query.from_user.id
    if uid_q != config.OWNER_ID and not await db.is_admin(uid_q):
        await query.answer("Only admins can change settings.", show_alert=True)
        return
    key = query.matches[0].group(1)
    s = await db.get_settings()
    new_val = not bool(s.get(key))
    await db.update_settings(**{key: new_val})
    s[key] = new_val
    await query.message.edit_reply_markup(_settings_kb(s))
    await query.answer(f"{key} -> {'ON' if new_val else 'OFF'}")
    await notify_log_channel(client, f"⚙️ <b>Settings toggle</b> — <code>{key}</code> -> {'ON' if new_val else 'OFF'}")


@Client.on_message(filters.command("shortner") & filters.private & admin_filter)
@db_guard
async def shortner_cmd(client: Client, message: Message):
    if len(message.command) < 3:
        await message.reply_text(
            "Usage: <code>/shortner &lt;domain&gt; &lt;api_key&gt; [tutorial_url]</code>\n"
            "Example: <code>/shortner shrinkme.io YOUR_API_KEY https://t.me/yourtut</code>"
        )
        return
    domain = message.command[1]
    api_key = message.command[2]
    tut = message.command[3] if len(message.command) > 3 else ""
    await db.update_settings(
        shortener_url=domain,
        shortener_api=api_key,
        shortener_tutorial=tut,
        shortener_enabled=True,
    )
    await message.reply_text(f"Shortener configured and enabled: <code>{domain}</code>")
    await notify_log_channel(client, f"🔗 <b>/shortner</b> — shortener set to <code>{domain}</code>")


@Client.on_message(filters.command("setads") & filters.private & admin_filter)
@db_guard
async def setads_cmd(client: Client, message: Message):
    if len(message.command) < 2:
        s = await db.get_settings()
        await message.reply_text(
            "Usage: <code>/setads https://your-monetag-smartlink [ads_count] [seconds]</code>\n"
            "Example: <code>/setads https://uplcm.com/4/abc123 2 16</code>\n"
            "Or change just ads count / seconds (keeps the current URL):\n"
            "<code>/setads 2 16</code> — set 2 ads × 16s\n\n"
            "Paste your Monetag <b>Direct Link / SmartLink</b> URL (just the URL — "
            "Monetag needs no API key, the ID is inside the link). "
            f"Current: <code>{s.get('ads_url') or 'Not set'}</code> "
            f"({s.get('ads_count', 2)} ads × {s.get('ads_seconds', 8)}s)"
        )
        return
    first = message.command[1].strip()
    second = message.command[2].strip() if len(message.command) > 2 else ""

    # Numeric-only form: /setads <ads_count> [seconds] — keeps the current URL.
    if first.isdigit():
        count = max(1, min(10, int(first)))
        seconds = int(second) if second.isdigit() else None
        if seconds is not None:
            seconds = max(1, min(120, seconds))
        s = await db.get_settings()
        if not (s.get("ads_url") or "").strip():
            await message.reply_text("No ads URL is set yet — provide one first: <code>/setads https://your-monetag-smartlink [ads_count] [seconds]</code>")
            return
        update = {"ads_count": count}
        if seconds is not None:
            update["ads_seconds"] = seconds
        await db.update_settings(**update)
        s = await db.get_settings()
        await message.reply_text(
            f"Watch Ads settings saved (URL kept): <b>{s.get('ads_count', 2)} ads × {s.get('ads_seconds', 8)}s</b>\n<code>{s.get('ads_url') or ''}</code>"
        )
        await notify_log_channel(client, f"📺 <b>/setads</b> — ads updated: {s.get('ads_count', 2)} ads × {s.get('ads_seconds', 8)}s")
        return

    url = message.command[1].strip()
    count = int(message.command[2]) if len(message.command) > 2 and message.command[2].isdigit() else None
    seconds = int(message.command[3]) if len(message.command) > 3 and message.command[3].isdigit() else None
    update = {"ads_url": url, "ads_enabled": True}
    if count is not None:
        update["ads_count"] = max(1, min(10, count))
    if seconds is not None:
        update["ads_seconds"] = max(1, min(120, seconds))
    await db.update_settings(**update)
    s = await db.get_settings()
    await message.reply_text(
        f"Watch Ads URL saved and enabled:\n<code>{url}</code>\n"
        f"<b>{s.get('ads_count', 2)} ads × {s.get('ads_seconds', 8)}s</b>"
    )
    await notify_log_channel(client, f"📺 <b>/setads</b> — ads URL saved: <code>{url}</code> ({s.get('ads_count', 2)} ads × {s.get('ads_seconds', 8)}s)")


@Client.on_message(filters.command("dlt_time") & filters.private & admin_filter)
@db_guard
async def dlt_time_cmd(client: Client, message: Message):
    if len(message.command) < 2:
        await message.reply_text("Usage: <code>/dlt_time &lt;duration e.g. 10m, 1h, 0&gt;</code>")
        return
    raw = message.command[1].strip()
    if raw == "0":
        await db.update_settings(auto_delete=0)
        await message.reply_text("Auto-delete disabled.")
        await notify_log_channel(client, "⏰ <b>/dlt_time</b> — auto-delete disabled")
        return
    secs = parse_duration(raw)
    if secs is None:
        await message.reply_text("Invalid duration. Examples: <code>10m</code>, <code>1h</code>, <code>0</code>")
        return
    await db.update_settings(auto_delete=secs)
    await message.reply_text(f"Auto-delete timer set to <b>{format_duration(secs)}</b>.")
    await notify_log_channel(client, f"⏰ <b>/dlt_time</b> — auto-delete set to <b>{format_duration(secs)}</b>")


@Client.on_message(filters.command("startpic") & filters.private & owner_filter)
@db_guard
async def startpic_cmd(client: Client, message: Message):
    arg = message.command[1].lower() if len(message.command) > 1 else ""
    s = await db.get_settings()
    pics = list(s.get("start_pics") or [])

    if arg == "clear":
        await db.update_settings(start_pics=[], start_pic="", start_pics_source="")
        await message.reply_text("Cleared all start pictures.")
        await notify_log_channel(client, "🗑️ <b>/startpic clear</b> — start pics cleared")
        return
    if arg == "list":
        lines = []
        for i, p in enumerate(pics, 1):
            lines.append(f"{i}. <code>{p}</code>")
        body = "<b>Rotating Start Pics ({n})</b>\n\n".format(n=len(pics)) + ("\n".join(lines) if lines else "None saved.")
        await message.reply_text(body)
        return
    if arg == "del" and len(message.command) > 2 and message.command[2].lower() == "all":
        # /startpic del all — same as clear
        await db.update_settings(start_pics=[], start_pic="", start_pics_source="")
        await message.reply_text("Cleared all start pictures.")
        await notify_log_channel(client, "🗑️ <b>/startpic del all</b> — start pics cleared")
        return
    if arg == "del":
        target = message.command[2] if len(message.command) > 2 else ""
        if not target:
            await message.reply_text("Usage: <code>/startpic del &lt;index&gt;</code> or <code>/startpic del &lt;url&gt;</code>\n(list them with <code>/startpic list</code>)")
            return
        removed = None
        try:
            idx = int(target) - 1
            if 0 <= idx < len(pics):
                removed = pics.pop(idx)
        except ValueError:
            for i, p in enumerate(list(pics)):
                if p == target:
                    pics.pop(i)
                    removed = target
                    break
        if removed:
            await db.update_settings(start_pics=pics, start_pic="")
            await message.reply_text(f"Deleted start pic: <code>{removed}</code>\nTotal rotating pics: <b>{len(pics)}</b>")
            await notify_log_channel(client, f"🗑️ <b>/startpic del</b> — removed <code>{removed}</code>")
        else:
            await message.reply_text(f"No start pic found matching <code>{target}</code>. Use <code>/startpic list</code> to see them.")
        return

    # 1. Reply to a photo with /startpic
    if message.reply_to_message and message.reply_to_message.photo:
        fid = message.reply_to_message.photo.file_id
        if fid not in pics:
            pics.append(fid)
        await db.update_settings(start_pics=pics, start_pic="")
        await message.reply_text(f"Added start pic! Total rotating pics: <b>{len(pics)}</b>")
        await notify_log_channel(client, f"🖼️ <b>/startpic</b> — added photo (total: {len(pics)})")
        return

    # 2. /startpic <url> or /startpic <url> <url> … (markdown links supported)
    urls = md_urls(message.text or "")
    if urls:
        added = 0
        for u in urls:
            if u not in pics:
                pics.append(u)
                added += 1
        await db.update_settings(start_pics=pics, start_pic="", start_pics_source="url")
        await message.reply_text(
            f"Saved <b>{added}</b> start pic URL(s)! Total rotating pics: <b>{len(pics)}</b>"
        )
        await notify_log_channel(
            client,
            f"🖼️ <b>/startpic</b> — added {added} pic URL(s) (total: {len(pics)})\n"
            + "\n".join(f"<code>{u}</code>" for u in urls),
        )
        return

    await message.reply_text(
        "<b>Rotating Start Pics</b>\n\n"
        "• Reply to a photo with <code>/startpic</code> to add it\n"
        "• <code>/startpic https://i.ibb.co/example/x.jpg</code> — set a pic from a URL\n"
        "• <code>/startpic [https://i.ibb.co/x.jpg](https://i.ibb.co/x.jpg)</code> — markdown links also work\n"
        "• Pass <b>two or more URLs</b> to add them all at once\n"
        "• <code>/startpic list</code> — list saved pics\n"
        "• <code>/startpic del &lt;index|url&gt;</code> — delete a specific pic\n"
        "• <code>/startpic del all</code> — delete all\n\n"
        f"Currently saved: <b>{len(pics)}</b>"
    )


@Client.on_message(filters.command("check_dlt_time") & filters.private & admin_filter)
@db_guard
async def check_dlt_time_cmd(client: Client, message: Message):
    s = await db.get_settings()
    ad = s.get("auto_delete", 0)
    await message.reply_text(
        f"Auto-delete: <b>{format_duration(ad) if ad else 'Disabled'}</b>"
    )
