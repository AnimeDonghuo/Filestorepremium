import asyncio
import json
import os
import time
from pyrogram import Client, filters
from pyrogram.types import Message, BotCommand, BotCommandScopeDefault, BotCommandScopeChat
from pyrogram.errors import FloodWait, UserIsBlocked, InputUserDeactivated
from database import db
from utils.filters import admin_filter, owner_filter
from utils.helpers import parse_duration
import config
from utils.guard import db_guard

USER_COMMANDS = [
    BotCommand("start", "Start the bot"),
    BotCommand("search", "Search donghua posts"),
    BotCommand("help", "Show your command panel"),
    BotCommand("about", "About this bot"),
    BotCommand("status", "Bot status"),
    BotCommand("stats", "Bot statistics"),
    BotCommand("profile", "View your profile & plan"),
    BotCommand("myplan", "Check your VIP status"),
    BotCommand("redeem", "Redeem a VIP code"),
    BotCommand("request", "Request a donghua / anime"),
    BotCommand("id", "Get your Telegram ID"),
]

# Admin-visible commands (owner + admins; hidden from normal users). These are
# the "direct" commands the owner's admins get.
ADMIN_VISIBLE_EXTRA_COMMANDS = [
    BotCommand("commands", "Show all commands"),
    BotCommand("genlink", "Generate single file link"),
    BotCommand("batch", "Generate batch link"),
    BotCommand("vipbatch", "Generate VIP-only batch link"),
    BotCommand("custom_batch", "Generate custom batch link"),
    BotCommand("addpremium", "Add VIP to a user"),
    BotCommand("delpremium", "Remove VIP from a user"),
    BotCommand("premiumusers", "List active VIP users"),
    BotCommand("genpre", "Generate VIP redeem codes"),
    BotCommand("settings", "Open bot settings panel"),
    BotCommand("shortner", "Configure URL shortener"),
    BotCommand("setads", "Configure Watch Ads URL"),
    BotCommand("dlt_time", "Set auto-delete timer"),
    BotCommand("check_dlt_time", "Show auto-delete timer"),
    BotCommand("addchnl", "Add ForceSub channel"),
    BotCommand("delchnl", "Remove ForceSub channel"),
    BotCommand("listchnl", "List ForceSub channels"),
    BotCommand("fsub_mode", "Toggle Request ForceSub mode"),
    BotCommand("delreq", "Remove queued join-request"),
    BotCommand("db", "List DB channels"),
    BotCommand("adddb", "Add DB channel(s) — links or ids"),
    BotCommand("setdb", "Set primary DB channel"),
    BotCommand("removedb", "Remove DB channel"),
    BotCommand("count", "Verification count (all/per post)"),
    BotCommand("setpostchnl", "Add target post channel"),
    BotCommand("delpostchnl", "Remove target post channel"),
    BotCommand("listpostchnl", "List target post channels"),
    BotCommand("broadcast", "Broadcast a message"),
    BotCommand("pbroadcast", "Broadcast and pin"),
    BotCommand("dbroadcast", "Broadcast with auto-delete"),
    BotCommand("users", "Show user count"),
]

# Owner-only commands — the owner keeps them; admins cannot use them.
OWNER_ONLY_EXTRA_COMMANDS = [
    BotCommand("setpic", "Save donghua poster pic"),
    BotCommand("getpic", "View saved donghua pic"),
    BotCommand("delpic", "Delete saved donghua pic(s)"),
    BotCommand("listpics", "List saved donghua pics"),
    BotCommand("addalias", "Add aliases to a donghua pic"),
    BotCommand("aliases", "View aliases for a donghua"),
    BotCommand("delalias", "Remove an alias"),
    BotCommand("setplan", "Set VIP plan text & UPI QR"),
    BotCommand("setupi", "Add/change UPI ID"),
    BotCommand("startpic", "Add/manage rotating start pics"),
    BotCommand("delpost", "Delete a post from inline/search"),
    BotCommand("addadmin", "Add admin by user ID"),
    BotCommand("remadmin", "Remove admin by user ID"),
    BotCommand("admins", "List admins"),
    BotCommand("ban", "Ban a user by ID"),
    BotCommand("unban", "Unban a user by ID"),
    BotCommand("banlist", "List banned users"),
    BotCommand("backup", "Export JSON backup"),
    BotCommand("sync", "Sync bot command menu"),
    BotCommand("miniapp", "Show the Mini App URL"),
]

