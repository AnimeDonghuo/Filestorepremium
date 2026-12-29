"""Auto-post API — downloads a file from a URL, uploads it to the primary DB channel
and registers it as a downloadable post with name/season/episode/quality.

Used by the web /api/post endpoint (the Mini App / external site hook).
"""
import logging
import os
import tempfile
import time

import aiohttp

log = logging.getLogger(__name__)

import config
from database import db
from utils.helpers import (
    extract_title_name, extract_season_episode, extract_quality, slugify, parse_channel_id,
)
from utils.anime_api import fetch_anime_info, format_auto_post, format_minimal_post

MAX_BYTES = 500 * 1024 * 1024  # 500 MB cap

_EXT_BY_MIME = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "image/bmp": ".bmp",
    "video/mp4": ".mp4",
    "video/webm": ".webm",
    "video/mkv": ".mkv",
    "video/avi": ".avi",
    "video/mov": ".mov",
    "video/x-ms-wmv": ".wmv",
    "video/3gpp": ".3gp",
    "application/mp4": ".mp4",
    "audio/mpeg": ".mp3",
    "audio/mp4": ".m4a",
    "audio/wav": ".wav",
    "audio/ogg": ".ogg",
    "audio/flac": ".flac",
    "application/pdf": ".pdf",
    "application/zip": ".zip",
    "application/x-rar-compressed": ".rar",
    "application/x-7z-compressed": ".7z",
    "application/x-zip-compressed": ".zip",
}
_VIDEO_EXT = {".mp4", ".webm", ".mkv", ".avi", ".mov", ".wmv", ".flv", ".3gp"}
_IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".svg"}

# Download links (/dl/…) frequently serve application/octet-stream — detect
# the real file type from the file's magic bytes instead of trusting headers.
def _sniff_ext(head: bytes) -> str:
    if head[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return ".gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return ".webp"
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return ".wav"
    if head[4:8] == b"ftyp":
        return ".mp4"
    if head[:4] == b"\x1a\x45\xdf\xa3":
        return ".mkv"
    if head[:4] == b"%PDF":
        return ".pdf"
    if head[:4] == b"PK\x03\x04" or head[:4] == b"PK\x05\x06":
        return ".zip"
    if head[:7] == b"Rar!\x1a\x07" or head[:4] == b"Rar!":
        return ".rar"
    if head[:3] == b"ID3" or head[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"):
        return ".mp3"
    if head[:4] == b"OggS":
        return ".ogg"
    if head[:4] == b"fLaC":
        return ".flac"
    return ""


# Realistic UA so file hosts / CDNs don't reject the download with 403s.
_DOWNLOAD_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
)


def _safe_name(url: str) -> str:
    path = url.split("?")[0]
    return os.path.basename(path) or "api_post.bin"


class _TooLarge(Exception):
    pass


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

    # Optional channel pin — the post must live in the DB channel the caller
    # asked for. A t.me link (or a raw -100… id) is resolved offline; an
    # unresolvable or unknown channel is rejected explicitly instead of
    # silently falling back to the primary one.
    channel = (job.get("channel") or job.get("db") or "").strip()
    if channel:
        known = await db.get_db_channels()
        known_ids = {c["channel_id"] for c in known}
        resolved = parse_channel_id(channel)
        if resolved and resolved in known_ids:
            db_ch = resolved
        else:
            return {"status": "error", "error": f"unknown DB channel: {channel}"}
    else:
        db_ch = await db.get_primary_db_channel()
    if not db_ch:
        return {"status": "error", "error": "no primary DB channel configured"}

    # --- download the file first (fails fast with a clean error) ---
    # Redirects are followed automatically; the final URL's path and the file
    # bytes speak louder than the original /dl/... wrapper URL (which often
    # serves application/octet-stream).
    tmp_path = None
    try:
        raw_path = None
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=180, sock_read=60),
            headers={"User-Agent": _DOWNLOAD_UA},
        ) as session:
            async with session.get(url, max_redirects=10) as resp:
                if resp.status != 200:
                    log.warning("api_post download HTTP %s for %s", resp.status, url)
                    return {"status": "error", "error": f"URL returned HTTP {resp.status}"}
                final_url = str(resp.url)
                content_type = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                raw_path = tempfile.NamedTemporaryFile(suffix=".bin", delete=False).name
                size = 0
                with open(raw_path, "wb") as f:
                    async for chunk in resp.content.iter_chunked(65536):
                        size += len(chunk)
                        if size > MAX_BYTES:
                            raise _TooLarge("file too large (max 500 MB)")
                        f.write(chunk)
        if size == 0:
            os.unlink(raw_path)
            log.warning("api_post download empty for %s", url)
            return {"status": "error", "error": "downloaded file is empty"}
        # Sniff magic bytes for the real extension; fall back to MIME, then
        # to the final URL path (e.g. a redirected download link).
        with open(raw_path, "rb") as f:
            head = f.read(1024)
        ext = _sniff_ext(head) or _EXT_BY_MIME.get(content_type)
        if not ext:
            m_ext = os.path.splitext(_safe_name(final_url))[1].lower()
            if m_ext in (".bin", ".dat"):
                m_ext = ""
            ext = m_ext or ".bin"
        tmp_path = raw_path[:-4] + ext if raw_path.endswith(".bin") else raw_path + ext
        os.rename(raw_path, tmp_path)
    except _TooLarge as e:
        try:
            if raw_path and os.path.exists(raw_path):
                os.unlink(raw_path)
        except Exception:
            pass
        log.warning("api_post download rejected for %s: %s", url, e)
        return {"status": "error", "error": str(e)}
    except Exception as e:
        try:
            if tmp_path and os.path.exists(tmp_path):
                os.unlink(tmp_path)
            elif raw_path and os.path.exists(raw_path):
                os.unlink(raw_path)
        except Exception:
            pass
        log.warning("api_post download failed for %s: %s", url, e)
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
        # Same info-block layout as the normal auto-post flow.
        synopsis_caption = format_minimal_post(
            title_final, s, e, quality, powered_by=f"@{username}",
        )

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
