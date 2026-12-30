import re
import time
import hmac
import hashlib
import secrets
from typing import Optional
import aiohttp
import config


def parse_db_link(text: str):
    """Parse a message arg (link or bare number) into (channel_id | None, msg_id | None).

    channel_id is returned in Telegram's internal form (-100xxxxxxxxxxxx) only for
    private-channel links (t.me/c/<id>/<msg>). Public-username links can't be
    resolved offline — they return None for channel_id.
    """
    raw = (text or "").strip()
    if not raw:
        return None, None
    # t.me/c/<id>/<msg> — private channel link (raw or inside a markdown link)
    m = re.search(r"t\.me/c/(\d{3,16})/(\d+)", raw)
    if m:
        return int(f"-100{m.group(1)}"), int(m.group(2))
    # t.me/<username>/<msg>
    m = re.search(r"t\.me/(?:[A-Za-z0-9_]{4,64})/(\d+)", raw)
    if m:
        return None, int(m.group(1))
    # t.me/c/<id> — bare channel id in c/ form
    m = re.search(r"t\.me/c/(\d{3,16})(?:/|$)", raw)
    if m:
        return int(f"-100{m.group(1)}"), None
    # A bare channel id (-1001234567890 or 1001234567890)
    if re.fullmatch(r"-?100\d{9,13}", raw):
        return int(raw), None
    # A bare number — message id
    if raw.isdigit():
        return None, int(raw)
    return None, None


def parse_channel_id(text: str):
    """Parse a channel reference (link or id) into an internal channel id or None."""
    raw = (text or "").strip()
    if not raw:
        return None
    m = re.search(r"t\.me/c/(\d{3,16})", raw)
    if m:
        return int(f"-100{m.group(1)}")
    if re.fullmatch(r"-?100\d{9,13}", raw):
        return int(raw)
    if re.fullmatch(r"\d{10,16}", raw):
        return int(f"-100{raw}")
    return None


def slugify(text: str) -> str:
    text = text.lower().strip()
    text = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "_", text)
    return text.strip("_")


def extract_season_episode(raw: str) -> tuple[str, str]:
    """Extract season (e.g. 'S2') and episode/range (e.g. '24', '6-20', or 'Complete Season')."""
    s = re.sub(r"\.[a-z0-9]{2,4}$", "", raw.strip(), flags=re.I)
    season = ""
    ep = ""

    ms = re.search(r"(?:season\s*|s)(\d{1,2})(?:\s*e(\d{1,4})(?![\d\-–~]))?", s, re.I)
    if ms:
        season = f"S{int(ms.group(1))}"
        if ms.group(2):
            ep = str(int(ms.group(2)))

    # Range like 'ep 1 to 5', '1-15', 'EP 06–20', '1~5'
    mr = re.search(r"\b(?:ep(?:isode)?\s*|e)?(\d{1,4})\s*(?:[-–~]|to)\s*(\d{1,4})\b", s, re.I)
    if mr and int(mr.group(2)) > int(mr.group(1)):
        ep = f"{int(mr.group(1))}-{int(mr.group(2))}"
    if not ep:
        # 'S02E01-12' / 'S02E1 to 12' style (prefix blocks the \b above)
        mr2 = re.search(r"S\d{1,2}\s*E(\d{1,4})\s*(?:[-–~]|to)\s*(\d{1,4})", s, re.I)
        if mr2 and int(mr2.group(2)) > int(mr2.group(1)):
            ep = f"{int(mr2.group(1))}-{int(mr2.group(2))}"
    if not ep:
        me = re.search(r"\b(?:ep(?:isode)?\s*|e)(\d{1,4})\b", s, re.I)
        if me:
            ep = str(int(me.group(1)))
        if not ep:
            # Bare "30(206)" shape — the season-based ep and the total from
            # S1 are both written in the Episode line; capture the season-ep
            # here (the total is extracted by extract_ep_total).
            m_bare = re.search(r"\b(\d{1,3})\s*\(\s*\d{1,4}\s*\)", s)
            if m_bare:
                ep = str(int(m_bare.group(1)))
        if not ep and season:
            ep = f"{season} Complete"
    return season, ep


