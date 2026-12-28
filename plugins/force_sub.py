from pyrogram import Client, filters
from pyrogram.types import Message, ChatJoinRequest
from database import db
from utils.filters import admin_filter
from utils.guard import db_guard


def _fmt_time(ts: int) -> str:
    import datetime
    try:
        return datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")
    except Exception:
        return "unknown"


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


@Client.on_message(filters.command("joinreq") & filters.private & admin_filter)
@db_guard
async def joinreq_cmd(client: Client, message: Message):
    # /joinreq [channel_id] — list stored ForceSub join requests (Request Mode)
    cid = None
    if len(message.command) >= 2:
        try:
            cid = int(message.command[1])
        except ValueError:
            await message.reply_text("Usage: <code>/joinreq [channel_id]</code>")
            return
    docs = await db.get_join_reqs(cid)
    title = f"for <code>{cid}</code>" if cid else "across all channels"
    if not docs:
        await message.reply_text(
            f"No stored join requests {title}.\n\n"
            "<b>How join requests work:</b>\n"
            "• ForceSub channels in <b>Request Mode</b> (<code>/fsub_mode on &lt;id&gt;</code>) hold requests here.\n"
            "• Requests appear here automatically when someone asks to join.\n"
            "• Approve one with <code>/approve_joinreq &lt;channel_id&gt; &lt;user_id&gt;</code>\n"
            "• Decline one with <code>/decline_joinreq &lt;channel_id&gt; &lt;user_id&gt;</code>\n"
            "• Clear all with <code>/delreq</code> (or <code>/delreq &lt;channel_id&gt;</code>)"
        )
        return
    lines = [f"<b>Join requests ({len(docs)})</b>\n"]
    for d in docs[:30]:
        lines.append(f"• <b>User</b> <code>{d['user_id']}</code> — channel <code>{d['channel_id']}</code> — {_fmt_time(d.get('at', 0))}")
    if len(docs) > 30:
        lines.append(f"… and {len(docs) - 30} more")
    lines.append("\nApprove: <code>/approve_joinreq &lt;channel_id&gt; &lt;user_id&gt;</code> · Decline: <code>/decline_joinreq &lt;channel_id&gt; &lt;user_id&gt;</code>")
    await message.reply_text("\n".join(lines))


@Client.on_message(filters.command("approve_joinreq") & filters.private & admin_filter)
@db_guard
async def approve_joinreq_cmd(client: Client, message: Message):
    if len(message.command) < 3:
        await message.reply_text("Usage: <code>/approve_joinreq &lt;channel_id&gt; &lt;user_id&gt;</code>")
        return
    try:
        cid = int(message.command[1])
        uid_arg = int(message.command[2])
    except ValueError:
        await message.reply_text("Usage: <code>/approve_joinreq &lt;channel_id&gt; &lt;user_id&gt;</code>")
        return
    try:
        await client.approve_chat_join_request(chat_id=cid, user_id=uid_arg)
        await db.remove_join_req(cid, uid_arg)
        await message.reply_text(f"✅ Approved join request for user <code>{uid_arg}</code> in <code>{cid}</code>.")
    except Exception as e:
        await message.reply_text(f"Failed to approve: <code>{e}</code>")


@Client.on_message(filters.command("decline_joinreq") & filters.private & admin_filter)
@db_guard
async def decline_joinreq_cmd(client: Client, message: Message):
    if len(message.command) < 3:
        await message.reply_text("Usage: <code>/decline_joinreq &lt;channel_id&gt; &lt;user_id&gt;</code>")
        return
    try:
        cid = int(message.command[1])
        uid_arg = int(message.command[2])
    except ValueError:
        await message.reply_text("Usage: <code>/decline_joinreq &lt;channel_id&gt; &lt;user_id&gt;</code>")
        return
    try:
        await client.decline_chat_join_request(chat_id=cid, user_id=uid_arg)
        await db.remove_join_req(cid, uid_arg)
        await message.reply_text(f"❌ Declined join request for user <code>{uid_arg}</code> in <code>{cid}</code>.")
    except Exception as e:
        await message.reply_text(f"Failed to decline: <code>{e}</code>")


@Client.on_message(filters.command("delreq") & filters.private & admin_filter)
@db_guard
async def delreq_cmd(_, message: Message):
    # For ForceSub channels with "Request Mode", users must approve/request
    # joining. /delreq clears the stored join requests.
    if len(message.command) < 2:
        await message.reply_text(
            "<b>Clear stored ForceSub join requests</b>\n\n"
            "Usage: <code>/delreq</code> — clear all stored join requests for every channel\n"
            "or <code>/delreq &lt;channel_id&gt;</code> — clear only that channel\n\n"
            "<i>Use this when users got stuck waiting for requests to be approved — "
            "clearing the stored requests lets them re-request or re-join cleanly.</i>"
        )
        return
    try:
        cid = int(message.command[1])
    except ValueError:
        await message.reply_text("Usage: <code>/delreq</code> · <code>/delreq &lt;channel_id&gt;</code>")
        return
    await db.clear_join_reqs(cid)
    await message.reply_text(f"Cleared stored join requests for <code>{cid}</code>.")


@Client.on_chat_join_request()
@db_guard
async def on_join_req(_, req: ChatJoinRequest):
    await db.add_join_req(req.chat.id, req.from_user.id)
