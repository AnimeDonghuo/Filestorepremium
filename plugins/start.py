import random
import time
from pyrogram import Client, filters
from pyrogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo
from database import db
from utils.helpers import format_duration
from utils.delivery import deliver_post
import config
from utils.guard import db_guard

_SEARCH_COOLDOWN: dict[int, float] = {}
_SEARCH_STATE: dict[int, dict] = {}
_PAGE_SIZE = 5


def _start_text(user, is_owner: bool) -> str:
    greeting = "👑 Welcome back, <b>Owner</b>" if is_owner else f"✨ Welcome, {user.mention}"
    body = (
        f"✨ <b>FILE STORE PREMIUM</b>\n"
        "────────────────────\n\n"
        f"{greeting}\n\n"
        "<b>Your permanent donghua & anime file store.</b>\n"
        "Files never expire on your side — tap any link from our channel "
        "to get your file instantly.\n\n"
        "📌 <b>Why this store?</b>\n"
        "• 🔒 <b>Permanent storage</b> for every release\n"
        "• 📺 <b>Auto-post</b> with cover art, synopsis & quality\n"
        "• ⭐️ <b>VIP plans</b> — zero ads, instant access\n"
        "• 🔍 <b>Fast search</b> by anime / donghua name\n\n"
        "🚀 <b>Mini App</b> — tap below to open the catalogue UI\n\n"
        "👇 <i>Tap any button below to get started.</i>"
    )
    return body


def _mini_app_button() -> InlineKeyboardMarkup:
    if not config.MINI_APP_URL or "0.0.0.0" in config.MINI_APP_URL:
        return InlineKeyboardMarkup([
            [InlineKeyboardButton("🔍 Search Donghua", switch_inline_query_current_chat=""),
             InlineKeyboardButton("⭐ VIP Plans", callback_data="show_plan")],
            [InlineKeyboardButton("❓ Help", callback_data="help_btn"),
             InlineKeyboardButton("ℹ️ About", callback_data="about_bot")],
        ])
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🚀 Open Mini App", web_app=WebAppInfo(url=config.MINI_APP_URL))],
        [InlineKeyboardButton("🔍 Search Donghua", switch_inline_query_current_chat=""),
         InlineKeyboardButton("⭐ VIP Plans", callback_data="show_plan")],
        [InlineKeyboardButton("❓ Help", callback_data="help_btn"),
         InlineKeyboardButton("ℹ️ About", callback_data="about_bot")],
    ])


@Client.on_message(filters.command("start") & filters.private)
@db_guard
async def start_cmd(client: Client, message: Message):
    user = message.from_user
    if not user:
        return
    await db.add_user(user.id, user.first_name or "")
    if await db.is_banned(user.id):
        await message.reply_text("You are banned from using this bot.")
        return

    args = message.command[1:] if len(message.command) > 1 else []
    if not args:
        settings = await db.get_settings()
        is_owner = user.id == config.OWNER_ID
        text = (settings.get("start_msg") or "").format(
            mention=user.mention, first=user.first_name or "", id=user.id
        ) if settings.get("start_msg") else _start_text(user, is_owner)
        kb = _mini_app_button()
        pics = settings.get("start_pics") or []
        pic = random.choice(pics) if pics else (settings.get("start_pic") or "")
        if pic:
            try:
                await message.reply_photo(pic, caption=text, reply_markup=kb)
                return
            except Exception:
                pass
        await message.reply_text(text, reply_markup=kb)
        return

    arg = args[0]

    # Callback from verified shortener or 2-ad session
    if arg.startswith("v_"):
        token = arg[2:]
        sess = await db.get_verify_session(token)
        if not sess or sess.get("user_id") != user.id:
            await message.reply_text("Invalid or expired verification token (tokens are locked to your account).")
            return
        if not sess.get("verified"):
            await message.reply_text("Verification is not completed yet.")
            return
        post = await db.get_post(sess["post_code"])
        if not post:
            await message.reply_text("Post not found or deleted.")
            return
        # Remember this verification — ads/shortener for THIS post unlock
        # only this post (one remembered post per user, it does not unlock
        # any other post).
        try:
            await db.set_user_verified(
                user.id, sess["post_code"],
                quality_filter=sess.get("quality_filter") or "",
                mode=sess.get("mode") or "ads",
            )
        except Exception:
            pass
        await db.verify.delete_one({"token": token})
        await deliver_post(client, message, post, quality_filter=sess.get("quality_filter") or None, verified=True)
        return

    # Regular file post code — optionally quality-filtered
    # (<code>-<quality>, e.g. https://t.me/bot?start=CODE-1080p).
    code_part, quality_part = arg, None
    if "-" in arg:
        code_part, _, q = arg.rpartition("-")
        if q and code_part.isalnum() and q.isalnum():
            quality_part = q
        else:
            code_part, quality_part = arg, None
    post = await db.get_post(code_part)
    if not post:
        await message.reply_text("This link is invalid or the file has been removed.")
        return

    # Guard against stale/unknown quality suffixes (post has no per-file
    # qualities, or that quality isn't among them) — deliver everything.
    if quality_part:
        msg_qualities = post.get("msg_qualities") or {}
        all_qs = {str(v).lower() for v in msg_qualities.values()}
        if not all_qs or quality_part.lower() not in all_qs:
            quality_part = None

    await deliver_post(client, message, post, quality_filter=quality_part)


