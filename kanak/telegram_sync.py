from __future__ import annotations

import asyncio
import hashlib
import logging
import mimetypes
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from telethon import TelegramClient
from telethon.errors import FloodWaitError

from .catalog import catalog_sku_index
from .config import (
    MEDIA_DIR, TELEGRAM_API_HASH, TELEGRAM_API_ID, TELEGRAM_GROUP, TELEGRAM_SCAN_LIMIT,
    TELEGRAM_SESSION, telegram_session_file,
)
from .db import connect, log, now_iso

# Telethon is very chatty on reconnects; keep it quiet (set after imports, not between them).
logging.getLogger("telethon.network.mtprotosender").setLevel(logging.ERROR)
logger = logging.getLogger(__name__)

# --- Tunables -----------------------------------------------------------------
IMAGE_TIMEOUT = 60        # seconds per image download attempt
VIDEO_TIMEOUT = 300       # videos are much larger; 60s is too short for them
DOWNLOAD_ATTEMPTS = 3
FLUSH_EVERY_GROUPS = 20   # write finished groups to the DB in batches
PROGRESS_EVERY = 100      # print progress every N scanned messages

_SKU_TOKEN = re.compile(r"(?<!\d)\d{3,15}(?!\d)")

_UPSERT_SQL = """
INSERT INTO telegram_media(
    chat_key, message_id, grouped_id, caption, file_path, filename, mime_type, media_type,
    sha256, message_date, sku_norm, sku_match_count, source_link, scan_status, created_at)
VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
ON CONFLICT(chat_key, message_id) DO UPDATE SET
    grouped_id=excluded.grouped_id, caption=excluded.caption, file_path=excluded.file_path,
    filename=excluded.filename, mime_type=excluded.mime_type, media_type=excluded.media_type,
    sha256=excluded.sha256, message_date=excluded.message_date, sku_norm=excluded.sku_norm,
    sku_match_count=excluded.sku_match_count, source_link=excluded.source_link,
    scan_status=excluded.scan_status
"""


# --- Data structures ----------------------------------------------------------
@dataclass
class MediaRecord:
    chat_key: str
    message_id: int
    grouped_id: str
    caption: str
    file_path: str
    filename: str
    mime_type: str
    media_type: str
    sha256: str
    message_date: str
    source_link: str
    scan_status: str = "downloaded"


@dataclass
class MediaGroup:
    """One album (or a single message). SKUs are collected across the whole album,
    because the caption usually sits on just one of its messages."""
    records: list[MediaRecord] = field(default_factory=list)
    skus: set[str] = field(default_factory=set)


@dataclass
class ScanStats:
    scanned: int = 0
    downloaded: int = 0
    skipped: int = 0
    inserted: int = 0
    failed: list[tuple[str, int]] = field(default_factory=list)  # (chat_key, message_id)


# --- Helpers ------------------------------------------------------------------
def _require_telegram() -> tuple[int, str]:
    if not TELEGRAM_API_ID or not TELEGRAM_API_HASH:
        raise RuntimeError("Set TELEGRAM_API_ID and TELEGRAM_API_HASH in .env first (from my.telegram.org/apps).")
    try:
        return int(TELEGRAM_API_ID), TELEGRAM_API_HASH
    except ValueError as exc:
        raise RuntimeError("TELEGRAM_API_ID must be a numeric ID.") from exc


def _session_file() -> Path:
    """Path of the session file Telethon actually uses (it appends '.session' if missing)."""
    return telegram_session_file()


def _parse_target(target: str) -> int | str:
    return int(target) if target.lstrip("-").isdigit() else target


def _is_media(message: Any) -> tuple[bool, str, str]:
    if getattr(message, "sticker", None):
        return False, "", ""
    if getattr(message, "photo", None):
        return True, "IMAGE", "image/jpeg"
    document = getattr(message, "document", None)
    if document:
        mime = getattr(document, "mime_type", "") or "application/octet-stream"
        if mime.startswith("video/"):
            return True, "VIDEO", mime
        if mime.startswith("image/"):
            return True, "IMAGE", mime
    return False, "", ""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _caption_skus(caption: str, sku_index: dict[str, list[dict[str, Any]]]) -> set[str]:
    """Numeric tokens in the caption that correspond to a SKU in the imported catalogue."""
    found: set[str] = set()
    for raw in _SKU_TOKEN.findall(caption or ""):
        digits = raw.lstrip("0") or "0"
        if digits in sku_index:
            found.add(digits)
    return found


def _resolve_sku(skus: set[str], sku_index: dict[str, list[dict[str, Any]]]) -> tuple[str, int]:
    if len(skus) == 1:
        sku = next(iter(skus))
        return sku, len(sku_index.get(sku, []))
    # Zero SKUs -> ("", 0). Several SKUs -> ambiguous, so leave sku_norm empty.
    return "", len(skus)


