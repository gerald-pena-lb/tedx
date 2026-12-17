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

# ---- Podcasts (PodMatch, through a browser: there is no API) ----
PODMATCH_EMAIL = _env("PODMATCH_EMAIL")
PODMATCH_PASSWORD = _env("PODMATCH_PASSWORD")
# If some clients have their own PodMatch logins, JSON: {"Jane Doe": {"email": "...", "password": "..."}}
PODMATCH_LOGINS: dict = json.loads(_env("PODMATCH_LOGINS", "{}") or "{}")
PODMATCH_HOME_URL = _env("PODMATCH_HOME_URL", "https://podmatch.com/member/dashboard")
PODMATCH_LOGIN_URL = _env("PODMATCH_LOGIN_URL", "https://podmatch.com/signin")
# Sender domains that mark an email as coming from PodMatch (invitations and matches by email).
PODMATCH_SENDER_DOMAINS = _list("PODMATCH_SENDER_DOMAINS", "podmatch.com")
MAX_ENDORSEMENTS_PER_DAY = int(_env("MAX_ENDORSEMENTS_PER_DAY", "25"))

# ---- Client coordinator (Ally): gets every opportunity handed over ----
COORDINATOR_NAME = _env("COORDINATOR_NAME", "Ally")
COORDINATOR_TELEGRAM = _env("COORDINATOR_TELEGRAM")      # @username, tagged on handoffs
COORDINATOR_EMAIL = _env("COORDINATOR_EMAIL", "maria.martin@leadersbrands.ae")  # CC when handing a host over

# ---- Google Sheets logging (optional): service account with edit access to the sheets ----
GOOGLE_SERVICE_ACCOUNT_JSON = _env("GOOGLE_SERVICE_ACCOUNT_JSON")
TEDX_SHEET_ID = _env("TEDX_SHEET_ID")                    # Marketing Campaign Universal Tracker (Google Sheet, not .xlsx)
TEDX_SHEET_TAB = _env("TEDX_SHEET_TAB", "TEDx")
PODCAST_REPORT_SHEET_ID = _env("PODCAST_REPORT_SHEET_ID")
PODCAST_REPORT_TAB = _env("PODCAST_REPORT_TAB", "Invitations")

# ---- Schedule ----
TIMEZONE = _env("TIMEZONE", "Asia/Manila")
MORNING_SCAN_TIME = _env("MORNING_SCAN_TIME", "08:00")     # HH:MM in TIMEZONE
TEDX_PAGES_TO_SCAN = int(_env("TEDX_PAGES_TO_SCAN", "50"))  # ted.com listing pages (about 50 events each)
MORNING_PICKS_PER_CLIENT = int(_env("MORNING_PICKS_PER_CLIENT", "5"))
# Follow-ups only go out when research runs dry (SOP), and never sooner than this after the last email.
FOLLOWUP_AFTER_DAYS = int(_env("FOLLOWUP_AFTER_DAYS", "14"))
WEEKLY_DIGEST_DAY = int(_env("WEEKLY_DIGEST_DAY", "0"))   # 0 = Monday
TEDX_DEFAULT_MIN_DAYS = int(_env("TEDX_DEFAULT_MIN_DAYS", "120"))  # SOP: start 4 to 5 months out
TEDX_DEFAULT_MONTHS = int(_env("TEDX_DEFAULT_MONTHS", "14"))
TEDX_DEFAULT_COUNTRIES = _list("TEDX_DEFAULT_COUNTRIES", "United States")

DATA_DIR = Path(_env("DATA_DIR", "./data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)
ARCHIVE_DIR = DATA_DIR / "archive"
ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)


def validate() -> None:
    missing = [n for n in ("TELEGRAM_BOT_TOKEN", "ANTHROPIC_API_KEY") if not _env(n)]
    if missing:
        raise RuntimeError("Missing required settings: " + ", ".join(missing))


def setup_mode() -> bool:
    """No owner/team chat ids yet: the bot only answers /chatid so you can find them."""
    return not (OWNER_ID and TEAM_CHAT_ID)


def email_ready() -> bool:
    return bool(EMAIL_ADDRESS and EMAIL_PASSWORD)
