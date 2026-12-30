import asyncio
import time
import secrets
from typing import Any, Optional
from motor.motor_asyncio import AsyncIOMotorClient
import config


class Database:
    def __init__(self, uri: str, db_name: str):
        # Resilience for free-tier hosts (Koyeb/Render): short selection timeout so
        # a dead/unreachable cluster fails fast instead of blocking workers for 30s.
        self._client = AsyncIOMotorClient(
            uri,
            serverSelectionTimeoutMS=8000,
            connectTimeoutMS=8000,
            socketTimeoutMS=30000,
            maxPoolSize=10,
            minPoolSize=1,
            maxIdleTimeMS=60000,
            appname="filestorepremium-bot",
        )
        self.db = self._client[db_name]
        self.users = self.db["users"]
        self.admins = self.db["admins"]
        self.bans = self.db["bans"]
        self.settings = self.db["settings"]
        self.fsub = self.db["fsub_channels"]
        self.join_reqs = self.db["join_requests"]
        self.db_channels = self.db["db_channels"]
        self.post_channels = self.db["post_channels"]
        self.posts = self.db["posts"]
        self.pics = self.db["donghua_pics"]
        self.premium = self.db["premium_users"]
        self.redeem_codes = self.db["redeem_codes"]
        self.verify = self.db["verify_sessions"]
        self.verify_count = self.db["verify_count"]
        self.mini_app_views = self.db["mini_app_views"]
        self.strikes = self.db["strikes"]
        self.verified = self.db["verified_posts"]
        self.free_trials = self.db["free_trials"]
        # Lightweight in-memory TTL cache (reduces MongoDB round-trips on free tier)
        self._settings_cache: Optional[dict[str, Any]] = None
        self._settings_cache_at: float = 0.0
        self._fsub_cache: Optional[list[dict]] = None
        self._fsub_cache_at: float = 0.0
        # Circuit breaker: after a network failure the bot stops hammering Atlas
        # for a short window (free-tier hosts are slow/unreliable). Successful
        # pings close the circuit again.
        self._circuit_open_until: float = 0.0
        self._circuit_cooldown: float = 20.0

    # ---------- CONNECTIVITY ----------
    def circuit_open(self) -> bool:
        """True while the DB is in cool-down after a recent failure."""
        return self._circuit_open_until > time.time()

    def mark_failure(self):
        self._circuit_open_until = time.time() + self._circuit_cooldown

    def mark_success(self):
        self._circuit_open_until = 0.0

    async def ping(self, timeout: float = 6.0) -> bool:
        """Lightweight server ping used for health checks / recovery retries."""
        try:
            await asyncio.wait_for(self.users.find_one({"_id": "__health_check__"}), timeout=timeout)
            self.mark_success()
            return True
        except Exception:
            self.mark_failure()
            return False

    async def init_indexes(self):
        await self.users.create_index("user_id", unique=True)
        await self.admins.create_index("user_id", unique=True)
        await self.bans.create_index("user_id", unique=True)
        await self.fsub.create_index("channel_id", unique=True)
        await self.db_channels.create_index("channel_id", unique=True)
        await self.posts.create_index("code", unique=True)
        await self.posts.create_index("title_slug")
        await self.pics.create_index("slug", unique=True)
        await self.pics.create_index("aliases")
        await self.pics.create_index("anilist_id")
        await self.premium.create_index("user_id", unique=True)
        await self.free_trials.create_index("user_id", unique=True)
        await self.redeem_codes.create_index("code", unique=True)
        await self.verify.create_index("token", unique=True)
        await self.verify.create_index("expires_at", expireAfterSeconds=0)
        await self.mini_app_views.create_index("ts")
        # Ensure primary DB channel exists if configured
        if config.CHANNEL_ID:
            await self.add_db_channel(config.CHANNEL_ID, "Primary", is_primary=True)

    # ---------- SETTINGS ----------
    async def get_settings(self) -> dict[str, Any]:
        now = time.time()
        if self._settings_cache is not None and (now - self._settings_cache_at) < 45:
            return dict(self._settings_cache)
        doc = await self.settings.find_one({"_id": "global"})
        defaults = {
            "_id": "global",
            "auto_delete": 0,  # seconds, 0 = disabled
            "protect_content": False,
            "hide_caption": False,
            "custom_caption": "",
            "button_name": "",
            "button_url": "",
            "start_msg": "",
            "start_pic": "",
            "start_pics": [],
            "fsub_msg": config.DEFAULT_FSUB_MSG,
            "fsub_pic": "",
            "about_msg": config.DEFAULT_ABOUT_MSG,
            # Verification toggles
            "shortener_enabled": False,
            "shortener_url": "",
            "shortener_api": "",
            "shortener_tutorial": "",
            "ads_enabled": False,
            "ads_url": "",
            "ads_count": 2,
            "ads_seconds": 8,
            "stars_invoice_enabled": False,
            "plan_enabled": True,
            "plan_msg": config.DEFAULT_PLAN_MSG,
            "plan_pic": "",
            "upi_id": "",
            "plan_durations": [
                {"label": "1 Month", "seconds": 30 * 86400, "price": 50},
                {"label": "3 Months", "seconds": 90 * 86400, "price": 125},
                {"label": "6 Months", "seconds": 180 * 86400, "price": 250},
                {"label": "1 Year", "seconds": 365 * 86400, "price": 500},
            ],
            "free_after_hours": config.FREE_AFTER_HOURS,
            "relock_after_days": config.RELOCK_AFTER_DAYS,
        }
        if not doc:
            await self.settings.insert_one(defaults)
            self._settings_cache = defaults
            self._settings_cache_at = now
            return dict(defaults)
        for k, v in defaults.items():
            doc.setdefault(k, v)
        # One-time migration: the access window was 3h free / 20d re-lock.
        # Bump the *legacy defaults* (and only those — a deliberately-set
        # other window is never overwritten) to the new 5h / 1d window.
        if doc.get("access_window_v2") is not True:
            if doc.get("free_after_hours") == 3 and doc.get("relock_after_days") == 20:
                await self.settings.update_one(
                    {"_id": "global"},
                    {"$set": {"free_after_hours": config.FREE_AFTER_HOURS, "relock_after_days": config.RELOCK_AFTER_DAYS}},
                )
                doc["free_after_hours"] = config.FREE_AFTER_HOURS
                doc["relock_after_days"] = config.RELOCK_AFTER_DAYS
            await self.settings.update_one(
                {"_id": "global"}, {"$set": {"access_window_v2": True}}
            )
            doc["access_window_v2"] = True
        self._settings_cache = doc
        self._settings_cache_at = now
        return dict(doc)

    async def update_settings(self, **kwargs):
        await self.settings.update_one(
            {"_id": "global"}, {"$set": kwargs}, upsert=True
        )
        self._settings_cache = None

    # ---------- USERS ----------
    async def add_user(self, user_id: int, name: str = ""):
        await self.users.update_one(
            {"user_id": user_id},
            {"$setOnInsert": {"user_id": user_id, "joined_at": int(time.time())},
             "$set": {"name": name}},
            upsert=True,
        )

    async def get_all_user_ids(self) -> list[int]:
        return [u["user_id"] async for u in self.users.find({}, {"user_id": 1})]

    async def count_users(self) -> int:
        return await self.users.count_documents({})

    # ---------- ADMINS ----------
    async def add_admin(self, user_id: int):
        await self.admins.update_one(
            {"user_id": user_id}, {"$set": {"user_id": user_id}}, upsert=True
        )

    async def del_admin(self, user_id: int):
        await self.admins.delete_one({"user_id": user_id})

    async def get_admins(self) -> list[int]:
        ids = [a["user_id"] async for a in self.admins.find({}, {"user_id": 1})]
        if config.OWNER_ID and config.OWNER_ID not in ids:
            ids.insert(0, config.OWNER_ID)
        return ids

    async def is_admin(self, user_id: int) -> bool:
        if user_id == config.OWNER_ID:
            return True
        return bool(await self.admins.find_one({"user_id": user_id}))

    # ---------- BANS ----------
    async def ban_user(self, user_id: int, reason: str = ""):
        await self.bans.update_one(
            {"user_id": user_id},
            {"$set": {"user_id": user_id, "reason": reason, "banned_at": int(time.time())}},
            upsert=True,
        )

    async def delete_user(self, user_id: int):
        await self.users.delete_one({"user_id": user_id})

    async def unban_user(self, user_id: int):
        await self.bans.delete_one({"user_id": user_id})

    async def is_banned(self, user_id: int) -> bool:
        return bool(await self.bans.find_one({"user_id": user_id}))

    async def get_banlist(self) -> list[dict]:
        return [b async for b in self.bans.find({})]

    # ---------- STRIKES ----------
    async def inc_strike(self, user_id: int, command: str = "") -> int:
        """Increment a user's strike counter; returns the new count."""
        await self.strikes.update_one(
            {"user_id": user_id},
            {
                "$inc": {"count": 1},
                "$set": {"last_cmd": command, "updated_at": int(time.time())},
                "$setOnInsert": {"user_id": user_id},
            },
            upsert=True,
        )
        doc = await self.strikes.find_one({"user_id": user_id})
        return int((doc or {}).get("count", 0))

    async def get_strikes(self, user_id: int) -> int:
        doc = await self.strikes.find_one({"user_id": user_id})
        return int((doc or {}).get("count", 0))

    async def reset_strikes(self, user_id: int):
        await self.strikes.delete_one({"user_id": user_id})

    # ---------- FORCE SUB ----------
    async def add_fsub(self, channel_id: int, title: str = "", request_mode: bool = False):
        await self.fsub.update_one(
            {"channel_id": channel_id},
            {"$set": {"channel_id": channel_id, "title": title, "request_mode": request_mode}},
            upsert=True,
        )
        self._fsub_cache = None

    async def del_fsub(self, channel_id: int):
        await self.fsub.delete_one({"channel_id": channel_id})
        await self.join_reqs.delete_many({"channel_id": channel_id})
        self._fsub_cache = None

    async def get_fsubs(self) -> list[dict]:
        now = time.time()
        if self._fsub_cache is not None and (now - self._fsub_cache_at) < 45:
            return list(self._fsub_cache)
        res = [c async for c in self.fsub.find({})]
        self._fsub_cache = res
        self._fsub_cache_at = now
        return list(res)

    async def set_fsub_mode(self, channel_id: int, request_mode: bool) -> Optional[bool]:
        doc = await self.fsub.find_one({"channel_id": channel_id})
        if not doc:
            return None
        await self.fsub.update_one(
            {"channel_id": channel_id}, {"$set": {"request_mode": request_mode}}
        )
        self._fsub_cache = None
        return request_mode

    async def toggle_fsub_mode(self, channel_id: int) -> Optional[bool]:
        doc = await self.fsub.find_one({"channel_id": channel_id})
        if not doc:
            return None
        return await self.set_fsub_mode(channel_id, not doc.get("request_mode", False))

    async def add_join_req(self, channel_id: int, user_id: int):
        await self.join_reqs.update_one(
            {"channel_id": channel_id, "user_id": user_id},
            {"$set": {"channel_id": channel_id, "user_id": user_id, "at": int(time.time())}},
            upsert=True,
        )

    async def has_join_req(self, channel_id: int, user_id: int) -> bool:
        return bool(await self.join_reqs.find_one({"channel_id": channel_id, "user_id": user_id}))

    async def clear_join_reqs(self, channel_id: Optional[int] = None):
        if channel_id is None:
            await self.join_reqs.delete_many({})
        else:
            await self.join_reqs.delete_many({"channel_id": channel_id})

    async def get_join_reqs(self, channel_id: Optional[int] = None) -> list[dict]:
        if channel_id is None:
            docs = [d async for d in self.join_reqs.find({})]
        else:
            docs = [d async for d in self.join_reqs.find({"channel_id": channel_id})]
        return docs

    async def remove_join_req(self, channel_id: int, user_id: int):
        await self.join_reqs.delete_one({"channel_id": channel_id, "user_id": user_id})

    # ---------- DB CHANNELS ----------
    async def add_db_channel(self, channel_id: int, label: str = "", is_primary: bool = False):
        if is_primary:
            await self.db_channels.update_many({}, {"$set": {"is_primary": False}})
        await self.db_channels.update_one(
            {"channel_id": channel_id},
            {"$set": {"channel_id": channel_id, "label": label, "is_primary": is_primary}},
            upsert=True,
        )

    async def del_db_channel(self, channel_id: int):
        await self.db_channels.delete_one({"channel_id": channel_id})

    async def get_db_channels(self) -> list[dict]:
        return [c async for c in self.db_channels.find({})]

    async def set_primary_db_channel(self, channel_id: int) -> bool:
        doc = await self.db_channels.find_one({"channel_id": channel_id})
        if not doc:
            return False
        await self.db_channels.update_many({}, {"$set": {"is_primary": False}})
        await self.db_channels.update_one({"channel_id": channel_id}, {"$set": {"is_primary": True}})
        return True

    async def get_primary_db_channel(self) -> int:
        doc = await self.db_channels.find_one({"is_primary": True})
        if doc:
            return doc["channel_id"]
        doc = await self.db_channels.find_one({})
        return doc["channel_id"] if doc else config.CHANNEL_ID

    # ---------- POST CHANNELS ----------
    async def add_post_channel(self, channel_id: int, title: str = ""):
        await self.post_channels.update_one(
            {"channel_id": channel_id},
            {"$set": {"channel_id": channel_id, "title": title}},
            upsert=True,
        )

    async def del_post_channel(self, channel_id: int):
        await self.post_channels.delete_one({"channel_id": channel_id})

    async def get_post_channels(self) -> list[dict]:
        return [c async for c in self.post_channels.find({})]

    # ---------- POSTS ----------
    async def save_post(self, data: dict) -> str:
        code = data.get("code") or secrets.token_urlsafe(8).replace("-", "").replace("_", "")[:10]
        data["code"] = code
        data.setdefault("uploaded_at", int(time.time()))
        data.setdefault("views", 0)
        await self.posts.update_one({"code": code}, {"$set": data}, upsert=True)
        return code

    async def get_post(self, code: str) -> Optional[dict]:
        return await self.posts.find_one({"code": code})

    async def delete_post(self, code: str) -> bool:
        res = await self.posts.delete_one({"code": code})
        return bool(res and res.deleted_count)

    async def delete_verify_sessions_for_post(self, post_code: str) -> int:
        res = await self.verify.delete_many({"post_code": post_code})
        return res.deleted_count if res else 0

    async def inc_post_views(self, code: str):
        await self.posts.update_one({"code": code}, {"$inc": {"views": 1}})

    async def search_posts(self, query: str, limit: int = 8) -> list[dict]:
        q = query.strip()
        if not q:
            return []
        import re as _re
        safe = _re.escape(q)
        safe_slug = _re.escape(q.lower().replace(" ", "_"))
        cursor = self.posts.find(
            {
                "$or": [
                    {"title": {"$regex": safe, "$options": "i"}},
                    {"title_slug": {"$regex": safe_slug, "$options": "i"}},
                ]
            }
        ).sort("uploaded_at", -1).limit(limit)
        return [p async for p in cursor]

    async def count_posts(self) -> int:
        return await self.posts.count_documents({})

    # ---------- DONGHUA PICS & MULTI-ALIASES ----------
    async def find_pic(self, slug: str, aliases: list[str] | None = None, anilist_id: int | None = None) -> Optional[dict]:
        if anilist_id:
            doc = await self.pics.find_one({"anilist_id": anilist_id})
            if doc:
                return doc
        if slug:
            doc = await self.pics.find_one({"$or": [{"slug": slug}, {"aliases": slug}]})
            if doc:
                return doc
        for a in (aliases or []):
            if a:
                doc = await self.pics.find_one({"$or": [{"slug": a}, {"aliases": a}]})
                if doc:
                    return doc
        return None

    async def save_pic(self, slug: str, title: str, file_id: str, aliases: list[str] | None = None, anilist_id: int | None = None, mal_id: int | None = None):
        clean_aliases = list({slug, *(a for a in (aliases or []) if a)})
        update: dict[str, Any] = {
            "$set": {
                "slug": slug,
                "title": title,
                "file_id": file_id,
                "updated_at": int(time.time()),
            },
            "$addToSet": {"aliases": {"$each": clean_aliases}},
        }
        if anilist_id:
            update["$set"]["anilist_id"] = anilist_id
        if mal_id:
            update["$set"]["mal_id"] = mal_id
        await self.pics.update_one({"slug": slug}, update, upsert=True)

    async def add_aliases(self, slug: str, new_aliases: list[str]) -> bool:
        doc = await self.find_pic(slug)
        if not doc:
            return False
        await self.pics.update_one(
            {"_id": doc["_id"]},
            {"$addToSet": {"aliases": {"$each": [a for a in new_aliases if a]}}},
        )
        return True

    async def del_alias(self, slug: str, alias: str) -> bool:
        doc = await self.find_pic(slug)
        if not doc:
            return False
        await self.pics.update_one({"_id": doc["_id"]}, {"$pull": {"aliases": alias}})
        return True

    async def del_pic(self, slug: str) -> bool:
        doc = await self.find_pic(slug)
        if not doc:
            return False
        await self.pics.delete_one({"_id": doc["_id"]})
        return True

    async def list_pics(self, limit: int = 50) -> list[dict]:
        return [p async for p in self.pics.find({}).sort("updated_at", -1).limit(limit)]

    async def delete_all_pics(self) -> int:
        res = await self.pics.delete_many({})
        return res.deleted_count

    # ---------- FREE TRIAL (1-day, once per account) ----------
    async def has_trial(self, user_id: int) -> bool:
        doc = await self.free_trials.find_one({"user_id": user_id})
        return bool(doc)

    async def mark_trial_used(self, user_id: int):
        await self.free_trials.update_one(
            {"user_id": user_id},
            {"$set": {"user_id": user_id, "claimed_at": int(time.time())}},
            upsert=True,
        )

    # ---------- PREMIUM / VIP ----------
    async def add_premium(self, user_id: int, duration_seconds: int) -> int:
        now = int(time.time())
        existing = await self.premium.find_one({"user_id": user_id})
        base = existing["expires_at"] if (existing and existing.get("expires_at", 0) > now) else now
        new_exp = base + duration_seconds
        await self.premium.update_one(
            {"user_id": user_id},
            {"$set": {"user_id": user_id, "expires_at": new_exp, "reminded_24h": False}},
            upsert=True,
        )
        return new_exp

    async def del_premium(self, user_id: int):
        await self.premium.delete_one({"user_id": user_id})

    async def get_premium(self, user_id: int) -> Optional[dict]:
        doc = await self.premium.find_one({"user_id": user_id})
        if not doc:
            return None
        if doc.get("expires_at", 0) <= int(time.time()):
            await self.premium.delete_one({"user_id": user_id})
            return None
        return doc

    async def is_premium(self, user_id: int) -> bool:
        return bool(await self.get_premium(user_id))

    async def list_premium(self) -> list[dict]:
        now = int(time.time())
        await self.premium.delete_many({"expires_at": {"$lte": now}})
        return [p async for p in self.premium.find({}).sort("expires_at", 1)]

    async def get_expiring_soon(self, within_seconds: int = 86400) -> list[dict]:
        now = int(time.time())
        cursor = self.premium.find({
            "expires_at": {"$gt": now, "$lte": now + within_seconds},
            "reminded_24h": {"$ne": True},
        })
        return [p async for p in cursor]

    async def mark_reminded(self, user_id: int):
        await self.premium.update_one({"user_id": user_id}, {"$set": {"reminded_24h": True}})

    # ---------- REDEEM CODES ----------
    async def create_redeem_codes(self, duration_seconds: int, count: int = 1, max_uses: int = 1) -> list[str]:
        codes = []
        now = int(time.time())
        for _ in range(count):
            code = "VIP-" + secrets.token_hex(4).upper()
            await self.redeem_codes.insert_one({
                "code": code,
                "duration_seconds": duration_seconds,
                "max_uses": max_uses,
                "used_by": [],
                "created_at": now,
            })
            codes.append(code)
        return codes

    async def redeem_code(self, code: str, user_id: int) -> tuple[bool, str, int]:
        code = code.strip().upper()
        doc = await self.redeem_codes.find_one({"code": code})
        if not doc:
            return False, "Invalid redeem code.", 0
        if user_id in doc.get("used_by", []):
            return False, "You have already redeemed this code! (1 use per user)", 0
        if len(doc.get("used_by", [])) >= doc.get("max_uses", 1):
            return False, "This code has reached its maximum number of uses.", 0
        await self.redeem_codes.update_one(
            {"code": code},
            {"$addToSet": {"used_by": user_id}},
        )
        new_exp = await self.add_premium(user_id, doc["duration_seconds"])
        return True, "Code redeemed successfully!", new_exp

    # ---------- VERIFY SESSIONS ----------
    async def create_verify_session(self, token: str, user_id: int, post_code: str, mode: str, ttl: int = 1800, quality_filter: str | None = None) -> dict:
        from datetime import datetime, timezone, timedelta
        doc = {
            "token": token,
            "user_id": user_id,
            "post_code": post_code,
            "mode": mode,  # "shortener" or "ads"
            "ip": "",
            "user_agent": "",
            "started_at": 0,
            "ad_step": 0,
            "verified": False,
            "quality_filter": quality_filter or "",
            "expires_at": datetime.now(timezone.utc) + timedelta(seconds=ttl),
        }
        await self.verify.insert_one(doc)
        return doc

    async def get_verify_session(self, token: str) -> Optional[dict]:
        return await self.verify.find_one({"token": token})

    async def update_verify_session(self, token: str, **kwargs):
        await self.verify.update_one({"token": token}, {"$set": kwargs})

    # ---------- USER-VERIFIED POSTS (per-user memory of which post they unlocked) ----------
    # One post per user — the most recently verified one. Ads/shortener for a
    # post unlock ONLY that post: watching ads for one donghua must never
    # unlock a different one.
    async def set_user_verified(self, user_id: int, post_code: str, quality_filter: str = "", mode: str = "ads") -> None:
        doc = {
            "user_id": user_id,
            "post_code": post_code,
            "quality_filter": quality_filter or "",
            "mode": mode or "ads",
            "verified_at": int(time.time()),
        }
        await self.verified.update_one(
            {"user_id": user_id},
            {"$set": doc},
            upsert=True,
        )

    async def get_user_verified(self, user_id: int) -> Optional[dict]:
        return await self.verified.find_one({"user_id": user_id})

    # ---------- VERIFY COUNTERS (FileStore Token /count) ----------
    async def inc_verify_count(self, post_code: str) -> int:
        doc = await self.verify_count.find_one_and_update(
            {"post_code": post_code},
            {"$inc": {"count": 1}, "$set": {"post_code": post_code, "updated_at": int(time.time())}},
            upsert=True,
            return_document=True,
        )
        return doc.get("count", 1) if doc else 1

    async def get_verify_count(self, post_code: Optional[str] = None):
        """Return per-post counts if post_code given; otherwise total + per-post dict."""
        if post_code:
            doc = await self.verify_count.find_one({"post_code": post_code})
            return doc.get("count", 0) if doc else 0
        docs = [d async for d in self.verify_count.find({})]
        total = sum(d.get("count", 0) for d in docs)
        return {"total": total, "per_post": {d["post_code"]: d["count"] for d in docs}}

    # ---------- MINI APP VIEWS ----------
    async def record_mini_app_view(self, event: str = "view", detail: str = "", user_id: Optional[int] = None):
        """Append a page-view / conversion event for the Mini App.

        `event` is typically 'view' or 'conversion' — lets the owners see how
        often the app is opened, and how many views turned into conversions.
        """
        await self.mini_app_views.insert_one({
            "event": event,
            "detail": detail,
            "user_id": user_id,
            "ts": int(time.time()),
        })

    async def mini_app_stats(self) -> dict:
        views = await self.mini_app_views.count_documents({"event": "view"})
        conversions = await self.mini_app_views.count_documents({"event": "conversion"})
        return {"views": views, "conversions": conversions}

    # ---------- BACKUP ----------
    async def export_backup(self) -> dict:
        settings = await self.get_settings()
        pics = [
            {k: v for k, v in p.items() if k != "_id"}
            async for p in self.pics.find({})
        ]
        posts = [
            {k: v for k, v in p.items() if k != "_id"}
            async for p in self.posts.find({})
        ]
        fsubs = [
            {k: v for k, v in c.items() if k != "_id"}
            async for c in self.fsub.find({})
        ]
        db_ch = [
            {k: v for k, v in c.items() if k != "_id"}
            async for c in self.db_channels.find({})
        ]
        return {
            "exported_at": int(time.time()),
            "settings": settings,
            "donghua_pics": pics,
            "posts": posts,
            "fsub_channels": fsubs,
            "db_channels": db_ch,
        }


db = Database(config.DB_URI, config.DB_NAME) if config.DB_URI else None
