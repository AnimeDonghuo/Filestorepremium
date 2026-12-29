import logging
import re
from typing import Optional
import aiohttp

log = logging.getLogger(__name__)

ANILIST_URL = "https://graphql.anilist.co"
ANILIST_QUERY = """
query ($search: String) {
  Media(search: $search, type: ANIME) {
    id
    idMal
    title { romaji english native }
    synonyms
    episodes
    status
    averageScore
    genres
    description(asHtml: false)
    coverImage { extraLarge large }
    relations {
      edges {
        relationType
        node {
          id
          type
          format
          title { romaji english }
          episodes
          status
        }
      }
    }
  }
}
"""


async def fetch_anime_info(name: str) -> Optional[dict]:
    """Search by name only (no season required) using AniList GraphQL, fallback to Jikan.

    Three cases:
      - AniList has a usable entry (with a cover) -> return it.
      - AniList has an entry but no cover image (common for donghua) ->
        fill the missing cover/enrichment from Jikan (MyAnimeList mirror).
      - AniList missed or failed -> Jikan is the only source.
    """
    info = await _fetch_anilist(name)
    if info and info.get("cover"):
        return info
    jikan = await _fetch_jikan(name)
    if not info:
        # AniList failed entirely — Jikan is the only source.
        return jikan
    if jikan:
        # AniList had a usable entry but no cover — enrich from Jikan.
        if not info.get("cover") and jikan.get("cover"):
            info["cover"] = jikan["cover"]
        for k in ("score", "genres", "synopsis", "status", "episodes", "latest_season"):
            if not info.get(k) and jikan.get(k):
                info[k] = jikan[k]
        if not info.get("synonyms") and jikan.get("synonyms"):
            info["synonyms"] = jikan["synonyms"]
        # Prefer whichever source has a usable cover; otherwise keep AniList's.
        if info.get("cover"):
            return info
        return jikan if jikan.get("cover") else info
    # Both sources failed/empty — hand back whatever AniList gave (a caption
    # with no cover still posts faster than a dead-end).
    return info


async def _fetch_anilist(name: str) -> Optional[dict]:
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
            async with session.post(
                ANILIST_URL,
                json={"query": ANILIST_QUERY, "variables": {"search": name}},
            ) as resp:
                if resp.status != 200:
                    log.warning("AniList HTTP %s for %r", resp.status, name)
                    return None
                data = await resp.json()
        if data.get("errors"):
            log.warning("AniList errors for %r: %s", name, data["errors"])
        media = (data.get("data") or {}).get("Media")
        if not media:
            log.info("AniList returned no media for %r", name)
            return None
        # AniList occasionally returns a list of matches for loose searches.
        if isinstance(media, list):
            media = media[0] if media else None
            if not media:
                return None
        title_obj = media.get("title") or {}
        title = title_obj.get("english") or title_obj.get("romaji") or name
        synonyms = list(
            {
                t
                for t in [
                    title_obj.get("english"),
                    title_obj.get("romaji"),
                    title_obj.get("native"),
                    *(media.get("synonyms") or []),
                ]
                if t
            }
        )
        seasons = [
            {
                "title": title,
                "episodes": media.get("episodes") or "?",
                "status": (media.get("status") or "").replace("_", " ").title(),
            }
        ]
        for edge in (media.get("relations") or {}).get("edges") or []:
            rel = edge.get("relationType", "")
            node = edge.get("node") or {}
            if rel in ("SEQUEL", "PREQUEL") and node.get("type") == "ANIME":
                nt = (node.get("title") or {}).get("english") or (node.get("title") or {}).get("romaji") or "Related"
                seasons.append({
                    "title": nt,
                    "episodes": node.get("episodes") or "?",
                    "status": (node.get("status") or "").replace("_", " ").title(),
                })
        latest_season = _latest_season(title, seasons)
        return {
            "anilist_id": media.get("id"),
            "mal_id": media.get("idMal"),
            "title": title,
            "synonyms": synonyms,
            "episodes": media.get("episodes") or "?",
            "status": (media.get("status") or "Unknown").replace("_", " ").title(),
            "score": media.get("averageScore"),
            "genres": media.get("genres") or [],
            "synopsis": media.get("description") or "",
            "cover": (media.get("coverImage") or {}).get("extraLarge")
            or (media.get("coverImage") or {}).get("large")
            or "",
            "seasons": seasons,
            "latest_season": latest_season,
        }
    except Exception as e:
        log.warning("anilist fetch failed for %r: %s", name, e)
        return None