def extract_ep_total(raw: str) -> str:
    """Total episode number (from S1) in a parenthesised group, e.g. 'S5 Ep 30 (206)' -> '206'."""
    s = (raw or "").strip()
    # Explicit episode marker + parens: 'Ep 30 (206)', 'E30 (206)', 'S5E30 (206)'
    # The (?<![a-zA-Z]) lookbehind keeps the 'e' in title words ("Movie (206)") from matching.
    m = re.search(r"(?<![a-zA-Z])(?:ep(?:isode)?|e)\s*\d{1,4}\s*\(\s*(\d{1,4})\s*\)", s, re.I)
    if m:
        return m.group(1)
    # Bare "30(206)" shape — first number is the season-ep, parens are the total.
    # Cap the first group at 3 digits so a 4-digit year ("2024 (206)") can't match.
    m = re.search(r"\b(\d{1,3})\s*\(\s*(\d{1,4})\s*\)", s)
    if m:
        return m.group(2)
    return ""


def extract_quality(raw: str) -> str:
    """Return the first quality token like '720p' or '720p-eng' (lowercased).

    Accepts '360p', '480p', '720p', '1080p', '2160p' / '4k' / 'uhd', with an
    optional '-eng' / '-dual' / '-hindi' / '-sub' suffix.
    """
    m = re.search(r"(?:^|[\s._\-\[\(])(2160p|1440p|2k|qhd|4k|uhd|1080p|720p|480p|360p)(?:\s*[-_]\s*(eng|dual|hindi|sub))?(?:\b|$)", raw or "", re.I)
    if not m:
        return ""
    token = m.group(1).lower()
    token = {"4k": "2160p", "uhd": "2160p", "2k": "1440p", "qhd": "1440p"}.get(token, token)
    suffix = (m.group(2) or "").lower()
    return f"{token}-{suffix}" if suffix else token


def quality_sort_key(q: str) -> int:
    """Numerical sort key so qualities auto-sort ascending (360p < 480p < 720p < 1080p < 2160p)."""
    q = (q or "").strip().lower()
    m = re.match(r"(2160p|1440p|2k|qhd|4k|uhd|1080p|720p|480p|360p)", q)
    if not m:
        return 9999
    token = m.group(1)
    if token in ("4k", "uhd"):
        return 2160
    if token in ("2k", "qhd"):
        return 1440
    m2 = re.match(r"(\d+)p", token)
    return int(m2.group(1)) if m2 else 9999


def quality_from_height(height: int | None) -> str:
    """Best-effort quality from an actual (non-downloaded) file height."""
    try:
        h = int(height or 0)
    except Exception:
        return ""
    if h >= 2000:
        return "2160p"
    if h >= 1300:
        return "1440p"
    if h >= 1000:
        return "1080p"
    if h >= 700:
        return "720p"
    if h >= 410:
        return "480p"
    if h >= 330:
        return "360p"
    return ""


def extract_title_name(raw: str) -> str:
    """Strip episode, season, resolution, codecs, and release group tags to get base name."""
    s = re.sub(r"\.[a-z0-9]{2,4}$", "", raw.strip(), flags=re.I)
    s = re.sub(r"\[[^\]]*\]|\([^)]*\)", " ", s)
    s = re.sub(r"[._]+", " ", s)
    # Remove season/episode indicators and everything after
    s = re.sub(
        r"\b(season\s*\d+|s\d{1,2}(\s*e\d{1,4})?|ep(?:isode)?\s*\d{1,4}|e\d{2,4}|\d{3,4}p|hevc|x26[45]|web-?dl|bluray|dual|hindi|sub|dub|eng)\b.*",
        "",
        s,
        flags=re.I,
    )
    # Trailing standalone episode number
    s = re.sub(r"\s*[-–]\s*\d{1,4}\s*$", "", s)
    s = re.sub(r"\s+\d{1,4}\s*$", "", s)
    s = re.sub(r"\s+", " ", s).strip(" -–|:")
    return s or raw.strip()


