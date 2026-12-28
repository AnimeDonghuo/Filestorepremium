"""Shared quality-button keyboard for a post.

Everywhere a post is presented (the bot chat bubble after /genlink & /batch,
the channel post, inline results, search-result posts) the SAME rules apply:
one button per recorded quality, two per row, ascending, 🎬 prefix.
"""
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton

from utils.helpers import quality_sort_key

_NORM = {"4k": "2160p", "uhd": "2160p", "2k": "1440p", "qhd": "1440p"}


def post_kb(code: str, qualities: list[str], link: str, extra_owner_row: bool = False) -> InlineKeyboardMarkup:
    qs = sorted(
        set(_NORM.get((q or "").strip().lower(), (q or "").strip().lower()) for q in (qualities or []) if q),
        key=quality_sort_key,
    )
    rows = []
    if qs:
        row = []
        for q in qs:
            row.append(InlineKeyboardButton(f"🎬 {q}", callback_data=f"qs:{code}:{q}"))
            if len(row) == 2:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
    else:
        # Nothing known about the qualities — fall back to one big watch/download link.
        rows.append([InlineKeyboardButton("⬇️ Download / Watch", url=link)])
    if extra_owner_row:
        rows.append([
            InlineKeyboardButton("Post to All Channels", callback_data=f"post_all:{code}"),
            InlineKeyboardButton("Share Inline", switch_inline_query=code),
        ])
    return InlineKeyboardMarkup(rows)