async def _fetch_jikan(name: str) -> Optional[dict]:
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
            async with session.get(
                "https://api.jikan.moe/v4/anime",
                params={"q": name, "limit": 1},
                headers={"User-Agent": "FileStorePremium/api"},
            ) as resp:
                if resp.status != 200:
                    log.warning("Jikan HTTP %s for %r", resp.status, name)
                    return None
                data = await resp.json()
        items = data.get("data") or []
        if not items:
            log.info("Jikan returned no items for %r", name)
            return None
        m = items[0]
        title = m.get("title_english") or m.get("title") or name
        synonyms = list(
            {
                t
                for t in [
                    m.get("title_english"),
                    m.get("title"),
                    m.get("title_japanese"),
                    *(m.get("title_synonyms") or []),
                ]
                if t
            }
        )
        seasons = [
            {
                "title": title,
                "episodes": m.get("episodes") or "?",
                "status": m.get("status") or "Unknown",
            }
        ]
        return {
            "anilist_id": None,
            "mal_id": m.get("mal_id"),
            "title": title,
            "synonyms": synonyms,
            "episodes": m.get("episodes") or "?",
            "status": m.get("status") or "Unknown",
            "score": int(m["score"] * 10) if m.get("score") else None,
            "genres": [g["name"] for g in (m.get("genres") or [])],
            "synopsis": (m.get("synopsis") or "").strip(),
            "cover": (((m.get("images") or {}).get("jpg") or {}).get("large_image_url")) or "",
            "seasons": seasons,
            "latest_season": _latest_season(title, seasons),
        }
    except Exception as e:
        log.warning("jikan fetch failed for %r: %s", name, e)
        return None


def _latest_season(title: str, seasons: list[dict] | None = None) -> str:
    """Return the latest known season for the anime, e.g. 'Season 7'.

    Looks at the base title first, then every related season in the list.
    Returns '' when no numeric season can be found.
    """
    latest = 0
    sources = [title] + [(s or {}).get("title", "") for s in (seasons or [])]
    for src in sources:
        for m in re.finditer(r"(?:season\s*|s)(\d{1,2})(?:\s*(?:e|episode)\s*\d{1,4})?(?![\d\-–~])", src or "", re.I):
            try:
                n = int(m.group(1))
                if 1 <= n <= 50:
                    latest = max(latest, n)
            except Exception:
                pass
    if not latest:
        return ""
    return f"Season {latest}"


def latest_season_short(latest_label: str) -> str:
    """'Season 7' -> 'S7' (keeps '' as '')."""
    m = re.search(r"(\d+)", latest_label or "")
    return f"S{int(m.group(1))}" if m else ""


def _clean_synopsis(text: str, limit: int = 240) -> str:
    import re
    clean = re.sub(r"<[^>]+>", "", text or "")
    clean = re.sub(r"\s+", " ", clean).strip()
    if len(clean) > limit:
        clean = clean[:limit].rsplit(" ", 1)[0] + "..."
    return clean