async def notify_log_channel(client, text: str):
    """Best-effort audit log to the bot's log channel (config.LOG_CHANNEL_ID).

    Used to record settings changes so the owner can see/remember what was set.
    Never raises — a missing/invalid log channel must not break the action.
    """
    try:
        await client.send_message(config.LOG_CHANNEL_ID, text)
    except Exception:
        pass


def md_urls(text: str) -> list[str]:
    """Extract all URLs from markdown links and bare URLs (deduped, order kept)."""
    urls = re.findall(r"\[[^\]]*\]\((https?://[^)\s]+)\)", text)
    # Remove markdown links before scanning for bare URLs so they aren't double-counted
    bare = re.sub(r"\[[^\]]*\]\((https?://[^)\s]+)\)", " ", text)
    urls += re.findall(r"https?://[^\s<>\"'))]+", bare)
    seen, out = set(), []
    for u in urls:
        u = u.rstrip(".,;")
        if u not in seen:
            seen.add(u)
            out.append(u)
    return out


def parse_duration(text: str) -> Optional[int]:
    """Parse durations like '1d', '7d', '30d', '100d', '12h', '30m', '1y' into seconds."""
    m = re.fullmatch(r"\s*(\d+)\s*([smhdwy]|sec|min|hr|hour|day|week|month|year)s?\s*", text.lower())
    if not m:
        return None
    val = int(m.group(1))
    unit = m.group(2)[0]
    mult = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 7 * 86400, "y": 365 * 86400}.get(unit)
    if text.lower().strip().endswith("month") or text.lower().strip().endswith("months"):
        mult = 30 * 86400
    return val * mult if mult else None


def format_duration(seconds: int) -> str:
    seconds = max(0, int(seconds))
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    parts = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    if minutes:
        parts.append(f"{minutes}m")
    if not parts:
        parts.append(f"{secs}s")
    return " ".join(parts)


def parse_plan_durations(plan_msg: str) -> list[dict]:
    """
    Auto-extract plan durations from owner's plan message text so Approve buttons
    always match whatever plans the owner sets (e.g. '1 Day', '7 Days', '30d', '1 Year').
    """
    found = []
    seen = set()
    pattern = re.compile(
        r"\b(\d+)\s*(day|days|d|week|weeks|w|month|months|year|years|y|hour|hours|h)\b",
        re.I,
    )
    for m in pattern.finditer(plan_msg):
        num = int(m.group(1))
        raw_u = m.group(2).lower()
        if raw_u.startswith("d"):
            sec = num * 86400
            label = f"{num}d"
        elif raw_u.startswith("w"):
            sec = num * 7 * 86400
            label = f"{num}w"
        elif raw_u.startswith("mo"):
            sec = num * 30 * 86400
            label = f"{num}mo"
        elif raw_u.startswith("y"):
            sec = num * 365 * 86400
            label = f"{num}y"
        elif raw_u.startswith("h"):
            sec = num * 3600
            label = f"{num}h"
        else:
            continue
        if sec not in seen and sec > 0:
            seen.add(sec)
            found.append({"label": label, "seconds": sec})
    return found[:6]


