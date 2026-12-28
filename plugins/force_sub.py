from pyrogram import Client, filters
from pyrogram.types import Message, ChatJoinRequest
from database import db
from utils.filters import admin_filter
from utils.guard import db_guard


@Client.on_message(filters.command("addchnl") & filters.private & admin_filter)
@db_guard
async def addchnl_cmd(client: Client, message: Message):
    if len(message.command) < 2:
        await message.reply_text("Usage: <code>/addchnl -1001234567890</code>")
        return
    try:
        cid = int(message.command[1])
        chat = await client.get_chat(cid)
        title = chat.title or str(cid)
    except Exception as e:
        await message.reply_text(f"Failed to access channel: <code>{e}</code>")
        return
    await db.add_fsub(cid, title=title, request_mode=False)
    await message.reply_text(f"Added ForceSub channel: <b>{title}</b> (<code>{cid}</code>)")


@Client.on_message(filters.command("delchnl") & filters.private & admin_filter)
@db_guard
async def delchnl_cmd(_, message: Message):
    if len(message.command) < 2:
        await message.reply_text("Usage: <code>/delchnl -1001234567890</code>")
        return
    cid = int(message.command[1])
    await db.del_fsub(cid)
    await message.reply_text(f"Removed ForceSub channel <code>{cid}</code>.")


@Client.on_message(filters.command("listchnl") & filters.private & admin_filter)
@db_guard
async def listchnl_cmd(_, message: Message):
    fsubs = await db.get_fsubs()
    if not fsubs:
        await message.reply_text("No ForceSub channels configured.")
        return
    lines = ["<b>ForceSub Channels:</b>\n"]
    for ch in fsubs:
        mode = "Request Mode" if ch.get("request_mode") else "Normal"
        lines.append(f"• <b>{ch.get('title', 'Channel')}</b> (<code>{ch['channel_id']}</code>) — {mode}")
    await message.reply_text("\n".join(lines))


@Client.on_message(filters.command("fsub_mode") & filters.private & admin_filter)
@db_guard
async def fsub_mode_cmd(_, message: Message):
    # /fsub_mode (no args) -> show current mode of every ForceSub channel
    if len(message.command) < 2:
        fsubs = await db.get_fsubs()
        if not fsubs:
            await message.reply_text(
                "No ForceSub channels configured.\n\nUsage: <code>/addchnl &lt;channel_id&gt;</code>"
            )
            return
        lines = ["<b>ForceSub Channels</b>\n"]
        for c in fsubs:
            mode_label = "Request Mode" if c.get("request_mode") else "Normal"
            lines.append(
                f"• <code>{c['channel_id']}</code> — {c.get('title') or 'Untitled'} — <b>{mode_label}</b>"
            )
        lines.append(
            "\nUsage: <code>/fsub_mode &lt;id&gt;</code> — toggle · "
            "<code>/fsub_mode on &lt;id&gt;</code> — force request mode · "
            "<code>/fsub_mode off &lt;id&gt;</code> — force normal mode"
        )
        await message.reply_text("\n".join(lines))
        return

    # /fsub_mode <id> — toggle
    # /fsub_mode on|off <id> — force a mode
    args = message.command[1:]
    mode_override = None
    cid_arg = None
    if args and args[0].lower() in ("on", "request", "request_mode", "req"):
        mode_override = True
        cid_arg = args[1] if len(args) > 1 else None
    elif args and args[0].lower() in ("off", "normal"):
        mode_override = False
        cid_arg = args[1] if len(args) > 1 else None
    else:
        cid_arg = args[0]

    try:
        cid = int(cid_arg or "")
    except ValueError:
        await message.reply_text("Usage: <code>/fsub_mode &lt;id&gt;</code> · <code>/fsub_mode on|off &lt;id&gt;</code>")
        return

    if mode_override is None:
        mode = await db.toggle_fsub_mode(cid)
        if mode is None:
            await message.reply_text("Channel not found in ForceSub list.")
            return
    else:
        mode = await db.set_fsub_mode(cid, mode_override)
        if mode is None:
            await message.reply_text("Channel not found in ForceSub list.")
            return

    title = "Request Mode (join requests)" if mode else "Normal Mode (join now)"
    await message.reply_text(f"ForceSub for <code>{cid}</code> is now: <b>{title}</b>")


@Client.on_message(filters.command("delreq") & filters.private & admin_filter)
@db_guard
async def delreq_cmd(_, message: Message):
    cid = int(message.command[1]) if len(message.command) > 1 else None
    await db.clear_join_reqs(cid)
    await message.reply_text("Cleared stored join requests.")


@Client.on_chat_join_request()
@db_guard
async def on_join_req(_, req: ChatJoinRequest):
    await db.add_join_req(req.chat.id, req.from_user.id)
