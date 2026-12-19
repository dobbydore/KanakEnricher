from __future__ import annotations
import os
from pathlib import Path
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")

def _path(value: str, default: str) -> Path:
    p = Path(os.getenv(value, default))
    return p if p.is_absolute() else ROOT / p

DATABASE_PATH = _path("DATABASE_PATH", "data/kanak_enricher.sqlite3")
MEDIA_DIR = _path("MEDIA_DIR", "data/media")
TELEGRAM_SESSION = _path("TELEGRAM_SESSION", "data/telegram/kanak_user")
SHOPIFY_STORE = os.getenv("SHOPIFY_STORE", "").strip().replace("https://", "").replace("http://", "").strip("/")
SHOPIFY_ADMIN_TOKEN = os.getenv("SHOPIFY_ADMIN_TOKEN", "").strip()
SHOPIFY_API_VERSION = os.getenv("SHOPIFY_API_VERSION", "2026-07").strip()
TELEGRAM_API_ID = os.getenv("TELEGRAM_API_ID", "").strip()
TELEGRAM_API_HASH = os.getenv("TELEGRAM_API_HASH", "").strip()
TELEGRAM_GROUP = os.getenv("TELEGRAM_GROUP", "").strip()
TELEGRAM_SCAN_LIMIT = int(os.getenv("TELEGRAM_SCAN_LIMIT", "0") or 0)
SHOPIFY_WRITE_ENABLED = os.getenv("SHOPIFY_WRITE_ENABLED", "false").strip().lower() in {"1", "true", "yes", "on"}
MAX_UPLOAD_MB = int(os.getenv("MAX_UPLOAD_MB", "50") or 50)
FLASK_SECRET_KEY = os.getenv("FLASK_SECRET_KEY", "local-kanak-enricher-change-me")
HOST = os.getenv("HOST", "127.0.0.1").strip()
PORT = int(os.getenv("PORT", "5055") or 5055)

for directory in (DATABASE_PATH.parent, MEDIA_DIR, TELEGRAM_SESSION.parent):
    directory.mkdir(parents=True, exist_ok=True)

def telegram_session_file() -> Path:
    """Path Telethon actually uses: it appends '.session' only if absent.
    with_suffix would wrongly replace a dotted name like 'tg.v2'."""
    path = Path(str(TELEGRAM_SESSION))
    return path if path.name.endswith(".session") else path.with_name(path.name + ".session")
