"""All settings come from environment variables, so the same code runs locally and in a container."""
import os
from pathlib import Path

try:  # load a local .env if python-dotenv is installed; real env vars win
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parent.parent / ".env", override=False)
except ImportError:
    pass


def _bool(name: str, default: bool) -> bool:
    return os.getenv(name, str(default)).strip().lower() in {"1", "true", "yes", "on"}


DATA_DIR = Path(os.getenv("REEL2LLM_DATA_DIR", Path(__file__).resolve().parent.parent / "data"))
JOB_TTL_MINUTES = int(os.getenv("JOB_TTL_MINUTES", "60"))          # results are deleted after this
MAX_UPLOAD_MB = int(os.getenv("MAX_UPLOAD_MB", "150"))
MAX_DURATION_SEC = int(os.getenv("MAX_DURATION_SEC", "300"))        # short-form video only
WORKERS = int(os.getenv("PIPELINE_WORKERS", "2"))

WHISPER_MODEL = os.getenv("WHISPER_MODEL", "base")                  # tiny / base / small / medium
WHISPER_BEAM = int(os.getenv("WHISPER_BEAM", "2"))  # 2 = same lines as 5 but ~40% faster; 1 can skip lines
MAX_FRAMES = int(os.getenv("MAX_FRAMES", "9"))
SCENE_THRESHOLD = float(os.getenv("SCENE_THRESHOLD", "0.27"))
OCR_ENABLED = _bool("OCR_ENABLED", True)

# Downloading: browser cookies only make sense on your own machine.
ALLOW_BROWSER_COOKIES = _bool("ALLOW_BROWSER_COOKIES", True)
YTDLP_COOKIES_FILE = os.getenv("YTDLP_COOKIES_FILE")                # Netscape cookies.txt for hosted use

# Ask Claude
CLAUDE_MODEL = os.getenv("CLAUDE_MODEL", "claude-opus-5-5")
ALLOW_USER_API_KEYS = _bool("ALLOW_USER_API_KEYS", True)            # visitors may bring their own key
ASK_RATE_PER_HOUR = int(os.getenv("ASK_RATE_PER_HOUR", "20"))       # per IP, when the server key is used

# Usage stats (/stats). Without STATS_TOKEN the page only opens from this computer.
STATS_TOKEN = os.getenv("STATS_TOKEN", "")
GOATCOUNTER_CODE = os.getenv("GOATCOUNTER_CODE", "")                # e.g. "reel2llm" for reel2llm.goatcounter.com
