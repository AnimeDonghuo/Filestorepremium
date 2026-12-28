"""Owner/admin command protection.

Normal (non-admin, non-owner) users who fire an admin/owner command get a
warning; at 3 strikes they are permanently banned and the owner is notified
(log channel) while the user is DM'd with the reason. Admin users who touch an
owner-only command get a warning WITHOUT consuming a strike.
"""
import logging

from pyrogram import Client, filters
from pyrogram.types import Message

from database import db
import config
from utils.filters import (
    ALL_ADMIN_LEVEL_COMMANDS_SET,
    OWNER_ONLY_COMMANDS_SET,
    MAX_STRIKES,
    command_name,
)
from utils.helpers import notify_log_channel
from utils.guard import db_guard

log = logging.getLogger(__name__)

_COMMANDS_FILTER = filters.command([
    *sorted(ALL_ADMIN_LEVEL_COMMANDS_SET),
])


@Client.on_message(filters.private & _COMMANDS_FILTER)
@db_guard
async def admin_guard_handler(client: Client, message: Message):
    user = message.from_user
    if not user:
        return
    if user.id == config.OWNER_ID:
        return

    cmd = command_name(message)
    is_admin = await db.is_admin(user.id)

    # Admins get a warning (no strike) for owner-only commands; anything else
    # they run is fine (the command handler runs under admin_filter).
    if is_admin:
        if cmd in OWNER_ONLY_COMMANDS_SET:
            await message.reply_text(
                f"🚫 That command is reserved for the owner only — please ask the owner to use it.\n"
                f"<i>Admins are not allowed to use owner-only commands.</i>"
            )
        return

    # Free user — warn + strike.
    strikes = await db.inc_strike(user.id, cmd)
    if strikes >= MAX_STRIKES:
        reason = f"Attempted admin/owner command (/{cmd}) {strikes} time(s)"
        await db.ban_user(user.id, reason=reason)
        await db.reset_strikes(user.id)
        await notify_log_channel(
            client,
            f"⛔ <b>Banned user</b> <code>{user.id}</code> ({user.mention})\n"
            f"<b>Reason:</b> {reason}",
        )
        try:
            await client.send_message(
                user.id,
                f"⛔ <b>You have been permanently banned from this bot.</b>\n\n<b>Reason:</b> {reason}",
            )
        except Exception as e:
            log.warning("Failed to DM banned user %s: %s", user.id, e)
        await message.reply_text(
            f"🚫 You have been permanently banned from this bot.\n\n<b>Reason:</b> {reason}"
        )
        return

    await message.reply_text(
        f"🚫 <b>Command not for normal users.</b>\n\n"
        f"That command is reserved for bot admins and the owner.\n"
        f"<b>Strike {strikes}/{MAX_STRIKES}</b> — after {MAX_STRIKES} attempts "
        f"you will be permanently banned."
    )