@Client.on_callback_query(filters.regex("^about_bot$"))
@db_guard
async def about_cb(_, query: CallbackQuery):
    settings = await db.get_settings()
    text = settings.get("about_msg") or config.DEFAULT_ABOUT_MSG
    await query.message.edit_text(
        text,
        reply_markup=_panel_kb(),
    )


@Client.on_callback_query(filters.regex("^close_msg$"))
async def close_cb(_, query: CallbackQuery):
    try:
        await query.message.delete()
    except Exception:
        await query.answer()


@Client.on_callback_query(filters.regex("^help_btn$"))
@db_guard
async def help_cb(client: Client, query: CallbackQuery):
    user = query.from_user
    await query.message.edit_text(await _help_text(user, query), reply_markup=_panel_kb())


SUPPORT_URL = "https://t.me/Ayu_contact_bot"
SUPPORT_LABEL = "🛟 Support · @Ayu_contact_bot"


def _panel_kb() -> InlineKeyboardMarkup:
    """Panel keyboard (Help / About): support button + close."""
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(SUPPORT_LABEL, url=SUPPORT_URL)],
        [InlineKeyboardButton("Close", callback_data="close_msg")],
    ])


# ---------- HELP ----------
async def _help_text(user, query=None) -> str:
    is_owner = user.id == config.OWNER_ID
    if is_owner:
        return (
            "<b>📖 Help — Admin</b>\n\n"
            "<b>Posts & Files:</b>\n"
            "/genlink — generate link from a file reply\n"
            "/batch — batch link from message range\n"
            "/vipbatch — VIP-only batch link (no ads/verification)\n"
            "/custom_batch — custom batch link\n"
            "/setpic · getpic · delpic · listpics · addalias · aliases · delalias\n"
            "/delpost — delete a post so it won't appear in inline/search\n\n"
            "<b>Premium & Codes:</b>\n"
            "/setplan · /setupi · /addpremium · /delpremium · /premiumusers · /genpre\n\n"
            "<b>Channels & ForceSub:</b>\n"
            "/adddb · /setdb · /removedb · /db · /addchnl · /delchnl · /listchnl · /fsub_mode\n\n"
            "<b>Broadcast & Stats:</b>\n"
            "/broadcast · /pbroadcast · /dbroadcast\n"
            "/stats · /status · /users · /count · /backup\n\n"
            "<b>Settings:</b>\n"
            "/settings · /shortner · /setads · /dlt_time · /check_dlt_time · /startpic\n\n"
            "/help — this panel · /commands — full command list\n"
            "🚀 <b>Open Mini App</b> — the catalogue UI with Monetag monetization"
        )
    return (
        "<b>📖 Help — User</b>\n\n"
        "/search &lt;name&gt; — find donghua posts\n"
        "/profile · /myplan — view your role and VIP plan\n"
        "/redeem &lt;code&gt; — redeem a VIP code\n"
        "/request — request a donghua/anime\n"
        "/id — your Telegram ID\n"
        "/about — see what this bot does\n"
        "/help — this panel"
    )


@Client.on_message(filters.command("help") & filters.private)
@db_guard
async def help_cmd(_, message: Message):
    await message.reply_text(await _help_text(message.from_user, message), reply_markup=_panel_kb())


