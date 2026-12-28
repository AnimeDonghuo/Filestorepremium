from pyrogram import Client, filters
from pyrogram.enums import ChatMemberStatus
from pyrogram.errors import UserNotParticipant
from database import db
import config


async def _is_admin(_, __, message) -> bool:
    user = message.from_user
    if not user:
        return False
    if user.id == config.OWNER_ID:
        return True
    return await db.is_admin(user.id)


async def _is_owner(_, __, message) -> bool:
    return bool(message.from_user and message.from_user.id == config.OWNER_ID)


admin_filter = filters.create(_is_admin)
owner_filter = filters.create(_is_owner)


async def get_missing_fsubs(client: Client, user_id: int) -> list[dict]:
    """Return list of force-sub channels the user has NOT joined/requested yet."""
    if user_id == config.OWNER_ID or await db.is_admin(user_id):
        return []
    fsubs = await db.get_fsubs()
    missing = []
    for ch in fsubs:
        cid = ch["channel_id"]
        if ch.get("request_mode") and await db.has_join_req(cid, user_id):
            continue
        try:
            member = await client.get_chat_member(cid, user_id)
            if member.status in (ChatMemberStatus.BANNED, ChatMemberStatus.LEFT):
                missing.append(ch)
        except UserNotParticipant:
            missing.append(ch)
        except Exception:
            # If bot lacks permission or channel invalid, don't permanently block user
            continue
    return missing
