from pyrogram import Client, filters
from pyrogram.enums import ChatMemberStatus
from pyrogram.errors import UserNotParticipant
from database import db
import config

# ---------- command classification ----------
# Free-user commands (visible to everyone, in the default command menu).
USER_COMMANDS_SET = frozenset({
    "start", "search", "help", "about", "status", "stats", "profile", "myplan",
    "redeem", "request", "id",
})

# Owner-only commands (strict split — never usable by normal users or admins):
#  - ban/admin-management/backup/sync/miniapp/setplan/setupi
#  - the image-management commands
# (internal cleanup commands like /cancel and /skip are intentionally absent —
#  they are silent cleanup helpers, not commands a normal user should see)
OWNER_ONLY_COMMANDS_SET = frozenset({
    "ban", "unban", "banlist",
    "addadmin", "add_admin", "deladmin", "remadmin", "admins",
    "backup", "sync", "miniapp",
    "setplan", "setupi",
    "setpic", "getpic", "delpic", "listpics", "addalias", "aliases", "delalias",
    "startpic", "delpost",
})

# Admin-visible commands (owner + admins; never for normal users).
ADMIN_VISIBLE_COMMANDS_SET = frozenset({
    "commands", "genlink", "batch", "nbatch", "vipbatch", "custom_batch",
    "addpremium", "delpremium", "remove_premium",
    "premiumusers", "premium_users", "genpre",
    "settings", "shortner", "setads", "dlt_time", "check_dlt_time",
    "addchnl", "delchnl", "listchnl", "fsub_mode",
    "joinreq", "approve_joinreq", "decline_joinreq", "delreq",
    "db", "adddb", "add_db", "removedb", "rm_db", "setdb", "set_primary", "setprimary",
    "count", "setpostchnl", "addpostchnl", "delpostchnl", "listpostchnl",
    "broadcast", "pbroadcast", "dbroadcast", "users",
})

# Every admin-level command (strike/warning target) — owner-only or admin.
ALL_ADMIN_LEVEL_COMMANDS_SET = OWNER_ONLY_COMMANDS_SET | ADMIN_VISIBLE_COMMANDS_SET

MAX_STRIKES = 3


def command_name(message) -> str:
    """Normalised command name (no bot suffix, lowercase)."""
    try:
        if not message.command:
            return ""
        return message.command[0].split("@")[0].lower()
    except Exception:
        return ""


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
    if user_id == config.OWNER_ID:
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