ADMIN_VISIBLE_COMMANDS = USER_COMMANDS + ADMIN_VISIBLE_EXTRA_COMMANDS
OWNER_MENU_COMMANDS = USER_COMMANDS + ADMIN_VISIBLE_EXTRA_COMMANDS + OWNER_ONLY_EXTRA_COMMANDS
# Backwards-compatible name used by callers and the sync output.
ADMIN_COMMANDS = OWNER_MENU_COMMANDS


async def sync_bot_commands(client: Client) -> int:
    """Sync the Telegram command menu.

    Default scope -> free users (USER_COMMANDS). Owner scope -> everything.
    Each admin gets the admin menu (USER + admin-visible).
    """
    await client.set_bot_commands(USER_COMMANDS, scope=BotCommandScopeDefault())
    if config.OWNER_ID:
        try:
            await client.set_bot_commands(OWNER_MENU_COMMANDS, scope=BotCommandScopeChat(chat_id=config.OWNER_ID))
        except Exception:
            pass
    for uid in await db.get_admins():
        if uid == config.OWNER_ID:
            continue
        try:
            await client.set_bot_commands(ADMIN_VISIBLE_COMMANDS, scope=BotCommandScopeChat(chat_id=uid))
        except Exception:
            pass
    return len(OWNER_MENU_COMMANDS)


@Client.on_message(filters.command("sync") & filters.private & owner_filter)
async def sync_cmd(client: Client, message: Message):
    count = await sync_bot_commands(client)
    await message.reply_text(
        f"Synced <b>{len(USER_COMMANDS)}</b> user commands and <b>{count}</b> admin commands to Telegram menu for everyone!"
    )

@Client.on_message(filters.command("miniapp") & filters.private & owner_filter)
@db_guard
async def miniapp_cmd(_, message: Message):
    url = config.MINI_APP_URL
    if not url or "0.0.0.0" in url:
        await message.reply_text(
            "<b>Mini App is not configured.</b>\n\n"
            "Set the <code>MINI_APP_URL</code> environment variable (and <code>BASE_URL</code>) to your deployed domain, "
            "e.g. <code>https://your-app.koyeb.app/app</code>, then restart the bot."
        )
        return
    await message.reply_text(
        "<b>🚀 Mini App URL</b>\n\n"
        f"<code>{url}</code>\n\n"
        "<i>Open it in Telegram (or paste into a browser). Posts are visible immediately; opening a post "
        "or a download link requires watching at least <b>2 ads</b> first.</i>"
    )


@Client.on_message(filters.command("id") & filters.private)
async def id_cmd(_, message: Message):
    await message.reply_text(f"Your ID: <code>{message.from_user.id}</code>")


@Client.on_message(filters.command("commands") & filters.private & admin_filter)
async def commands_cmd(_, message: Message):
    is_owner = message.from_user.id == config.OWNER_ID
    if is_owner:
        await message.reply_text(
            "<b>Bot Commands — Owner</b>\n\n"
            "<b>Files & Posts:</b>\n"
            "/genlink, /batch, /vipbatch, /nbatch, /custom_batch, /search, /start\n"
            "/setpic, /getpic, /delpic (/delpic all), /listpics\n"
            "/addalias, /aliases, /delalias\n"
            "/delpost\n\n"
            "<b>Premium & Codes:</b>\n"
            "/setplan, /setupi, /addpremium, /delpremium, /premiumusers\n"
            "/genpre, /redeem, /profile, /myplan\n\n"
            "<b>Channels & ForceSub:</b>\n"
            "/adddb, /setdb, /removedb, /db, /count\n"
            "/setpostchnl, /delpostchnl, /listpostchnl\n"
            "/addchnl, /delchnl, /listchnl, /fsub_mode, /joinreq, /delreq\n\n"
            "<b>Broadcast & Stats:</b>\n"
            "/broadcast, /pbroadcast, /dbroadcast\n"
            "/stats, /status, /users, /count, /backup\n\n"
            "<b>Settings:</b>\n"
            "/settings, /shortner, /setads, /dlt_time, /check_dlt_time, /startpic\n\n"
            "<b>Admin & Ban:</b>\n"
            "/addadmin, /remadmin, /admins, /ban, /unban, /banlist\n"
            "/help, /about, /commands, /sync\n"
            "/request, /id"
        )
        return
    await message.reply_text(
        "<b>Bot Commands — Admin</b>\n\n"
        "<b>Files & Posts:</b>\n"
        "/genlink, /batch, /vipbatch, /nbatch, /custom_batch, /search, /start\n\n"
        "<b>Premium & Codes:</b>\n"
        "/addpremium, /delpremium, /premiumusers\n"
        "/genpre, /redeem, /profile, /myplan\n\n"
        "<b>Channels & ForceSub:</b>\n"
        "/adddb, /setdb, /removedb, /db, /count\n"
        "/setpostchnl, /delpostchnl, /listpostchnl\n"
        "/addchnl, /delchnl, /listchnl, /fsub_mode, /joinreq, /approve_joinreq, /decline_joinreq, /delreq\n\n"
        "<b>Broadcast & Stats:</b>\n"
        "/broadcast, /pbroadcast, /dbroadcast\n"
        "/stats, /status, /users, /count\n\n"
        "<b>Settings:</b>\n"
        "/settings, /shortner, /setads, /dlt_time, /check_dlt_time\n\n"
        "<b>Others:</b>\n"
        "/help, /about, /commands, /request, /id"
    )