# ---------- ABOUT ----------
@Client.on_message(filters.command("about") & filters.private)
@db_guard
async def about_cmd(_, message: Message):
    is_owner = message.from_user.id == config.OWNER_ID
    settings = await db.get_settings()
    text = settings.get("about_msg") or config.DEFAULT_ABOUT_MSG
    if is_owner:
        text += "\n\n🔑 <b>Owner mode</b> — you have full access to admin commands."
    await message.reply_text(text, reply_markup=_panel_kb())


# ---------- STATUS ----------
_START_TIME = time.time()


@Client.on_message(filters.command("status") & filters.private)
@db_guard
async def status_cmd(_, message: Message):
    is_owner = message.from_user.id == config.OWNER_ID
    uptime = int(time.time() - _START_TIME)
    h, rem = divmod(uptime, 3600)
    m, s = divmod(rem, 60)
    if not is_owner:
        await message.reply_text(f"<b>✅ Bot Status</b>\n\nUptime: <b>{h}h {m}m {s}s</b>\nAll systems operational.")
        return
    users = await db.count_users()
    posts = await db.count_posts()
    prems = len(await db.list_premium())
    bans = len(await db.get_banlist())
    fsubs = await db.get_fsubs()
    admins = await db.get_admins()
    await message.reply_text(
        f"<b>📊 Bot Status</b>\n\n"
        f"⏱ Uptime: <b>{h}h {m}m {s}s</b>\n"
        f"👥 Users: <b>{users}</b>\n"
        f"📦 Posts: <b>{posts}</b>\n"
        f"⭐️ Active VIP: <b>{prems}</b>\n"
        f"🚫 Banned: <b>{bans}</b>\n"
        f"📢 ForceSub channels: <b>{len(fsubs)}</b>\n"
        f"👑 Admins: <b>{len(admins)}</b>"
    )


# ---------- SEARCH ----------
def _search_text(query: str, page: int, total_pages: int, total: int) -> str:
    return (
        f"🔍 <b>Search: {query}</b>\n"
        f"Page {page + 1}/{total_pages} — <b>{total}</b> release(s) found\n\n"
        "Tap a button to open the post:"
    )


def _search_kb(results: list, page: int, total_pages: int) -> InlineKeyboardMarkup:
    rows = []
    for p in results[_PAGE_SIZE * page: _PAGE_SIZE * (page + 1)]:
        title = p.get("title") or "Release"
        sub = p.get("season") or ""
        ep = p.get("ep") or ""
        ep_label = ""
        if sub and ep:
            ep_label = f" · {sub}E{ep}" if ep.isdigit() else f" · {sub} {ep}"
        elif ep:
            ep_label = f" · {ep}"
        elif sub:
            ep_label = f" · {sub}"
        rows.append([InlineKeyboardButton(f"🎬 {title}{ep_label}", callback_data=f"sr:get:{p['code']}")])
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton("« Back", callback_data="sr:page:back"))
    if page < total_pages - 1:
        nav.append(InlineKeyboardButton("Next »", callback_data="sr:page:next"))
    if nav:
        rows.append(nav)
    return InlineKeyboardMarkup(rows)


