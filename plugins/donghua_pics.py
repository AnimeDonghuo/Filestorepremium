from pyrogram import Client, filters
from pyrogram.types import Message
from database import db
from utils.filters import owner_filter
from utils.helpers import slugify
from utils.guard import db_guard

_PENDING_PIC: dict[int, str] = {}


@Client.on_message(filters.command("setpic") & filters.private & owner_filter)
@db_guard
async def setpic_cmd(_, message: Message):
    if len(message.command) < 2:
        await message.reply_text("Usage: <code>/setpic Donghua Name</code> (reply to a photo or send it next)")
        return
    name = message.text.split(None, 1)[1].strip()
    slug = slugify(name)
    if message.reply_to_message and message.reply_to_message.photo:
        fid = message.reply_to_message.photo.file_id
        await db.save_pic(slug, name, fid, aliases=[slug])
        await message.reply_text(f"Saved pic for <b>{name}</b> (<code>{slug}</code>).")
        return
    _PENDING_PIC[message.from_user.id] = name
    await message.reply_text(f"Now send the poster photo for <b>{name}</b> (or <code>/cancel</code>).")


@Client.on_message(filters.photo & filters.private & owner_filter, group=2)
@db_guard
async def catch_pending_pic(_, message: Message):
    uid = message.from_user.id
    if uid not in _PENDING_PIC:
        return
    name = _PENDING_PIC.pop(uid)
    slug = slugify(name)
    await db.save_pic(slug, name, message.photo.file_id, aliases=[slug])
    await message.reply_text(f"Saved pic for <b>{name}</b> (<code>{slug}</code>).")


@Client.on_message(filters.command("getpic") & filters.private & owner_filter)
@db_guard
async def getpic_cmd(_, message: Message):
    if len(message.command) < 2:
        await message.reply_text("Usage: <code>/getpic Donghua Name</code>")
        return
    name = message.text.split(None, 1)[1].strip()
    doc = await db.find_pic(slugify(name))
    if not doc:
        await message.reply_text(f"No saved pic found for <b>{name}</b>.")
        return
    aliases = ", ".join(doc.get("aliases", []))
    cap = f"<b>{doc['title']}</b>\nSlug: <code>{doc['slug']}</code>\nAliases: <code>{aliases}</code>"
    try:
        await message.reply_photo(doc["file_id"], caption=cap)
    except Exception:
        await message.reply_text(cap)


@Client.on_message(filters.command("delpic") & filters.private & owner_filter)
@db_guard
async def delpic_cmd(_, message: Message):
    if len(message.command) < 2:
        await message.reply_text(
            "Usage: <code>/delpic Donghua Name</code> — delete one pic\n"
            "Or: <code>/delpic all</code> — delete ALL saved pics"
        )
        return
    name = message.text.split(None, 1)[1].strip()
    if name.lower() == "all":
        deleted = await db.delete_all_pics()
        await message.reply_text(f"Deleted <b>{deleted}</b> saved pic(s) — all removed.")
        return
    ok = await db.del_pic(slugify(name))
    await message.reply_text(
        f"Deleted pic for <b>{name}</b>." if ok else f"No saved pic found for <b>{name}</b>."
    )


@Client.on_message(filters.command("listpics") & filters.private & owner_filter)
@db_guard
async def listpics_cmd(_, message: Message):
    docs = await db.list_pics(50)
    if not docs:
        await message.reply_text("No donghua pics saved yet.")
        return
    lines = ["<b>Saved Donghua Pics:</b>\n"]
    for d in docs:
        lines.append(f"• <b>{d['title']}</b> (<code>{d['slug']}</code>) — {len(d.get('aliases', []))} alias(es)")
    await message.reply_text("\n".join(lines))


@Client.on_message(filters.command("addalias") & filters.private & owner_filter)
@db_guard
async def addalias_cmd(_, message: Message):
    raw = message.text.split(None, 1)[1] if len(message.command) > 1 else ""
    if "|" not in raw:
        await message.reply_text("Usage: <code>/addalias Main Name | alias1, alias2, btth</code>")
        return
    main_name, rest = raw.split("|", 1)
    aliases = [slugify(a) for a in rest.split(",") if slugify(a)]
    if not aliases:
        await message.reply_text("Provide at least one alias after <code>|</code>.")
        return
    ok = await db.add_aliases(slugify(main_name), aliases)
    if ok:
        await message.reply_text(f"Added {len(aliases)} alias(es) to <b>{main_name.strip()}</b>: <code>{', '.join(aliases)}</code>")
    else:
        await message.reply_text(f"No saved pic found for <b>{main_name.strip()}</b>. Use <code>/setpic</code> first.")


@Client.on_message(filters.command("aliases") & filters.private & owner_filter)
@db_guard
async def aliases_cmd(_, message: Message):
    if len(message.command) < 2:
        await message.reply_text("Usage: <code>/aliases Donghua Name</code>")
        return
    name = message.text.split(None, 1)[1].strip()
    doc = await db.find_pic(slugify(name))
    if not doc:
        await message.reply_text(f"No saved pic found for <b>{name}</b>.")
        return
    al = ", ".join(doc.get("aliases", [])) or "None"
    await message.reply_text(f"<b>Aliases for {doc['title']}:</b>\n<code>{al}</code>")


@Client.on_message(filters.command("delalias") & filters.private & owner_filter)
@db_guard
async def delalias_cmd(_, message: Message):
    raw = message.text.split(None, 1)[1] if len(message.command) > 1 else ""
    if "|" not in raw:
        await message.reply_text("Usage: <code>/delalias Main Name | alias</code>")
        return
    main_name, alias = raw.split("|", 1)
    ok = await db.del_alias(slugify(main_name), slugify(alias))
    await message.reply_text(
        f"Removed alias <code>{slugify(alias)}</code> from <b>{main_name.strip()}</b>."
        if ok else f"Pic not found for <b>{main_name.strip()}</b>."
    )
