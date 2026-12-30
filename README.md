# Filestore Premium Bot

A lightweight Telegram File Store Bot built from scratch for **Koyeb / Render free tier** combining features from `CodeXBotz/File-Sharing-Bot` and `Codeflix-Bots/FileStore` (all branches) plus custom Donghua auto-posting and monetization.

## Key Features
- **File Store & Auto-Post**: `/genlink`, `/batch`, `/nbatch`, `/vipbatch`, `/custom_batch`, and direct file forwarding automatically search **AniList GraphQL** (with **Jikan/MAL** fallback) by **name only** and build formatted posts with seasons, episodes, rating, genres, and download button.
- **Donghua Pre-Pic Cache & Multi-Aliases**: Stores Telegram `file_id` (zero disk usage) indexed by `anilist_id`, normalized `slug`, and `aliases` (auto-saves API synonyms). If no pic exists, the bot prompts you once and remembers it for all future episodes.
  - `/setpic`, `/getpic`, `/delpic`, `/listpics`, `/addalias`, `/aliases`, `/delalias`
- **Smart Time Window**: `0–5h` locked behind verification (shows countdown) → `5h–1d` free access → `1d+` automatically re-locked.
- **3-Option Verification Menu** (each toggleable in `/settings`):
  1. **Shortener Verification** with IP + `User-Agent` + minimum solve time anti-bypass protection.
  2. **Watch Ads (2 Ads)** hosted directly by the built-in `aiohttp` server.
  3. **Show Plan (UPI QR)** with dynamic Approve buttons auto-parsed from your `/setplan` text, congratulation DM on approve, and optional reason/warning on reject.
- **VIP Gating**: `/vipbatch` creates VIP-only releases (no free window, no ads/shortener — only VIP plan holders can watch). The top quality of a release is VIP-only (top two — `1440p` + `2160p` — when `4K` is in the quality list). VIP-gated qualities are never unlocked by ads/shortener.
- **Premium Redeem Codes**: `/genpre <duration> [count] [max_uses]` and `/redeem <code>` (1 use per user per code).
- **24h VIP Expiry Reminder** DM loop (free-tier friendly, runs every 30 min).
- **Multi-ForceSub & Request Mode**, **Multi-Admin**, **Multi-DB Channels**, **Ban/Unban**, **Broadcast** (`/broadcast`, `/pbroadcast`, `/dbroadcast`), **Auto-Delete**, **Protect Content**, `/search` (returns posts directly), and `/backup`.

## Deploy on Koyeb / Render (Free Tier)
1. Create a free MongoDB Atlas cluster and copy your `DB_URI`.
   **Important:** In Atlas → Network Access, whitelist the hosting platform — for free tiers use `0.0.0.0/0` (or add the platform's specific IP ranges). Without this, every command will fail with `ServerSelectionTimeoutError`.
2. Set the environment variables from `.env.example` (especially `TG_BOT_TOKEN`, `APP_ID`, `API_HASH`, `OWNER_ID`, `DB_URI`, `CHANNEL_ID`, `BASE_URL`).
   `BASE_URL` must be the **public** HTTPS address of the deployed app (e.g. `https://yourapp.koyeb.app`) — the shortener/ads verification buttons are built from it. On Render/Koyeb it is picked up automatically from `RENDER_EXTERNAL_URL` / `KOYEB_PUBLIC_URL` when unset.
3. Deploy using the included `Dockerfile` (Koyeb) or `render.yaml` (Render). Health check runs on `GET /` at `0.0.0.0:$PORT`.