def _source_link(entity: Any, message_id: int) -> str:
    username = getattr(entity, "username", None)
    if username:
        return f"https://t.me/{username}/{message_id}"
    if getattr(entity, "broadcast", False) or getattr(entity, "megagroup", False):
        return f"https://t.me/c/{entity.id}/{message_id}"  # private channel/supergroup link
    return ""


def _save_media_groups(conn: Any, groups: dict[str, MediaGroup], sku_index: dict[str, list[dict[str, Any]]]) -> int:
    rows = []
    created = now_iso()
    for group in groups.values():
        if not group.records:
            continue
        sku_norm, match_count = _resolve_sku(group.skus, sku_index)
        for r in group.records:
            rows.append((r.chat_key, r.message_id, r.grouped_id, r.caption, r.file_path, r.filename,
                         r.mime_type, r.media_type, r.sha256, r.message_date, sku_norm, match_count,
                         r.source_link, r.scan_status, created))
    if rows:
        conn.executemany(_UPSERT_SQL, rows)
    return len(rows)


def _flush(groups: dict[str, MediaGroup], sku_index: dict[str, list[dict[str, Any]]], keep: str | None = None) -> int:
    """Persist and drop every group except `keep` (the album currently being assembled)."""
    done = {k: v for k, v in groups.items() if k != keep}
    if not done:
        return 0
    with connect() as conn:
        saved = _save_media_groups(conn, done, sku_index)
    for k in done:
        del groups[k]
    return saved


async def _download(client: TelegramClient, message: Any, dest: Path, timeout: int) -> bool:
    for attempt in range(1, DOWNLOAD_ATTEMPTS + 1):
        try:
            await asyncio.wait_for(client.download_media(message, file=str(dest)), timeout=timeout)
            if dest.is_file() and dest.stat().st_size > 0:
                return True
        except FloodWaitError as exc:
            logger.warning("Flood wait: sleeping %ss before retrying message %s", exc.seconds, message.id)
            await asyncio.sleep(exc.seconds + 1)
            continue
        except Exception as exc:  # Telethon gives up with ValueError("Request was unsuccessful N time(s)"); wait_for gives TimeoutError
            logger.warning("Download attempt %d/%d failed for message %s (%s: %s)",
                           attempt, DOWNLOAD_ATTEMPTS, message.id, type(exc).__name__, exc)
        dest.unlink(missing_ok=True)  # never leave a partial file behind
        if attempt < DOWNLOAD_ATTEMPTS:
            # Telegram's data-centre trouble usually clears in seconds to a minute: back off 5s, 10s, 20s...
            await asyncio.sleep(min(5 * 2 ** (attempt - 1), 60))
    dest.unlink(missing_ok=True)
    return False


# --- Public API ---------------------------------------------------------------
async def login() -> None:
    api_id, api_hash = _require_telegram()
    # `async with` runs start() (interactive login / 2FA) and always disconnects.
    async with TelegramClient(str(TELEGRAM_SESSION), api_id, api_hash) as client:
        me = await client.get_me()
        print(f"Telegram login successful: {me.first_name or ''} (@{me.username or 'no-username'}). Session stored locally.")