@Client.on_message(filters.command("users") & filters.private & admin_filter)
@db_guard
async def users_cmd(_, message: Message):
    count = await db.count_users()
    await message.reply_text(f"Total users: <b>{count}</b>")


@Client.on_message(filters.command("count") & filters.private & admin_filter)
@db_guard
async def count_cmd(_, message: Message):
    args = message.command[1:] if len(message.command) > 1 else []
    if args:
        post = await db.get_post(args[0])
        if not post:
            await message.reply_text("Post not found. Usage: <code>/count [post_code]</code>")
            return
        n = await db.get_verify_count(args[0])
        await message.reply_text(
            f"<b>Verification count</b> for <b>{post.get('title', 'Post')}</b> (<code>{args[0]}</code>):\n"
            f"<b>{n}</b> verification(s)"
        )
        return
    data = await db.get_verify_count()
    lines = [f"<b>Total verifications:</b> {data.get('total', 0)}\n"]
    per = data.get("per_post", {})
    if per:
        lines.append("<b>Per post:</b>")
        for code, n in sorted(per.items(), key=lambda x: -x[1])[:20]:
            post = await db.get_post(code)
            title = post.get("title", code) if post else code
            lines.append(f"• <b>{title}</b> (<code>{code}</code>): <b>{n}</b>")
    await message.reply_text("\n".join(lines))


# ---------- ADMINS ----------
@Client.on_message(filters.command(["add_admin", "addadmin"]) & filters.private & owner_filter)
@db_guard
async def add_admin_cmd(client: Client, message: Message):
    if len(message.command) < 2 or not message.command[1].isdigit():
        await message.reply_text("Usage: <code>/addadmin &lt;user_id&gt;</code>")
        return
    uid = int(message.command[1])
    await db.add_admin(uid)
    # Give the new admin the admin menu (USER + admin-visible).
    try:
        await client.set_bot_commands(
            ADMIN_VISIBLE_COMMANDS,
            scope=BotCommandScopeChat(chat_id=uid),
        )
    except Exception:
        pass
    try:
        await client.send_message(
            uid,
            "🎉 <b>You are now an admin of this bot!</b>\n\n"
            "You now have all <b>direct</b> commands available (commands, genlink, batch, "
            "premiums, channels, broadcasts, settings…). Only owner-only commands are hidden.",
        )
    except Exception:
        pass
    await message.reply_text(f"✅ Added <code>{uid}</code> as admin.")


@Client.on_message(filters.command(["deladmin", "remadmin"]) & filters.private & owner_filter)
@db_guard
async def del_admin_cmd(client: Client, message: Message):
    if len(message.command) < 2 or not message.command[1].isdigit():
        await message.reply_text("Usage: <code>/remadmin &lt;user_id&gt;</code>")
        return
    uid = int(message.command[1])
    await db.del_admin(uid)
    # Reset the user to normal (free-user) commands.
    try:
        await client.set_bot_commands(
            USER_COMMANDS,
            scope=BotCommandScopeChat(chat_id=uid),
        )
    except Exception:
        pass
    try:
        await client.send_message(
            uid,
            "You have been removed as an admin of this bot.\n\n"
            "You are back to normal user commands only — owner and admin commands are no longer available to you.",
        )
    except Exception:
        pass
    await message.reply_text(f"✅ Removed <code>{uid}</code> from admins.")


