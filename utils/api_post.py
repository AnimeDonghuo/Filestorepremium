"""Auto-post API — downloads a file from a URL, uploads it to the primary DB channel
and registers it as a downloadable post with name/season/episode/quality.

Used by the web /api/post endpoint (the Mini App / external site hook).
"""
import os
import tempfile
import time

import aiohttp

import config
from database import db
from utils.helpers import (
    extract_title_name, extract_season_episode, extract_quality, slugify,
)
from utils.anime_api import fetch_anime_info, format_auto_post

MAX_BYTES = 500 * 1024 * 1024  # 500 MB cap

_EXT_BY_MIME = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "video/mp4": ".mp4",
    "video/webm": ".webm",
    "video/mkv": ".mkv",
    "video/avi": ".avi",
    "video/mov": ".mov",
    "audio/mpeg": ".mp3",
    "audio/mp4": ".m4a",
    "audio/wav": ".wav",
    "application/pdf": ".pdf",
    "application/zip": ".zip",
    "application/x-rar-compressed": ".rar",
}
_VIDEO_EXT = {".mp4", ".webm", ".mkv", ".avi", ".mov", ".wmv", ".flv"}
_IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"}


def _safe_name(url: str) -> str:
    path = url.split("?")[0]
    return os.path.basename(path) or "api_post.bin"


async def create_and_link(client, job: dict) -> dict:
    url = (job.get("url") or "").strip()
    if not url.startswith(("http://", "https://")):
        return {"status": "error", "error": "valid http(s) url is required"}

    title = (job.get("title") or "").strip()
    season = (job.get("season") or "").strip()
    ep = (job.get("ep") or "").strip()
    quality = (job.get("quality") or "").strip()
    caption = (job.get("caption") or "").strip()
    force_type = (job.get("type") or "").strip().lower()  # video|photo|document|pdf

    username = getattr(client.me, "username", None) or "bot"
    db_ch = await db.get_primary_db_channel()
    if not db_ch:
        return {"status": "error", "error": "no primary DB channel configured"}

    # --- download the file first (fails fast with a clean error) ---
    tmp_path = None
    try:
        tmp_path = None
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=120)) as session:
            async with session.get(url, headers={"User-Agent": "FileStorePremium/api"}) as resp:
                if resp.status != 200:
                    return {"status": "error", "error": f"URL returned HTTP {resp.status}"}
                content_type = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                ext = _EXT_BY_MIME.get(content_type)
                if not ext:
                    m_ext = os.path.splitext(_safe_name(url))[1].lower()
                    ext = m_ext or ".bin"
                tmp = tempfile.NamedTemporaryFile(suffix=ext, delete=False)
                tmp_path = tmp.name
                size = 0
                async for chunk in resp.content.iter_chunked(65536):
                    tmp.write(chunk)
                    size += len(chunk)
                    if size > MAX_BYTES:
                        tmp.close()
                        os.unlink(tmp_path)
                        return {"status": "error", "error": "file too large (max 500 MB)"}
                tmp.close()
        if size == 0:
            os.unlink(tmp_path)
            return {"status": "error", "error": "downloaded file is empty"}
    except Exception as e:
        try:
            if tmp_path and os.path.exists(tmp_path):
                os.unlink(tmp_path)
        finally:
            pass
        return {"status": "error", "error": f"download failed: {e}"}

    # --- media type classification ---
    base = _safe_name(url)
    raw_name = title or base
    s = season or ""
    e = ep or ""
    if not s and not e:
        s_found, e_found = extract_season_episode(raw_name)
        s = s_found or ""
        e = e_found or ""
    quality = quality or extract_quality(raw_name)

    suffix = os.path.splitext(tmp_path)[1].lower()
    if force_type == "video" or suffix in _VIDEO_EXT:
        kind = "video"
    elif force_type == "image" or suffix in _IMAGE_EXT or content_type.startswith("image/"):
        kind = "photo"
    elif force_type == "document" or suffix in (".pdf", ".doc", ".docx", ".txt", ".zip", ".rar") or content_type.startswith("application/"):
        kind = "document"
    else:
        kind = "photo" if suffix in _IMAGE_EXT else ("video" if suffix in _VIDEO_EXT else "document")

    # --- upload to the primary DB channel ---
    try:
        cap = caption or raw_name
        if kind == "video":
            copied = await client.send_video(db_ch, tmp_path, caption=cap, supports_streaming=True)
        elif kind == "photo":
            copied = await client.send_photo(db_ch, tmp_path, caption=cap)
        else:
            copied = await client.send_document(db_ch, tmp_path, caption=cap, file_name=base)
    except Exception as e:
        try:
            os.unlink(tmp_path)
        except Exception:
            pass
        return {"status": "error", "error": f"upload to DB channel failed: {e}"}
    finally:
        try:
            if tmp_path and os.path.exists(tmp_path):
                os.unlink(tmp_path)
        except Exception:
            pass

    # --- build the post payload (same shape as the auto-post flow) ---
    base_name = extract_title_name(raw_name)
    info = await fetch_anime_info(base_name)
    latest_season = info.get("latest_season") if info else ""
    if info:
        title_final = info["title"]
        slug = slugify(title_final)
        cover = info.get("cover", "")
        synopsis_caption = format_auto_post(
            info, base_name,
            powered_by=f"@{username}",
            season=s, episode=e, quality=quality,
        )
        post_id = info.get("anilist_id")
        mal_id = info.get("mal_id")
    else:
        title_final = title or base_name or "API Post"
        slug = slugify(title_final)
        cover = ""
        post_id = None
        mal_id = None
        post_caption = f"<b>{title_final}</b>"
        if s:
            post_caption += f"\n🏷 {s}"
        if e:
            post_caption += f" · Ep {e}"
        if quality:
            post_caption += f" · {quality}"
        synopsis_caption = post_caption

    caption_used = synopsis_caption or ""
    if caption and not info:
        caption_used = caption

    # Season metadata: explicit job season wins; else latest season from the API.
    season_meta = s or latest_season
    if season_meta.startswith("Season "):
        season_meta = f"S{int(season_meta.split()[-1])}"

    payload = {
        "db_channel_id": db_ch,
        "msg_ids": [copied.id],
        "title": title_final,
        "title_slug": slug,
        "post_caption": caption_used,
        "post_photo": cover,
        "aliases": [slug],
        "anilist_id": post_id,
        "mal_id": mal_id,
        "season": season_meta,
        "ep": e,
        "quality": quality,
        "latest_season": latest_season,
        "episodes": info.get("episodes") if info else None,
    }
    code = await db.save_post(payload)
    link = f"https://t.me/{username}?start={code}"

    # let the owner know (best-effort)
    try:
        await client.send_message(
            config.LOG_CHANNEL_ID,
            f"<b>API Post created</b>\n\n<b>Title:</b> {payload['title']}\n"
            f"<b>Season/Ep:</b> {season_meta or '-'} · {e or '-'}\n"
            f"<b>Quality:</b> {quality or '-'}\n\nLink: <code>{link}</code>",
        )
    except Exception:
        pass

    return {
        "status": "ok",
        "code": code,
        "link": link,
        "title": payload["title"],
        "season": season_meta,
        "ep": e,
        "quality": quality,
        "latest_season": latest_season,
        "file_type": kind,
        "url": url,
        "msg_id": copied.id,
    }
