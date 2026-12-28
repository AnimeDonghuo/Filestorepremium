from pyrogram import Client, filters
from pyrogram.types import Message
import re

from database import db
from utils.filters import admin_filter
from utils.guard import db_guard
from utils.helpers import parse_channel_id


@Client.on_message(filters.command("db") & filters.private & admin_filter)
@db_guard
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
@db_guard
async def add_db_cmd(client, message: Message):
    """Add one or more DB channels — paste links fast, no network needed.

    Refs may be plain ids or full links:
      /adddb -1001234567890
      /adddb https://t.me/c/1234567890/1
      /adddb https://t.me/MyChannel/42 https://t.me/c/999/3
      /adddb https://t.me/c/111/1,Albums https://t.me/c/222/2,Movies primary

    Each ref carries its label with a comma (or a bare word after it).
    The FIRST added channel may be marked primary via the `primary` word.
    t.me/c/... links resolve offline (no network). Username-based
    t.me/<name>/<n> links need one get_chat call.
    """
    if len(message.command) < 2:
        await message.reply_text(
            "Usage: <code>/adddb &lt;channel_id_or_link&gt; [label] [primary]</code>\n"
            "Add several in one command — one per space:\n"
            "<code>/adddb https://t.me/c/111/1,Albums https://t.me/c/222/2,Movies primary</code>"
        )
        return

    entries: list[tuple[int, str]] = []
    errors: list[str] = []
    mark_primary_first = False

    for tok in message.command[1:]:
        if tok.lower() == "primary":
            mark_primary_first = True
            continue
        ref, sep, comma_label = tok.rpartition(",")
        if not sep:
            ref, comma_label = tok, ""

        cid = parse_channel_id(ref)
        if cid is None:
            m = re.search(r"t\.me/([A-Za-z0-9_]{4,64})/(\d+)", ref)
            if m:
                try:
                    chat = await client.get_chat(m.group(1))
                    cid = chat.id
                except Exception:
                    cid = None

        if cid:
            entries.append((cid, (comma_label or "").strip()))
            continue

        # Not a channel ref — treat as a bare label word: attach it to the
        # most recently added ref (backwards-compatible with
        # `/adddb <id> Label`).
        if entries and not re.search(r"(t\.me|\d)", tok):
            cid0, _ = entries[-1]
            entries[-1] = (cid0, tok.strip())
        else:
            errors.append(tok)

    # De-dupe by channel id, keeping the first occurrence.
    clean = []
    seen = set()
    for cid, label in entries:
        if cid in seen:
            continue
        seen.add(cid)
        clean.append((cid, label or "Secondary"))

    if not clean:
        msg = "Nothing valid to add."
        if errors:
            msg += f" Could not parse: <code>{', '.join(errors)}</code>"
        await message.reply_text(msg)
        return

    for idx, (cid, label) in enumerate(clean):
        is_primary = mark_primary_first and idx == 0
        await db.add_db_channel(cid, label=label, is_primary=is_primary)

    lines = [f"Added <b>{len(clean)}</b> DB channel(s):"]
    for cid, label in clean:
        lines.append(f"• <b>{label}</b>: <code>{cid}</code>")
    if errors:
        lines.append(f"Skipped (could not parse): <code>{', '.join(errors)}</code>")
    lines.append("Use <code>/db</code> to list them and <code>/setdb</code> to choose the primary.")
    await message.reply_text("\n".join(lines))


@Client.on_message(filters.command(["removedb", "rm_db"]) & filters.private & admin_filter)
@db_guard
async def rm_db_cmd(_, message: Message):
    if len(message.command) < 2:
        await message.reply_text("Usage: <code>/removedb &lt;channel_id_or_link&gt;</code>")
        return
    cid = parse_channel_id(message.command[1])
    if not cid:
        await message.reply_text("Invalid channel ID or link.")
        return
    await db.del_db_channel(cid)
    await message.reply_text(f"Removed DB channel <code>{cid}</code>.")

@Client.on_message(filters.command(["setdb", "set_primary", "setprimary"]) & filters.private & admin_filter)
@db_guard
async def set_db_cmd(_, message: Message):
    if len(message.command) < 2:
        await message.reply_text("Usage: <code>/setdb &lt;channel_id&gt;</code>")
        return
    cid = parse_channel_id(message.command[1]) or None
    if not cid:
        await message.reply_text("Invalid channel ID or link.")
        return
    ok = await db.set_primary_db_channel(cid)
    if not ok:
        await message.reply_text(f"No DB channel <code>{cid}</code> found. Add it first with /adddb.")
        return
    await message.reply_text(f"DB channel <code>{cid}</code> is now PRIMARY.")