@Client.on_message(filters.command("admins") & filters.private & owner_filter)
@db_guard
async def list_admins_cmd(_, message: Message):
    admins = await db.get_admins()
    text = "<b>Admins:</b>\n" + "\n".join(f"• <code>{a}</code>" for a in admins)
    await message.reply_text(text)


# ---------- BAN / UNBAN ----------
@Client.on_message(filters.command("ban") & filters.private & owner_filter)
@db_guard
async def ban_cmd(_, message: Message):
    if len(message.command) < 2 or not message.command[1].isdigit():
        await message.reply_text("Usage: <code>/ban &lt;user_id&gt; [reason]</code>")
        return
    uid = int(message.command[1])
    reason = " ".join(message.command[2:])
    await db.ban_user(uid, reason)
    await message.reply_text(f"Banned <code>{uid}</code>.")


@Client.on_message(filters.command("unban") & filters.private & owner_filter)
@db_guard
async def unban_cmd(_, message: Message):
    if len(message.command) < 2 or not message.command[1].isdigit():
        await message.reply_text("Usage: <code>/unban &lt;user_id&gt;</code>")
        return
    uid = int(message.command[1])
    await db.unban_user(uid)
    await message.reply_text(f"Unbanned <code>{uid}</code>.")


@Client.on_message(filters.command("banlist") & filters.private & owner_filter)
@db_guard
async def banlist_cmd(_, message: Message):
    bans = await db.get_banlist()
    if not bans:
        await message.reply_text("No banned users.")
        return
    lines = ["<b>Banned Users:</b>\n"]
    for b in bans[:50]:
        lines.append(f"• <code>{b['user_id']}</code> {b.get('reason', '')}")
    await message.reply_text("\n".join(lines))


# ---------- BROADCAST ----------
async def _run_broadcast(message: Message, pin: bool = False, delete_after: int = 0):
    if not message.reply_to_message:
        await message.reply_text("Reply to a message to broadcast it.")
        return
    ids = await db.get_all_user_ids()
    status = await message.reply_text(f"Broadcasting to {len(ids)} users...")
    sent = failed = 0
    for uid in ids:
        try:
            m = await message.reply_to_message.copy(uid)
            if pin:
                try:
                    await m.pin(disable_notification=True)
                except Exception:
                    pass
            if delete_after > 0:
                asyncio.create_task(_del_later(m, delete_after))
            sent += 1
        except FloodWait as e:
            await asyncio.sleep(e.value)
        except (UserIsBlocked, InputUserDeactivated):
            failed += 1
            # Remove users who blocked/deactivated so future broadcasts don't retry them
            try:
                await db.delete_user(uid)
            except Exception:
                pass
        except Exception:
            failed += 1
    await status.edit_text(f"Broadcast finished.\nSent: <b>{sent}</b> | Failed: <b>{failed}</b>")


async def _del_later(msg: Message, delay: int):
    await asyncio.sleep(delay)
    try:
        await msg.delete()
    except Exception:
        pass


@Client.on_message(filters.command("broadcast") & filters.private & admin_filter)
async def broadcast_cmd(_, message: Message):
    await _run_broadcast(message)


@Client.on_message(filters.command("pbroadcast") & filters.private & admin_filter)
async def pbroadcast_cmd(_, message: Message):
    await _run_broadcast(message, pin=True)


@Client.on_message(filters.command("dbroadcast") & filters.private & admin_filter)
async def dbroadcast_cmd(_, message: Message):
    secs = parse_duration(message.command[1]) if len(message.command) > 1 else 3600
    await _run_broadcast(message, delete_after=secs or 3600)


# ---------- BACKUP ----------
@Client.on_message(filters.command("backup") & filters.private & owner_filter)
@db_guard
async def backup_cmd(_, message: Message):
    data = await db.export_backup()
    path = f"backup_{int(time.time())}.json"
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False, default=str)
    await message.reply_document(path, caption="Bot settings, pics, aliases, and posts backup.")
    try:
        os.remove(path)
    except Exception:
        pass
