import asyncio
import logging
from aiohttp import web
from pyrogram import Client
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton
import config
from database import db
from web import create_web_app
from pyrogram.types import MenuButtonWebApp, WebAppInfo

def _dns_probe_line() -> str:
    """One-line DNS diagnostic for the Atlas cluster (read-only).

    Koyeb documented (April 2023) an incident where SRV/DNS resolution of Atlas
    hostnames silently failed on their platform while the URI still worked on
    localhost. Logging SRV answers at startup makes it possible to tell
    "DNS problem" apart from "Atlas/network problem" from the instance logs.
    """
    try:
        from urllib.parse import urlsplit
        import dns.resolver
        host = urlsplit(config.DB_URI).hostname
        if not host:
            return "skipped (no host parsed from DB_URI)"
        answers = dns.resolver.resolve(f"_mongodb._tcp.{host}", "SRV", lifetime=5)
        names = sorted({str(r.target).rstrip(".") for r in answers})
        return f"SRV ok ({len(names)} hosts): {', '.join(names[:3])}"
    except Exception as e:
        return f"SRV FAILED: {type(e).__name__}: {e}"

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
        self._db_watchdog_task: asyncio.Task | None = None
        self._db_ok: bool = True

    async def _start_web(self):
        """Start the aiohttp health/verification server.

        This MUST come before anything that can raise (Telegram auth or Mongo),
        otherwise the platform's health check fails and the host restarts the
        app in a loop (which is what caused the Telegram 420 FloodWait).
        """
        try:
            app = create_web_app(
                lambda: getattr(self.me, "username", None) or "bot",
                lambda: self,
            )
            self._web_runner = web.AppRunner(app)
            await self._web_runner.setup()
            site = web.TCPSite(self._web_runner, "0.0.0.0", config.PORT)
            await site.start()
            log.info("Web server listening on 0.0.0.0:%s", config.PORT)
        except Exception as e:
            log.warning("Web server failed to start: %s", e)

    async def start(self, *, use_qr=False, except_ids=None):
        # 1. Health-check server first — the platform sees a live service.
        await self._start_web()

        # 2. Authenticate with Telegram. Genuine auth problems (bad token,
        #    Telegram flood-wait) must still crash the app — Koyeb/Render will
        #    restart it, which is the correct semantic.
        await super().start(use_qr=use_qr, except_ids=except_ids)
        me = await self.get_me()
        self.me = me
        log.info("Bot started as @%s (id=%s)", me.username, me.id)

        # 3. MongoDB — best effort, NEVER crash the bot over it.
        if db is None:
            log.error("DB_URI is not set in environment variables — database features unavailable.")
            self._db_ok = False
        else:
            log.info("DNS probe: %s", _dns_probe_line())
            try:
                await db.init_indexes()
                log.info("MongoDB indexes ready")
                self._db_ok = True
            except Exception as e:
                # Degraded mode: keep running so health checks pass; the
                # persistent watchdog below retries every 60 seconds until the
                # connection recovers, whenever that happens.
                log.warning(
                    "MongoDB unreachable at startup (%s) — running in degraded mode. "
                    "Check Atlas Network Access (0.0.0.0/0) and DB_URI.",
                    e,
                )
                self._db_ok = False
            # Persistent watchdog: always runs — stays alive whether startup
            # was healthy or not, and self-heals on transient outages.
            self._db_watchdog_task = asyncio.create_task(self._db_watchdog_loop())

        # 4. Auto-sync Telegram command menu buttons
        try:
            from plugins.admin import sync_bot_commands
            await sync_bot_commands(self)
            log.info("Synced bot commands to Telegram menu")
        except Exception as e:
            log.warning("Command sync error: %s", e)

        # 5. Mini App menu button — the bot's ☰ opens the Mini App on every chat
        try:
            if config.MINI_APP_URL and config.BASE_URL and "0.0.0.0" not in config.MINI_APP_URL:
                await self.set_chat_menu_button(
                    menu_button=MenuButtonWebApp(text="Open Mini App", web_app=WebAppInfo(url=config.MINI_APP_URL))
                )
                log.info("Mini App URL: %s", config.MINI_APP_URL)
        except Exception as e:
            log.warning("Menu button setup failed: %s", e)

        # 6. Lightweight 24h VIP expiry reminder loop + DB health retry loop
        self._reminder_task = asyncio.create_task(self._expiry_reminder_loop())

    async def stop(self, *args):
        for task in (self._reminder_task, self._db_watchdog_task):
            if task:
                task.cancel()
                try:
                    await task
                except Exception:
                    pass
        if self._web_runner:
            await self._web_runner.cleanup()
        await super().stop(*args)

    async def _db_watchdog_loop(self):
        """Persistent connectivity check — self-heals after transient outages.

        Runs for the lifetime of the process (not just at startup), so a bot
        that boots healthy and then hits a network hiccup recovers on its own
        instead of staying stuck in degraded mode forever. Pings every 60s and
        logs a line on each health transition (healthy -> unhealthy or back).
        """
        while True:
            await asyncio.sleep(60)
            try:
                ok = await db.ping()
            except Exception:
                ok = False
            if ok and not self._db_ok:
                log.info("MongoDB connection recovered")
                self._db_ok = True
            elif not ok and self._db_ok:
                log.warning("MongoDB unreachable — DB commands will be guarded until recovery")
                self._db_ok = False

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
