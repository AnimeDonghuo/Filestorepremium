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
BASE_URL = os.environ.get("BASE_URL", f"http://0.0.0.0:{PORT}").rstrip("/")
SECRET_KEY = os.environ.get("SECRET_KEY", "") or secrets.token_hex(32)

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
    "<b>💎 VIP Premium Plans</b>\n\n"
    "• <b>7 Days</b> — ₹49\n"
    "• <b>30 Days</b> — ₹149\n"
    "• <b>90 Days</b> — ₹399\n\n"
    "Scan the UPI QR below to pay, then tap <b>Send Payment Screenshot</b>.\n"
    "<i>Note: Manual verification may take a little time.</i>"
)
