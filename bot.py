import asyncio
import logging
from aiohttp import web
from pyrogram import Client
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton
import config
from database import db
from web import create_web_app

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(name)s - %(message)s",
)
log = logging.getLogger("FileStorePremium")


class Bot(Client):
    def __init__(self):
        super().__init__(
            name="filestore_premium_bot",
            api_id=config.APP_ID,
            api_hash=config.API_HASH,
            bot_token=config.TG_BOT_TOKEN,
            workers=config.WORKERS,
            plugins={"root": "plugins"},
        )
        self._web_runner: web.AppRunner | None = None
        self._reminder_task: asyncio.Task | None = None

    async def start(self, *, use_qr=False, except_ids=None):
        await super().start(use_qr=use_qr, except_ids=except_ids)
        me = await self.get_me()
        self.me = me
        log.info("Bot started as @%s (id=%s)", me.username, me.id)

        if db is None:
            raise RuntimeError("DB_URI is not set in environment variables.")
        await db.init_indexes()

        # Start aiohttp health check + verification server for Koyeb / Render free tier
        app = create_web_app(lambda: self.me.username)
        self._web_runner = web.AppRunner(app)
        await self._web_runner.setup()
        site = web.TCPSite(self._web_runner, "0.0.0.0", config.PORT)
        await site.start()
        log.info("Web server listening on 0.0.0.0:%s", config.PORT)

        # Auto-sync Telegram command menu buttons
        try:
            from plugins.admin import sync_bot_commands
            await sync_bot_commands(self)
            log.info("Synced bot commands to Telegram menu")
        except Exception as e:
            log.warning("Command sync error: %s", e)

        # Lightweight 24h VIP expiry reminder loop
        self._reminder_task = asyncio.create_task(self._expiry_reminder_loop())

    async def stop(self, *args):
        if self._reminder_task:
            self._reminder_task.cancel()
        if self._web_runner:
            await self._web_runner.cleanup()
        await super().stop(*args)

    async def _expiry_reminder_loop(self):
        while True:
            try:
                await asyncio.sleep(1800)  # check every 30 minutes (free-tier friendly)
                expiring = await db.get_expiring_soon(86400)
                kb = InlineKeyboardMarkup([[InlineKeyboardButton("Renew VIP Plan", callback_data="show_plan")]])
                for u in expiring:
                    try:
                        await self.send_message(
                            u["user_id"],
                            "<b>VIP Expiry Reminder</b>\n\n"
                            "Your VIP Premium plan expires within the next <b>24 hours</b>.\n"
                            "Tap below to renew and keep direct ad-free access!",
                            reply_markup=kb,
                        )
                    except Exception:
                        pass
                    await db.mark_reminded(u["user_id"])
            except asyncio.CancelledError:
                break
            except Exception as e:
                log.warning("Reminder loop error: %s", e)
