import os
import secrets
from dotenv import load_dotenv

load_dotenv()

TG_BOT_TOKEN = os.environ.get("TG_BOT_TOKEN", "")
APP_ID = int(os.environ.get("APP_ID", "0"))
API_HASH = os.environ.get("API_HASH", "")
OWNER_ID = int(os.environ.get("OWNER_ID", "0"))

DB_URI = os.environ.get("DB_URI", "")
DB_NAME = os.environ.get("DB_NAME", "filestorepremium")

CHANNEL_ID = int(os.environ.get("CHANNEL_ID", "0"))
LOG_CHANNEL_ID = int(os.environ.get("LOG_CHANNEL_ID", "0")) or OWNER_ID

PORT = int(os.environ.get("PORT", "8080"))

# Public base URL used for verification shortener/ads links. Must point to the
# reachable public domain of the deployed bot (e.g. https://yourapp.koyeb.app).
# Falls back to the platform-provided public URL, then a local placeholder.
def _public_base_url() -> str:
    explicit = os.environ.get("BASE_URL", "").strip()
    if explicit:
        return explicit.rstrip("/")
    for var in ("RENDER_EXTERNAL_URL", "KOYEB_PUBLIC_URL", "FLYWY_URL", "APP_URL", "PUBLIC_URL"):
        val = os.environ.get(var, "").strip()
        if val:
            return val.rstrip("/")
    return f"http://0.0.0.0:{PORT}"

BASE_URL = _public_base_url()
SECRET_KEY = os.environ.get("SECRET_KEY", "") or secrets.token_hex(32)

# Mini App (Telegram Web App) served by the web server — opens the catalogue UI.
MINI_APP_URL = os.environ.get("MINI_APP_URL", "").strip() or f"{BASE_URL}/app"

# Optional bearer token for the /api/post endpoint (external site integration).
# When set, requests must send:  Authorization: Bearer <API_POST_TOKEN>
API_POST_TOKEN = os.environ.get("API_POST_TOKEN", "").strip()

WORKERS = int(os.environ.get("WORKERS", "4"))
MIN_SHORTENER_SECONDS = int(os.environ.get("MIN_SHORTENER_SECONDS", "10"))
FREE_AFTER_HOURS = float(os.environ.get("FREE_AFTER_HOURS", "3"))
RELOCK_AFTER_DAYS = float(os.environ.get("RELOCK_AFTER_DAYS", "20"))

# Default messages
DEFAULT_START_MSG = (
    "<b>Hello {mention}!</b>\n\n"
    "I am a permanent file store bot. Click a link from our channel to get your files."
)
DEFAULT_FSUB_MSG = (
    "<b>🔒 Please join our channel(s) first</b>\n\n"
    "You must join all required channels below to access this file."
)
DEFAULT_ABOUT_MSG = (
    "<b>About This Bot</b>\n\n"
    "• Fast & permanent file sharing\n"
    "• Auto-post Donghua/Anime info\n"
    "• VIP & verification support"
)
DEFAULT_PLAN_MSG = (
    "<b>⭐️ VIP Premium Subscription Plans</b>\n\n"
    "Choose a plan below to unlock unlimited access without ads or verification:\n\n"
    "<b>📦 Available Plans:</b>\n"
    "• <b>1 Month</b>: 50 ⭐️ Stars / ₹50 (UPI)\n"
    "• <b>3 Months</b>: 125 ⭐️ Stars / ₹125 (UPI)\n"
    "• <b>6 Months</b>: 250 ⭐️ Stars / ₹250 (UPI)\n"
    "• <b>1 Year</b>: 500 ⭐️ Stars / ₹500 (UPI)\n\n"
    "<b>✨ Premium Benefits:</b>\n"
    "✅ Instant direct file downloads\n"
    "✅ Zero ads & zero shortlink verification\n"
    "✅ Early access to newly uploaded episodes\n\n"
    "<b>💳 Payment Methods:</b>\n"
    "• <b>UPI</b> (Scan QR)\n"
    "• <b>TG Stars</b> (Send Stars to our channel or via bot Stars invoice)\n\n"
    "After paying, tap <b>Send Payment Screenshot</b>.\n"
    "<i>Note: Verification is manual and may take a little time.</i>"
)