def parse_plan_details(plan_msg: str) -> list[dict]:
    """Extract durations AND prices from a plan message.

    Returns [{label: '1d', seconds: 86400, price: 14.0|None}, ...].
    Price is the closest ₹ amount to the duration mention (within ~200 chars),
    or None when not stated.
    """
    found = []
    seen = set()
    dur_pattern = re.compile(
        r"\b(\d+)\s*(day|days|d|week|weeks|w|month|months|year|years|y|hour|hours|h)\b",
        re.I,
    )
    prices = [(m.start(), float(m.group(1))) for m in re.finditer(r"(?:₹|rs\.?|inr|rupees)\s*(\d+(?:\.\d{1,2})?)", plan_msg, re.I)]

    def nearest_price(pos: int):
        after = [(abs(p_pos - pos), p_val) for p_pos, p_val in prices if p_pos > pos]
        if after:
            return min(after)[1]
        before = [(abs(p_pos - pos), p_val) for p_pos, p_val in prices if p_pos <= pos]
        if before:
            return min(before)[1]
        return None

    for m in dur_pattern.finditer(plan_msg):
        num = int(m.group(1))
        raw_u = m.group(2).lower()
        if raw_u.startswith("d"):
            sec = num * 86400; label = f"{num}d"
        elif raw_u.startswith("w"):
            sec = num * 7 * 86400; label = f"{num}w"
        elif raw_u.startswith("mo"):
            sec = num * 30 * 86400; label = f"{num}mo"
        elif raw_u.startswith("y"):
            sec = num * 365 * 86400; label = f"{num}y"
        elif raw_u.startswith("h"):
            sec = num * 3600; label = f"{num}h"
        else:
            continue
        if sec in seen or sec <= 0:
            continue
        seen.add(sec)
        found.append({"label": label, "seconds": sec, "price": nearest_price(m.start())})
    return found[:6]


def sign_token(user_id: int, post_code: str, mode: str) -> str:
    nonce = secrets.token_hex(6)
    raw = f"{user_id}:{post_code}:{mode}:{nonce}"
    sig = hmac.new(config.SECRET_KEY.encode(), raw.encode(), hashlib.sha256).hexdigest()[:12]
    return f"{nonce}_{sig}"


def vip_gated_qualities(qualities: list[str] | set[str] | None) -> list[str]:
    """Top qualities of a post that are reserved for VIP plan holders.

    Qualities are normalized and sorted ascending (360p < 480p < … < 2160p).
    When the top quality is 2160p (4K) the top two (1440p + 2160p) are
    VIP-only; otherwise only the single top quality is VIP-only (e.g. a
    480p–1080p post gates only 1080p).
    """
    norm: list[str] = []
    for q in (qualities or []):
        t = (q or "").strip().lower()
        if not t:
            continue
        t = t.split("-")[0]
        t = {"4k": "2160p", "uhd": "2160p", "2k": "1440p", "qhd": "1440p"}.get(t, t)
        norm.append(t)
    qs = sorted(set(norm), key=quality_sort_key)
    if not qs:
        return []
    if quality_sort_key(qs[-1]) >= 2160:
        return qs[-2:] if len(qs) >= 2 else qs[-1:]
    return [qs[-1]]


def check_access_window(uploaded_at: int, free_after_hours: float = 5.0, relock_after_days: float = 1.0) -> tuple[str, int]:
    """
    Returns (state, remaining_seconds_until_free):
      - 'locked_new': 0 to free_after_hours (verification required, shows countdown)
      - 'free': free_after_hours to relock_after_days (free for everyone)
      - 'locked_old': after relock_after_days (re-locked behind verification)
    """
    now = int(time.time())
    age = max(0, now - uploaded_at)
    free_at = int(free_after_hours * 3600)
    relock_at = int(relock_after_days * 86400)
    if age < free_at:
        return "locked_new", free_at - age
    if age < relock_at:
        return "free", 0
    return "locked_old", 0


async def shorten_url(api_domain: str, api_key: str, target_url: str) -> Optional[str]:
    """Call standard link shortener API (ShrinkMe/GPLinks/Droplink/etc.)."""
    domain = api_domain.strip().removeprefix("https://").removeprefix("http://").strip("/")
    if not domain or not api_key:
        return None
    endpoint = f"https://{domain}/api"
    params = {"api": api_key, "url": target_url}
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
            async with session.get(endpoint, params=params) as resp:
                data = await resp.json(content_type=None)
                if isinstance(data, dict):
                    return data.get("shortenedUrl") or data.get("short_url") or data.get("url")
    except Exception:
        return None
    return None