def format_minimal_post(
    title: str,
    season: str = "",
    episode: str = "",
    quality: str = "",
    powered_by: str = "",
    audio: str = "Chinese | Eng Sub",
    ep_total: str = "",
) -> str:
    """Same layout as format_auto_post — used when the API returns no info.

    Shows the usual info block (Title, Audio, Season, Quality, Episode,
    Genres, Powered By) with whatever metadata the filename/caller provides.
    Both season-based ep and the total from S1 are written in the Episode
    line, e.g. "Episode ≂ 30 (206)".
    """
    sep = "━" * 20
    ep_str = episode or ""
    if ep_total and ep_str and ep_total != ep_str:
        ep_str = f"{ep_str} ({ep_total})"
    lines = [
        f"🎬 <b>{title}</b>",
        sep,
        f"🍿 <b>Audio</b> ≂ {audio}",
    ]
    if season:
        lines.append(f"📺 <b>Season</b> ≂ {season}")
    if quality:
        lines.append(f"🎞️ <b>Quality</b> ≂ {quality}")
    if ep_str:
        lines.append(f"📆 <b>Episode</b> ≂ {ep_str}")
    lines.append(f"🏷️ <b>Genres</b> ≂ #Donghua")
    lines.append(sep)
    if powered_by:
        lines.append(f"🔗 <b>Powered By</b> {powered_by}")
    return "\n".join(lines)


def format_auto_post(
    info: dict,
    fallback_title: str,
    powered_by: str = "",
    season: str = "",
    episode: str = "",
    quality: str = "",
    audio: str = "Chinese | Eng Sub",
    ep_total: str = "",
) -> str:
    """Build the poster info block (title, season, quality, episode, synopsis).

    ``ep_total`` is the total episode number counted from S1 (e.g. '206') —
    when the file carries both numbers (e.g. "S5 Ep 30 (206)") they are both
    written in the Episode line.

    Season/episode resolution:
      - Season from the filename (e.g. 'S3') wins when present.
      - Otherwise fall back to the latest known season from the API ('Season 7').
      - When the file has no specific episode but the anime is multi-season,
        the poster shows the season (never a bare episode count).
    Episode from the filename (e.g. '6-20') is shown when known.
    """
    title = info.get("title") or fallback_title
    score = info.get("score")
    rating_str = f"{score / 10:.1f} / 10" if score else "N/A"

    latest_label = info.get("latest_season") or ""   # 'Season 7' / ''
    file_season = season or ""                       # 'S3' / ''
    season_shown = file_season or latest_label       # what we display
    ep_str = episode or ""
    # Both numbers — the season-based ep and the total from S1 — are written
    # in the Episode line: "Episode ≂ 30 (206)".
    if ep_total and ep_str and ep_total != ep_str:
        ep_str = f"{ep_str} ({ep_total})"

    genres_list = info.get("genres") or ["Donghua"]
    genres_tags = " ".join(f"#{g.replace(' ', '')}" for g in genres_list[:5])
    if "#Donghua" not in genres_tags:
        genres_tags += " #Donghua"
    sep = "━" * 20

    lines = [
        f"🎬 <b>{title}</b>",
        sep,
        f"🍿 <b>Audio</b> ≂ {audio}",
    ]
    if season_shown:
        lines.append(f"📺 <b>Season</b> ≂ {season_shown}")
    lines.append(f"⭐️ <b>Rating</b> ≂ {rating_str}")
    if quality:
        lines.append(f"🎞️ <b>Quality</b> ≂ {quality}")
    if ep_str:
        lines.append(f"📆 <b>Episode</b> ≂ {ep_str}")
    elif season_shown and file_season:
        lines.append(f"📆 <b>Episode</b> ≂ {file_season} Complete")
    elif not season_shown:
        # No season at all: the episode count is the best we have.
        lines.append(f"📆 <b>Episodes</b> ≂ {info.get('episodes') or '?'}")
    # else: multi-season anime with no file metadata — the Season line above
    # is the source of truth; never show a misleading bare episode count.
    lines.append(f"🏷️ <b>Genres</b> ≂ {genres_tags}")
    lines.append(sep)
    synopsis = _clean_synopsis(info.get("synopsis", ""), limit=380)
    if synopsis:
        lines.append(f"▸ <b>Synopsis</b> ≂\n<blockquote expandable>{synopsis}</blockquote>")
    if powered_by:
        lines.append(f"🔗 <b>Powered By</b> {powered_by}")
    return "\n".join(ln for ln in lines if ln)

