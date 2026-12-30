"""Shared quality-button keyboard for a post.

Everywhere a post is presented (the bot chat bubble after /genlink & /batch,
the channel post, inline results) the SAME rules apply:

- one 🎬 button per recorded quality, two per row, ascending — each button links
  straight to the bot's start link with the quality pre-selected
  (``?start=<code>-<quality>``), so one tap opens the bot and shows the post
  there, delivering only the files of that quality;
- always a Download / Watch button linking to the bot's plain start link
  (full post) — so one tap opens the bot and shows the post there with all files.
  The complete release is reserved for VIP plan holders: when any quality of
  the post is VIP-gated the button is labelled as VIP-only;
- the owner row (Post to All Channels / Share Inline) sits below, only in the
  bot chat (extra_owner_row) — those are owner actions, kept as callbacks.
"""
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton

from utils.helpers import quality_sort_key, vip_gated_qualities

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
            row.append(InlineKeyboardButton(f"🎬 {q}", url=f"{link}-{q}"))
            if len(row) == 2:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
    # The bot-link button — always present, so one tap opens the bot and
    # shows the full post there. When any quality of the post is VIP-gated,
    # the complete release is VIP-only — the button says so.
    label = "⬇️ Download / Watch"
    if qs and vip_gated_qualities(qs):
        label = "⬇️ Download / Watch — VIP 🔒"
    rows.append([InlineKeyboardButton(label, url=link)])
    if extra_owner_row:
        rows.append([
            InlineKeyboardButton("Post to All Channels", callback_data=f"post_all:{code}"),
            InlineKeyboardButton("Share Inline", switch_inline_query=code),
        ])
    return InlineKeyboardMarkup(rows)
