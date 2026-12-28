"""Friendly handling for MongoDB/network failures across command handlers.

Wraps a handler so that a dead/unreachable database (e.g. Atlas IP not whitelisted
for the free-tier host) produces a clear message to the user instead of a crash.

A circuit breaker is used: once a failure is recorded the bot stops hitting the
database immediately for a short cooldown, so users get a fast, clear error rather
than an 8-second stall per command.
"""
from functools import wraps
import logging

import pymongo.errors
import pyrogram
from pyrogram.types import CallbackQuery

from database import db

log = logging.getLogger(__name__)

_DB_ERRS = (pymongo.errors.PyMongoError, TimeoutError, ConnectionError, OSError)

_FRIENDLY = (
    "⚠️ <b>Database error.</b> The server could not reach the database.\n\n"
    "Please try again in a moment. If it persists, contact the bot owner."
)

_CIRCUIT_MSG = (
    "⚠️ <b>Database temporarily unavailable.</b> The server is retrying and "
    "should come back shortly. Please try again in a moment."
)


async def _reply_friendly(update, text: str):
    try:
        if isinstance(update, CallbackQuery):
            if update.message:
                await update.message.reply_text(text)
        elif update is not None and hasattr(update, "reply_text"):
            await update.reply_text(text)
    except Exception:
        pass


def db_guard(func):
    @wraps(func)
    async def wrapper(client, update, *args, **kwargs):
        # Fast-fail while the circuit breaker is open (after recent DB failures).
        if db is not None and db.circuit_open():
            await _reply_friendly(update, _CIRCUIT_MSG)
            return
        try:
            result = await func(client, update, *args, **kwargs)
            if db is not None:
                db.mark_success()
            return result
        except (pyrogram.StopPropagation, pyrogram.ContinuePropagation):
            raise
        except _DB_ERRS as e:
            log.warning("DB failure in %s: %s", getattr(func, "__name__", func), e)
            if db is not None:
                db.mark_failure()
            await _reply_friendly(update, _FRIENDLY)
        except Exception:
            log.exception("Unexpected error in %s", getattr(func, "__name__", func))
            await _reply_friendly(update, "⚠️ Something went wrong while handling your request. Please try again.")
    return wrapper
