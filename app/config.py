import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
# anthropic | openai. Blank = whichever key is set (Anthropic wins if both are).
PROVIDER = (os.getenv("LLM_PROVIDER", "").strip().lower()
            or ("openai" if OPENAI_API_KEY and not ANTHROPIC_API_KEY else "anthropic"))
_DEFAULTS = {"anthropic": ("claude-sonnet-5-5", "claude-haiku-5-5"), "openai": ("gpt-5", "gpt-5-mini")}
MODEL = os.getenv("MODEL") or _DEFAULTS[PROVIDER][0]            # reasoning, tool use
MODEL_FAST = os.getenv("MODEL_FAST") or _DEFAULTS[PROVIDER][1]  # bulk reading of scans / PDFs; set = MODEL if quality drops
DRY_RUN = not (OPENAI_API_KEY if PROVIDER == "openai" else ANTHROPIC_API_KEY)  # app still runs end to end without a key

DATA_DIR = Path(os.getenv("DATA_DIR", ROOT / "data"))
DB_PATH = Path(os.getenv("DB_PATH", ROOT / "app.db"))
BRIEF_PATH = ROOT / "docs" / "BRIEF.md"
PROMPT_PATH = ROOT / "app" / "prompts" / "system.md"

# Optional remote data source: a zip of everything, or a JSON file listing.
DATA_ARCHIVE_URL = os.getenv("DATA_ARCHIVE_URL", "")
DATA_API_TOKEN = os.getenv("DATA_API_TOKEN", "")
DATA_AUTH_HEADER = os.getenv("DATA_AUTH_HEADER", "Authorization")
DATA_AUTH_PREFIX = os.getenv("DATA_AUTH_PREFIX", "Bearer ")

WATCH_SECONDS = int(os.getenv("WATCH_SECONDS", "0"))  # 0 = off; e.g. 120 polls every 2 min
AUTO_RUN_ON_DROP = os.getenv("AUTO_RUN_ON_DROP", "false").lower() == "true"
DROP_AGENT_ROLE = os.getenv("DROP_AGENT_ROLE", "general")

MAX_AGENT_STEPS = int(os.getenv("MAX_AGENT_STEPS", "15"))
DAILY_TOKEN_CAP = int(os.getenv("DAILY_TOKEN_CAP", "3000000"))

# Outgoing mail for approved actions. Unset = actions are logged, not sent.
SMTP_HOST = os.getenv("SMTP_HOST", "")
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
SMTP_USER = os.getenv("SMTP_USER", "")
SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "")
SMTP_FROM = os.getenv("SMTP_FROM", SMTP_USER)
