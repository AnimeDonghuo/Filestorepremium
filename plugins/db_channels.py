from pyrogram import Client, filters
from pyrogram.types import Message
from database import db
from utils.filters import admin_filter


@Client.on_message(filters.command("db") & filters.private & admin_filter)
async def list_db_cmd(_, message: Message):
    chs = await db.get_db_channels()
    if not chs:
        await message.reply_text("No DB channels configured.")
        return
    lines = ["<b>Database Channels:</b>\n"]
    for c in chs:
        tag = " (Primary)" if c.get("is_primary") else ""
        lines.append(f"• <b>{c.get('label') or 'DB'}</b>{tag}: <code>{c['channel_id']}</code>")
    await message.reply_text("\n".join(lines))


@Client.on_message(filters.command(["adddb", "add_db"]) & filters.private & admin_filter)
async def add_db_cmd(_, message: Message):
    if len(message.command) < 2:
        await message.reply_text("Usage: <code>/adddb -1001234567890 [label] [primary]</code>")
        return
    cid = int(message.command[1])
    label = message.command[2] if len(message.command) > 2 else "Secondary"
    is_primary = len(message.command) > 3 and message.command[3].lower() == "primary"
    await db.add_db_channel(cid, label=label, is_primary=is_primary)
    await message.reply_text(f"Added DB channel <code>{cid}</code> ({label}).")


@Client.on_message(filters.command(["removedb", "rm_db"]) & filters.private & admin_filter)
async def rm_db_cmd(_, message: Message):
    if len(message.command) < 2:
        await message.reply_text("Usage: <code>/removedb -1001234567890</code>")
        return
    cid = int(message.command[1])
    await db.del_db_channel(cid)
    await message.reply_text(f"Removed DB channel <code>{cid}</code>.")
