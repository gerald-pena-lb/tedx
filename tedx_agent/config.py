"""All settings come from environment variables (see .env.example)."""
import json
import os
from pathlib import Path

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _list(name: str, default: str = "") -> list[str]:
    return [x.strip() for x in _env(name, default).split(",") if x.strip()]


# ---- Telegram ----
TELEGRAM_BOT_TOKEN = _env("TELEGRAM_BOT_TOKEN")
# Gerald's own Telegram user id (= his private chat id with the bot). Owner.
OWNER_ID = int(_env("TELEGRAM_OWNER_ID", "0") or 0)
# The team group chat (negative number). Morning finds, approvals and help requests go here.
TEAM_CHAT_ID = int(_env("TELEGRAM_TEAM_CHAT_ID", "0") or 0)

# ---- Claude ----
ANTHROPIC_API_KEY = _env("ANTHROPIC_API_KEY")
CLAUDE_MODEL = _env("CLAUDE_MODEL", "claude-sonnet-5-5")

# ---- Email (any provider; Google Workspace works with an app password) ----
EMAIL_ADDRESS = _env("EMAIL_ADDRESS", "operations@leadersbrands.ae")  # mailbox the agent sends from and reads
EMAIL_PASSWORD = _env("EMAIL_PASSWORD")          # app password
EMAIL_FROM_NAME = _env("EMAIL_FROM_NAME", "Leaders Brands Speaker Team")
IMAP_HOST = _env("IMAP_HOST", "imap.gmail.com")
IMAP_PORT = int(_env("IMAP_PORT", "993"))
SMTP_HOST = _env("SMTP_HOST", "smtp.gmail.com")
SMTP_PORT = int(_env("SMTP_PORT", "465"))
# Head of Operations. CC'd on EVERY email the agent sends. Enforced in code.
HEAD_OF_OPS_EMAIL = _env("HEAD_OF_OPS_EMAIL", "anette.liwanag@leadersbrands.ae")
HEAD_OF_OPS_NAME = _env("HEAD_OF_OPS_NAME", "Anette Liwanag")
EMAIL_SIGNATURE = _env("EMAIL_SIGNATURE", "Leaders Brands\nwww.leadersbrands.com").replace("\\n", "\n")
INBOX_POLL_MINUTES = int(_env("INBOX_POLL_MINUTES", "10"))

# ---- Podcasts ----
LISTENNOTES_API_KEY = _env("LISTENNOTES_API_KEY")
# PodMatch browser login per client, JSON: {"Client Name": {"email": "...", "password": "..."}}
PODMATCH_ACCOUNTS: dict = json.loads(_env("PODMATCH_ACCOUNTS", "{}") or "{}")
PODMATCH_LOGIN_URL = _env("PODMATCH_LOGIN_URL", "https://podmatch.com/signin")
PODMATCH_MATCHES_URL = _env("PODMATCH_MATCHES_URL", "https://podmatch.com/member/matches")
# Sender domains that mark an email as coming from PodMatch.
PODMATCH_SENDER_DOMAINS = _list("PODMATCH_SENDER_DOMAINS", "podmatch.com")

# ---- Schedule ----
TIMEZONE = _env("TIMEZONE", "Asia/Manila")
MORNING_SCAN_TIME = _env("MORNING_SCAN_TIME", "08:00")     # HH:MM in TIMEZONE
TEDX_PAGES_TO_SCAN = int(_env("TEDX_PAGES_TO_SCAN", "50"))  # ted.com listing pages (about 50 events each)
MORNING_PICKS_PER_CLIENT = int(_env("MORNING_PICKS_PER_CLIENT", "5"))
FOLLOWUP_AFTER_DAYS = int(_env("FOLLOWUP_AFTER_DAYS", "10"))

DATA_DIR = Path(_env("DATA_DIR", "./data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)
ARCHIVE_DIR = DATA_DIR / "archive"
ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)


def validate() -> None:
    missing = [n for n in ("TELEGRAM_BOT_TOKEN", "ANTHROPIC_API_KEY") if not _env(n)]
    if not OWNER_ID:
        missing.append("TELEGRAM_OWNER_ID")
    if not TEAM_CHAT_ID:
        missing.append("TELEGRAM_TEAM_CHAT_ID")
    if missing:
        raise RuntimeError("Missing required settings: " + ", ".join(missing))


def email_ready() -> bool:
    return bool(EMAIL_ADDRESS and EMAIL_PASSWORD)
