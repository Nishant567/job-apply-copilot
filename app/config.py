"""Configuration constants and defaults for Job Apply Copilot."""

from pathlib import Path
import os

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("COPILOT_DATA_DIR") or (BASE_DIR / "data"))
RESUMES_DIR = DATA_DIR / "resumes"
BROWSER_PROFILE_DIR = DATA_DIR / "browser_profile"
DB_PATH = DATA_DIR / "copilot.db"
WEB_DIR = BASE_DIR / "web"

DEFAULT_HOST = os.environ.get("HOST") or ("0.0.0.0" if os.environ.get("PORT") else "127.0.0.1")
DEFAULT_PORT = int(os.environ.get("PORT") or 8765)

DEFAULT_GMAIL_DAILY_LIMIT = 10
DEFAULT_NAUKRI_DAILY_LIMIT = 10
DEFAULT_LINKEDIN_DAILY_LIMIT = 7
DEFAULT_MIN_NAUKRI_MATCH = 60

PLATFORM_DAILY_LIMITS: dict[str, int] = {
    "naukri": 10,
    "nexthire": 8,
    "hirist": 8,
    "apna": 8,
    "glassdoor": 6,
    "indeed": 8,
    "shine": 8,
    "workindia": 8,
    "instahyre": 8,
    "cutshort": 8,
    "foundit": 8,
    "timesjobs": 8,
    "uplers": 8,
    "snaphunt": 8,
    "wellfound": 6,
    "weekday": 6,
    "naukrigulf": 6,
    "gulftalent": 6,
    "jobrapido": 8,
    "weworkremotely": 6,
    "welcometothejungle": 6,
    "ycombinator": 6,
    "himalayas": 6,
    # Public job feeds with employer-hosted application links.
    "remotive": 8,
    "remoteok": 8,
    "arbeitnow": 8,
}

# Human-like delay ranges (seconds)
EMAIL_DELAY_RANGE = (35.0, 85.0)
NAUKRI_DELAY_RANGE = (4.0, 9.0)
LINKEDIN_DELAY_RANGE = (45.0, 110.0)


def ensure_directories() -> None:
    """Create required runtime data directories if they do not exist."""
    for folder in (DATA_DIR, RESUMES_DIR, BROWSER_PROFILE_DIR):
        folder.mkdir(parents=True, exist_ok=True)