def _search_pages(results: list) -> tuple[int, int]:
    return max(1, (len(results) + _PAGE_SIZE - 1) // _PAGE_SIZE), len(results)


@Client.on_message(filters.command("search") & filters.private)
@db_guard
async def search_cmd(client: Client, message: Message):
    user_id = message.from_user.id
    if await db.is_banned(user_id):
        return
    now = time.time()
    if now - _SEARCH_COOLDOWN.get(user_id, 0) < 3:
        await message.reply_text("⏳ <b>Slow down.</b> Please wait a moment before searching again.")
        return
    _SEARCH_COOLDOWN[user_id] = now

    if len(message.command) < 2:
        await message.reply_text("Usage: <code>/search Donghua Name</code>")
        return
    query = message.text.split(None, 1)[1].strip()
    results = await db.search_posts(query, limit=40)
    if not results:
        await message.reply_text(f"No posts found for <b>{query}</b>.")
        return
    _SEARCH_STATE[user_id] = {"query": query, "page": 0, "results": results}
    total_pages, total = _search_pages(results)
    await message.reply_text(_search_text(query, 0, total_pages, total), reply_markup=_search_kb(results, 0, total_pages))


@Client.on_callback_query(filters.regex(r"^sr:(get|page):(.+)$"))
@db_guard
async def _search_cb(client: Client, query: CallbackQuery):
    uid = query.from_user.id
    state = _SEARCH_STATE.get(uid)

    kind = query.matches[0].group(1)
    rest = query.matches[0].group(2)

    if kind == "page":
        if not state:
            await query.message.edit_text("Search state lost — please run <code>/search</code> again.", reply_markup=None)
            await query.answer()
            return
        total_pages = max(1, (len(state["results"]) + _PAGE_SIZE - 1) // _PAGE_SIZE)
        if rest == "next":
            state["page"] = min(total_pages - 1, state["page"] + 1)
        elif rest == "back":
            state["page"] = max(0, state["page"] - 1)
        page = state["page"]
        await query.message.edit_text(
            _search_text(state["query"], page, total_pages, len(state["results"])),
            reply_markup=_search_kb(state["results"], page, total_pages),
        )
        await query.answer()
        return

    # kind == "get"
    code = rest
    post = await db.get_post(code)
    if not post:
        await query.answer("Post not found.", show_alert=True)
        return
    await query.answer("📬 Delivering the post…")
    # Per-user delivery delay — prevents spamming on rapid clicks.
    # Pass the real user explicitly: the message the button lives on is a bot-posted one.
    await deliver_post(client, query.message, post, check_delay=True, user=query.from_user)


# ---------- PROFILE ----------
@Client.on_message(filters.command(["profile", "myplan"]) & filters.private)
@db_guard
async def profile_cmd(_, message: Message):
    user = message.from_user
    owner = user.id == config.OWNER_ID
    prem = await db.get_premium(user.id)
    role = "Owner" if owner else "User"
    if prem:
        rem = max(0, prem["expires_at"] - int(time.time()))
        status = f"VIP Active ({format_duration(rem)} left)"
    elif owner:
        status = "Owner — direct access"
    else:
        status = "Free User"
    await message.reply_text(
        f"<b>Your Profile</b>\n\n"
        f"<b>ID:</b> <code>{user.id}</code>\n"
        f"<b>Name:</b> {user.mention}\n"
        f"<b>Role:</b> {role}\n"
        f"<b>Plan:</b> {status}",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("View VIP Plans", callback_data="show_plan")]]),
    )


# ---------- STATS ----------
@Client.on_message(filters.command("stats") & filters.private)
@db_guard
async def stats_cmd(_, message: Message):
    is_owner = message.from_user.id == config.OWNER_ID
    uptime = int(time.time() - _START_TIME)
    h, rem = divmod(uptime, 3600)
    m, s = divmod(rem, 60)
    if not is_owner:
        await message.reply_text(f"<b>📊 Bot Statistics</b>\n\n<b>Status:</b> ✅ Online\n<b>Uptime:</b> {h}h {m}m {s}s")
        return
    users = await db.count_users()
    posts = await db.count_posts()
    prems = len(await db.list_premium())
    pics = await db.list_pics(100)
    verify_total = (await db.get_verify_count()).get("total", 0)
    files = 0
    cursor = db.posts.find({}, {"msg_ids": 1})
    async for p in cursor:
        files += len(p.get("msg_ids") or [])
    mini = await db.mini_app_stats()
    await message.reply_text(
        f"<b>📊 Bot Statistics</b>\n\n"
        f"⏱ <b>Uptime:</b> {h}h {m}m {s}s\n"
        f"👥 <b>Users:</b> {users}\n"
        f"📦 <b>Posts:</b> {posts}\n"
        f"🗂 <b>Files in storage:</b> {files}\n"
        f"🖼 <b>Saved posters:</b> {len(pics)}\n"
        f"⭐️ <b>Active VIPs:</b> {prems}\n"
        f"✅ <b>Total verifications:</b> {verify_total}\n"
        f"📱 <b>Mini App:</b> {mini['views']} views • {mini['conversions']} ad conversions"
    )


# ---------- REQUEST ----------
@Client.on_message(filters.command("request") & filters.private)
async def request_cmd(client: Client, message: Message):
    if len(message.command) < 2:
        await message.reply_text("Usage: <code>/request Donghua / Anime Name</code>")
        return
    req_text = message.text.split(None, 1)[1].strip()
    try:
        await client.send_message(
            config.LOG_CHANNEL_ID,
            f"<b>New Request</b>\nFrom: {message.from_user.mention} (<code>{message.from_user.id}</code>)\n\n{req_text}",
        )
    except Exception:
        pass
    await message.reply_text("Your request has been sent to the admin!")
