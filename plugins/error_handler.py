"""Global safety net for unhandled DB/network exceptions.

The per-command `@db_guard` decorator handles the common cases. This handler catches
anything that slips through (e.g. errors raised from callbacks or helper code) and
logs it with a clear message. It must never raise.
"""
import logging
import pymongo.errors
from pyrogram import Client

log = logging.getLogger(__name__)


@Client.on_error((pymongo.errors.PyMongoError, TimeoutError, ConnectionError, OSError))
async def on_db_error(client, error, handler, update, users, chats):
    try:
        log.warning("Unhandled DB error in %s: %s", getattr(handler, "callback", handler), error)
    except Exception:
        pass
