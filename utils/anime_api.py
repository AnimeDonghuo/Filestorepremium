from typing import Optional
import aiohttp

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
    """Search by name only (no season required) using AniList GraphQL, fallback to Jikan."""
    info = await _fetch_anilist(name)
    if info:
        return info
    return await _fetch_jikan(name)


async def _fetch_anilist(name: str) -> Optional[dict]:
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
            async with session.post(
                ANILIST_URL,
                json={"query": ANILIST_QUERY, "variables": {"search": name}},
            ) as resp:
                if resp.status != 200:
                    return None
                data = await resp.json()
        media = (data.get("data") or {}).get("Media")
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
        return {
            "anilist_id": media.get("id"),
            "mal_id": media.get("idMal"),
            "title": title,
            "synonyms": synonyms,
            "episodes": media.get("episodes") or "?",
            "status": (media.get("status") or "Unknown").replace("_", " ").title(),
            "score": media.get("averageScore"),
            "genres": media.get("genres") or [],
            "cover": (media.get("coverImage") or {}).get("extraLarge")
            or (media.get("coverImage") or {}).get("large")
            or "",
            "seasons": seasons,
        }
    except Exception:
        return None


async def _fetch_jikan(name: str) -> Optional[dict]:
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
            async with session.get(
                "https://api.jikan.moe/v4/anime",
                params={"q": name, "limit": 1},
            ) as resp:
                if resp.status != 200:
                    return None
                data = await resp.json()
        items = data.get("data") or []
        if not items:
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
            "seasons": [
                {
                    "title": title,
                    "episodes": m.get("episodes") or "?",
                    "status": m.get("status") or "Unknown",
                }
            ],
        }
    except Exception:
        return None


def _clean_synopsis(text: str, limit: int = 240) -> str:
    import re
    clean = re.sub(r"<[^>]+>", "", text or "")
    clean = re.sub(r"\s+", " ", clean).strip()
    if len(clean) > limit:
        clean = clean[:limit].rsplit(" ", 1)[0] + "..."
    return clean


def format_auto_post(
    info: dict,
    fallback_title: str,
    powered_by: str = "",
    season: str = "",
    episode: str = "",
) -> str:
    title = info.get("title") or fallback_title
    status = info.get("status") or "Unknown"
    score = info.get("score")
    genres = ", ".join(info.get("genres", [])[:5]) or "Donghua"
    lines = [f"<b>🎬 {title}</b>"]

    if season or episode:
        parts = []
        if season:
            parts.append(f"<b>{season}</b>")
        if episode:
            parts.append(f"<b>Ep {episode}</b>")
        lines.append(f"<b>📺 {' | '.join(parts)}</b>")

    lines.append(f"<b>📊 Status:</b> {status}")
    if score:
        lines.append(f"<b>⭐ Rating:</b> {score}/100")
    lines.append(f"<b>🎭 Genres:</b> {genres}")
    synopsis = _clean_synopsis(info.get("synopsis", ""))
    if synopsis:
        lines.append(f"\n<b>📖 Synopsis:</b> <i>{synopsis}</i>")
    if powered_by:
        lines.append(f"\n<b>⚡ Powered by:</b> {powered_by}")
    return "\n".join(lines)