async def _scan_source(
    client: TelegramClient,
    source_entity: Any,
    chat_key: str,
    max_messages: int | None,
    sku_index: dict[str, list[dict[str, Any]]],
    stats: ScanStats,
) -> None:
    with connect() as conn:
        existing = {int(r["message_id"]): (r["file_path"], r["sha256"])
                    for r in conn.execute("SELECT message_id,file_path,sha256 FROM telegram_media WHERE chat_key=?", (chat_key,)).fetchall()}

    # Groups are per source: "msg-<id>" keys would otherwise collide between chats.
    groups: dict[str, MediaGroup] = {}
    try:
        async for message in client.iter_messages(source_entity, limit=max_messages or None, reverse=False):
            stats.scanned += 1
            if stats.scanned % PROGRESS_EVERY == 0:
                print(f"  [Scan Progress] Scanned {stats.scanned} messages | Downloaded {stats.downloaded} media files | Skipped {stats.skipped}")

            ok, media_type, mime = _is_media(message)
            if not ok:
                continue

            caption = message.message or ""
            grouped_id = str(message.grouped_id or "")
            key = grouped_id or f"msg-{message.id}"

            # A new key means the previous album is complete, so it is safe to flush.
            # (Flushing mid-album would split its SKUs across batches.)
            if key not in groups and len(groups) >= FLUSH_EVERY_GROUPS:
                stats.inserted += _flush(groups, sku_index)
            group = groups.setdefault(key, MediaGroup())

            # Even for already-downloaded messages, keep the caption's SKUs: on a resumed scan
            # the captioned message may be one we skip while its album-mates are new.
            group.skus |= _caption_skus(caption, sku_index)

            prior = existing.get(int(message.id))
            if prior:
                prior_path, prior_digest = prior
                if prior_path and Path(prior_path).is_file():
                    # Already downloaded: never re-fetch the file, but re-emit its row so a rescanned
                    # caption re-tags the existing record (an album's SKUs live on its caption message).
                    digest = prior_digest or await asyncio.to_thread(_sha256, Path(prior_path))
                    group.records.append(MediaRecord(
                        chat_key=chat_key,
                        message_id=message.id,
                        grouped_id=grouped_id,
                        caption=caption,
                        file_path=prior_path,
                        filename=Path(prior_path).name,
                        mime_type=mime,
                        media_type=media_type,
                        sha256=digest,
                        message_date=message.date.isoformat() if message.date else "",
                        source_link=_source_link(source_entity, message.id),
                    ))
                    stats.skipped += 1
                    continue

            ext = mimetypes.guess_extension(mime) or (".jpg" if media_type == "IMAGE" else ".mp4")
            destination = MEDIA_DIR / chat_key / key
            destination.mkdir(parents=True, exist_ok=True)
            dest_file = destination / f"{message.id}{ext}"

            if not (dest_file.is_file() and dest_file.stat().st_size > 0):
                dest_file.unlink(missing_ok=True)
                timeout = VIDEO_TIMEOUT if media_type == "VIDEO" else IMAGE_TIMEOUT
                if not await _download(client, message, dest_file, timeout):
                    stats.skipped += 1
                    stats.failed.append((chat_key, message.id))
                    print(f"  [Notice] Skipped media for message {message.id} (download failed)")
                    continue

            digest = await asyncio.to_thread(_sha256, dest_file)  # don't block the event loop on big videos
            group.records.append(MediaRecord(
                chat_key=chat_key,
                message_id=message.id,
                grouped_id=grouped_id,
                caption=caption,
                file_path=str(dest_file),
                filename=dest_file.name,
                mime_type=mime,
                media_type=media_type,
                sha256=digest,
                message_date=message.date.isoformat() if message.date else "",
                source_link=_source_link(source_entity, message.id),
            ))
            stats.downloaded += 1
            if stats.downloaded % 25 == 0:
                print(f"  [Download Progress] Downloaded {stats.downloaded} files | Scanned {stats.scanned} messages...")
    finally:
        # Also runs on Ctrl+C / errors, so progress is never lost.
        stats.inserted += _flush(groups, sku_index)


async def scan_telegram(group: str | None = None, limit: int | None = None) -> dict[str, int]:
    api_id, api_hash = _require_telegram()
    target = (group or TELEGRAM_GROUP).strip()
    if not target:
        raise RuntimeError("Set TELEGRAM_GROUP in .env or enter a group username/link in the app.")
    if not _session_file().exists():
        raise RuntimeError("Telegram is not logged in yet. Run: python main.py telegram-login")

    max_messages = TELEGRAM_SCAN_LIMIT if limit is None else limit
    sku_index = catalog_sku_index()
    MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    stats = ScanStats()

    client = TelegramClient(
        str(TELEGRAM_SESSION), api_id, api_hash,
        request_retries=3, connection_retries=10, retry_delay=3, timeout=60, auto_reconnect=True,
    )
    await client.connect()
    try:  # everything after connect() is inside try, so we always disconnect
        if not await client.is_user_authorized():
            raise RuntimeError("Telegram session is not authorized. Run: python main.py telegram-login")

        entity = await client.get_entity(_parse_target(target))
        entity_title = getattr(entity, "title", "") or getattr(entity, "username", "") or str(target)

        from .telegram_inspect import _history_sources  # kept lazy in case of a circular import
        sources, _ = await _history_sources(client, entity, entity_title)
        for source_entity, _source_title, _source_kind in sources:
            chat_key = str(getattr(source_entity, "id", target))
            await _scan_source(client, source_entity, chat_key, max_messages, sku_index, stats)
    finally:
        await client.disconnect()

    if stats.failed:
        ids = ", ".join(str(mid) for _, mid in stats.failed[:30])
        more = f" (+{len(stats.failed) - 30} more)" if len(stats.failed) > 30 else ""
        print(f"\n{len(stats.failed)} file(s) could not be downloaded: {ids}{more}")
        print("They were not saved, so simply run the sync again and they will be retried.")

    result = {
        "messages_scanned": stats.scanned,
        "media_downloaded": stats.downloaded,
        "media_records_saved": stats.inserted,
        "download_failures": stats.skipped,
    }
    log("telegram_scan", f"Scanned {stats.scanned} messages in {entity_title}; downloaded {stats.downloaded} media files.",
        context={**result, "group": target})
    return result


def run_scan(group: str | None = None, limit: int | None = None) -> dict[str, int]:
    return asyncio.run(scan_telegram(group, limit))