from __future__ import annotations
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any
from .config import DATABASE_PATH

SCHEMA = """
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS catalog_items (
  handle TEXT PRIMARY KEY,
  title TEXT NOT NULL DEFAULT '',
  sku TEXT NOT NULL DEFAULT '',
  sku_norm TEXT NOT NULL DEFAULT '',
  product_type TEXT NOT NULL DEFAULT '',
  price TEXT NOT NULL DEFAULT '',
  carat TEXT NOT NULL DEFAULT '',
  shape TEXT NOT NULL DEFAULT '',
  body_html TEXT NOT NULL DEFAULT '',
  seo_title TEXT NOT NULL DEFAULT '',
  seo_description TEXT NOT NULL DEFAULT '',
  tags TEXT NOT NULL DEFAULT '',
  raw_json TEXT NOT NULL DEFAULT '{}',
  imported_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_catalog_sku_norm ON catalog_items(sku_norm);
CREATE TABLE IF NOT EXISTS shopify_products (
  product_id TEXT PRIMARY KEY,
  handle TEXT NOT NULL DEFAULT '',
  title TEXT NOT NULL DEFAULT '',
  description_html TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT '',
  tags_json TEXT NOT NULL DEFAULT '[]',
  variants_json TEXT NOT NULL DEFAULT '[]',
  media_json TEXT NOT NULL DEFAULT '[]',
  raw_json TEXT NOT NULL DEFAULT '{}',
  synced_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_shopify_handle ON shopify_products(handle);
CREATE TABLE IF NOT EXISTS telegram_media (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  chat_key TEXT NOT NULL,
  message_id INTEGER NOT NULL,
  grouped_id TEXT NOT NULL DEFAULT '',
  caption TEXT NOT NULL DEFAULT '',
  file_path TEXT NOT NULL DEFAULT '',
  filename TEXT NOT NULL DEFAULT '',
  mime_type TEXT NOT NULL DEFAULT '',
  media_type TEXT NOT NULL DEFAULT '',
  sha256 TEXT NOT NULL DEFAULT '',
  message_date TEXT NOT NULL DEFAULT '',
  sku_norm TEXT NOT NULL DEFAULT '',
  sku_match_count INTEGER NOT NULL DEFAULT 0,
  source_link TEXT NOT NULL DEFAULT '',
  scan_status TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  UNIQUE(chat_key, message_id)
);
CREATE INDEX IF NOT EXISTS ix_telegram_sku_norm ON telegram_media(sku_norm);
CREATE TABLE IF NOT EXISTS uploaded_media (
  product_id TEXT NOT NULL,
  sha256 TEXT NOT NULL,
  media_id TEXT NOT NULL DEFAULT '',
  uploaded_at TEXT NOT NULL,
  PRIMARY KEY(product_id, sha256)
);
CREATE TABLE IF NOT EXISTS operations_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  created_at TEXT NOT NULL,
  level TEXT NOT NULL,
  action TEXT NOT NULL,
  message TEXT NOT NULL,
  context_json TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS settings (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
"""

def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")

@contextmanager
def connect():
    DATABASE_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DATABASE_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=30000")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

def init_db() -> None:
    with connect() as conn:
        conn.executescript(SCHEMA)

def log(action: str, message: str, level: str = "INFO", context: dict[str, Any] | None = None) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO operations_log(created_at,level,action,message,context_json) VALUES(?,?,?,?,?)",
            (now_iso(), level, action, message, json.dumps(context or {}, ensure_ascii=False)),
        )

def get_setting(key: str, default: str = "") -> str:
    with connect() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default

def set_setting(key: str, value: str) -> None:
    with connect() as conn:
        conn.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))
