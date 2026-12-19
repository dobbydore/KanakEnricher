from __future__ import annotations

import asyncio
import csv
import json
import mimetypes
import re
import sys
import zipfile
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

DIGIT_TOKEN_RE = re.compile(r"(?<!\d)(\d{3,15})(?!\d)")
SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _safe_get(obj: Any, name: str, default: Any = None) -> Any:
    try:
        value = getattr(obj, name, default)
        return default if callable(value) else value
    except Exception:
        return default


def _class_name(value: Any) -> str:
    return type(value).__name__ if value is not None else ""


def _message_text(message: Any) -> str:
    value = _safe_get(message, "message", "")
    return value if isinstance(value, str) else ""


def _file_details(message: Any) -> tuple[str, str, int | None, list[str]]:
    f = _safe_get(message, "file")
    doc = _safe_get(message, "document")
    attrs = list(_safe_get(doc, "attributes", []) or [])
    filename = _safe_get(f, "name", "") or ""
    mime = _safe_get(f, "mime_type", "") or _safe_get(doc, "mime_type", "") or ""
    size = _safe_get(f, "size")
    if size is None:
        size = _safe_get(doc, "size")
    try:
        size = int(size) if size is not None else None
    except (TypeError, ValueError):
        size = None
    attr_names = []
    for attr in attrs:
        name = _class_name(attr)
        attr_names.append(name)
        if not filename and name == "DocumentAttributeFilename":
            filename = str(_safe_get(attr, "file_name", "") or "")
    if not filename and mime:
        filename = ""
    if not mime and _safe_get(message, "photo"):
        mime = "image/jpeg"
    return str(filename), str(mime), size, attr_names


def classify_message(message: Any) -> dict[str, Any]:
    """Classify a Telethon-like message without requiring Telethon for unit tests."""
    text = _message_text(message)
    media = _safe_get(message, "media")
    doc = _safe_get(message, "document")
    photo = _safe_get(message, "photo")
    filename, mime, size, attr_names = _file_details(message)
    lower_mime = mime.lower()
    f = _safe_get(message, "file")
    doc_attrs = list(_safe_get(doc, "attributes", []) or [])
    width = _safe_get(f, "width")
    height = _safe_get(f, "height")
    duration = _safe_get(f, "duration")
    audio_title = _safe_get(f, "title", "") or ""
    audio_performer = _safe_get(f, "performer", "") or ""
    photo_sizes = list(_safe_get(photo, "sizes", []) or []) if photo is not None else []
    if photo_sizes:
        size_widths = [int(w) for item in photo_sizes if (w := _safe_get(item, "w", _safe_get(item, "width"))) is not None]
        size_heights = [int(h) for item in photo_sizes if (h := _safe_get(item, "h", _safe_get(item, "height"))) is not None]
        width = max(size_widths, default=width)
        height = max(size_heights, default=height)
    attribute_details = []
    for attr in doc_attrs:
        detail = {"type": _class_name(attr)}
        for key in ("file_name", "duration", "w", "h", "voice", "round_message", "supports_streaming", "title", "performer", "waveform", "sticker_set"):
            value = _safe_get(attr, key)
            if value is not None:
                if isinstance(value, (str, int, float, bool)):
                    detail[key] = value
                elif key == "waveform":
                    detail[key] = "present"
                elif key == "sticker_set":
                    detail[key] = _class_name(value)
        attribute_details.append(detail)
        if duration is None and _safe_get(attr, "duration") is not None:
            duration = _safe_get(attr, "duration")
        if width is None and _safe_get(attr, "w") is not None:
            width = _safe_get(attr, "w")
        if height is None and _safe_get(attr, "h") is not None:
            height = _safe_get(attr, "h")
        audio_title = audio_title or _safe_get(attr, "title", "") or ""
        audio_performer = audio_performer or _safe_get(attr, "performer", "") or ""
    media_class = _class_name(media)
    attrs = set(attr_names)
    kind = "empty_or_other"
    container = "none"

    if _safe_get(message, "action") is not None:
        kind, container = "service", "service"
    elif _safe_get(message, "video_note") or ("DocumentAttributeVideo" in attrs and any(
        bool(_safe_get(a, "round_message", False)) for a in (_safe_get(doc, "attributes", []) or [])
    )):
        kind, container = "video_note", "document"
    elif _safe_get(message, "voice") or ("DocumentAttributeAudio" in attrs and any(
        bool(_safe_get(a, "voice", False)) for a in (_safe_get(doc, "attributes", []) or [])
    )):
        kind, container = "voice_message", "document"
    elif _safe_get(message, "sticker") or "DocumentAttributeSticker" in attrs:
        kind, container = "sticker", "document"
    elif _safe_get(message, "gif") or "DocumentAttributeAnimated" in attrs:
        kind, container = "animation", "document"
    elif photo is not None:
        kind, container = "photo", "photo"
        if not mime:
            mime = "image/jpeg"
    elif doc is not None:
        container = "document"
        if lower_mime.startswith("image/"):
            kind = "document_image"
        elif lower_mime.startswith("video/") or "DocumentAttributeVideo" in attrs:
            kind = "document_video"
        elif lower_mime.startswith("audio/") or "DocumentAttributeAudio" in attrs:
            kind = "document_audio"
        else:
            kind = "document_other"
    elif "WebPage" in media_class:
        kind, container = "web_preview", "webpage"
    elif "Geo" in media_class or _safe_get(message, "geo") is not None:
        kind, container = "location", "geo"
    elif "Poll" in media_class or _safe_get(message, "poll") is not None:
        kind, container = "poll", "poll"
    elif "Contact" in media_class or _safe_get(message, "contact") is not None:
        kind, container = "contact", "contact"
    elif text.strip():
        kind, container = "text_only", "none"

    ext = Path(filename).suffix.lower() if filename else ""
    if not ext and mime:
        ext = mimetypes.guess_extension(mime) or ""
    token_candidates = DIGIT_TOKEN_RE.findall(text)
    filename_token_candidates = DIGIT_TOKEN_RE.findall(Path(filename).stem) if filename else []
    short_label_shape = bool(text.strip()) and len(text.strip()) <= 140 and bool(re.search(r"[A-Za-z]", text)) and bool(token_candidates)
    grouped_id = _safe_get(message, "grouped_id")
    msg_date = _safe_get(message, "date")
    try:
        date_iso = msg_date.isoformat() if msg_date else ""
    except Exception:
        date_iso = str(msg_date or "")

    return {
        "message_id": _safe_get(message, "id", ""),
        "date": date_iso,
        "text": text,
        "text_length": len(text),
        "has_caption_or_text": bool(text.strip()),
        "message_kind": kind,
        "media_container": container,
        "media_class": media_class,
        "mime_type": mime,
        "filename": filename,
        "extension": ext,
        "size_bytes": size,
        "width": width,
        "height": height,
        "duration_seconds": duration,
        "photo_size_variants": len(photo_sizes),
        "audio_title": str(audio_title or ""),
        "audio_performer": str(audio_performer or ""),
        "document_attribute_details": json.dumps(attribute_details, ensure_ascii=False, separators=(",", ":")),
        "grouped_id": str(grouped_id) if grouped_id is not None else "",
        "attribute_names": ";".join(attr_names),
        "numeric_tokens": ";".join(token_candidates),
        "filename_numeric_tokens": ";".join(filename_token_candidates),
        "filename_has_numeric_token": bool(filename_token_candidates),
        "label_candidate": short_label_shape,
        "has_media": kind in {
            "photo", "document_image", "document_video", "document_audio", "document_other",
            "voice_message", "video_note", "sticker", "animation"
        },
    }


def _human_bytes(value: int | None) -> str:
    if value is None:
        return ""
    size = float(value)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024
    return f"{size:.1f} TB"


def _short(text: str, limit: int = 100) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def build_candidate_blocks(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group chronologically for inspection only; this is not an assignment decision."""
    blocks: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    current_has_label = False
    for row in records:
        if row.get("label_candidate") and row.get("text", "").strip():
            if current:
                blocks.append(current)
            current = [row]
            current_has_label = True
        else:
            # Keep an initial preamble too; otherwise early media in the scan window disappears from the diagnostic.
            current.append(row)
            if len(current) == 1:
                current_has_label = False
    if current:
        blocks.append(current)

    output = []
    for index, block in enumerate(blocks, 1):
        media = [x for x in block if x.get("has_media")]
        grouped_ids = sorted({x["grouped_id"] for x in block if x.get("grouped_id")})
        starts_with_label = bool(block[0].get("label_candidate") and block[0].get("text", "").strip())
        label_text = block[0].get("text", "") if starts_with_label else "[No candidate product label before this message in the scanned window]"
        note = ("Heuristic sequence only; media is NOT confirmed as belonging to this label."
                if starts_with_label else "Preamble in the scanned window; no candidate label precedes it, so media cannot be associated from this report.")
        output.append({
            "block_number": index,
            "source_chat_id": block[0].get("source_chat_id", ""),
            "source_chat_title": block[0].get("source_chat_title", ""),
            "start_message_id": block[0].get("message_id", ""),
            "start_date": block[0].get("date", ""),
            "label_text": label_text,
            "message_count_until_next_label": len(block),
            "media_message_count": len(media),
            "media_kinds": ";".join(f"{k}:{v}" for k, v in sorted(Counter(x["message_kind"] for x in media).items())),
            "filenames": ";".join(x.get("filename", "") for x in media if x.get("filename")),
            "media_message_ids": ";".join(f"{x.get('source_chat_id','')}:{x.get('message_id','')}" for x in media),
            "grouped_ids": ";".join(grouped_ids),
            "media_bytes_total": sum(x.get("size_bytes") or 0 for x in media),
            "inspection_note": note,
        })
    return output


def build_summary(records: list[dict[str, Any]], group_title: str, group_id: str, limit: int) -> dict[str, Any]:
    by_kind = Counter(r["message_kind"] for r in records)
    by_container = Counter(r["media_container"] for r in records)
    by_mime = Counter(r["mime_type"] or "(none)" for r in records)
    by_extension = Counter(r["extension"] or "(none)" for r in records)
    captioned = sum(1 for r in records if r["has_caption_or_text"])
    token_rows = [r for r in records if r["numeric_tokens"]]
    filename_token_rows = [r for r in records if r.get("filename_numeric_tokens")]
    candidate_rows = [r for r in records if r["label_candidate"]]
    group_members: dict[str, list[dict[str, Any]]] = defaultdict(list)
    source_counts = Counter()
    source_labels: dict[str, str] = {}
    for row in records:
        source_id = str(row.get("source_chat_id", group_id))
        source_title = str(row.get("source_chat_title", group_title))
        source_key = f"{source_title} (ID {source_id})"
        source_counts[source_key] += 1
        source_labels[source_id] = source_title
        if row["grouped_id"]:
            # Grouped IDs are only meaningful within their originating chat.
            group_members[f"{source_id}:{row['grouped_id']}"] .append(row)
    albums = [items for items in group_members.values() if len(items) > 1]
    group_sizes = Counter(len(v) for v in albums)
    dates = [r["date"] for r in records if r.get("date")]
    media_bytes = sum(r.get("size_bytes") or 0 for r in records if r.get("has_media"))
    examples = {}
    for kind in sorted(by_kind):
        examples[kind] = [
            {"message_id": r["message_id"], "date": r["date"], "text_preview": _short(r["text"]),
             "filename": r["filename"], "mime_type": r["mime_type"], "size_bytes": r["size_bytes"],
             "width": r.get("width"), "height": r.get("height"), "duration_seconds": r.get("duration_seconds"),
             "grouped_id": r["grouped_id"]}
            for r in [x for x in records if x["message_kind"] == kind][:3]
        ]
    return {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "group_title": group_title,
        "group_id": str(group_id),
        "requested_message_limit": limit,
        "messages_scanned": len(records),
        "first_message_date": dates[0] if dates else "",
        "last_message_date": dates[-1] if dates else "",
        "messages_with_text_or_caption": captioned,
        "messages_without_text_or_caption": len(records) - captioned,
        "messages_with_numeric_tokens": len(token_rows),
        "messages_with_filename_numeric_tokens": len(filename_token_rows),
        "candidate_product_label_messages_heuristic": len(candidate_rows),
        "media_messages": sum(by_kind[k] for k in (
            "photo", "document_image", "document_video", "document_audio", "document_other",
            "voice_message", "video_note", "sticker", "animation"
        )),
        "media_reported_total_bytes": media_bytes,
        "media_reported_total_human": _human_bytes(media_bytes),
        "telegram_album_group_ids": len(group_members),
        "multi_message_albums": len(albums),
        "album_group_size_distribution": {str(k): v for k, v in sorted(group_sizes.items())},
        "counts_by_message_kind": dict(sorted(by_kind.items())),
        "counts_by_source_chat": dict(sorted(source_counts.items())),
        "source_chat_ids": dict(sorted(source_labels.items())),
        "counts_by_media_container": dict(sorted(by_container.items())),
        "counts_by_mime_type": dict(sorted(by_mime.items())),
        "counts_by_extension": dict(sorted(by_extension.items())),
        "examples_by_message_kind": examples,
        "important_note": "Label candidates and sequence blocks are heuristic observations only. No product-media association has been confirmed and no Shopify calls are made.",
    }


def write_report(records: list[dict[str, Any]], group_title: str, group_id: str, limit: int, output_root: Path, downloaded_samples: list[str]) -> Path:
    run_stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    run_dir = output_root / f"telegram_inspection_{run_stamp}"
    run_dir.mkdir(parents=True, exist_ok=False)
    # Keep text and IDs in output, but never include credentials or session data.
    summary = build_summary(records, group_title, group_id, limit)
    blocks = build_candidate_blocks(records)

    message_columns = [
        "source_chat_id", "source_chat_title", "history_source", "migration_info_json", "message_id", "date", "message_kind", "media_container", "media_class", "text", "text_length",
        "has_caption_or_text", "filename", "extension", "mime_type", "size_bytes", "width", "height",
        "duration_seconds", "photo_size_variants", "audio_title", "audio_performer", "document_attribute_details",
        "grouped_id", "group_size", "attribute_names", "numeric_tokens", "filename_numeric_tokens",
        "filename_has_numeric_token", "label_candidate", "has_media"
    ]
    with (run_dir / "messages.csv").open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=message_columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(records)

    block_columns = [
        "block_number", "source_chat_id", "source_chat_title", "start_message_id", "start_date", "label_text", "message_count_until_next_label",
        "media_message_count", "media_kinds", "filenames", "media_message_ids", "grouped_ids", "media_bytes_total", "inspection_note"
    ]
    with (run_dir / "candidate_blocks.csv").open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=block_columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(blocks)

    (run_dir / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    (run_dir / "report.md").write_text(render_markdown_report(summary, blocks, downloaded_samples), encoding="utf-8")
    # A shareable report archive excludes sample media to avoid accidentally creating a huge archive.
    archive = run_dir / "telegram_inspection_report.zip"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name in ("report.md", "summary.json", "messages.csv", "candidate_blocks.csv"):
            zf.write(run_dir / name, arcname=name)
    return run_dir


def render_markdown_report(summary: dict[str, Any], blocks: list[dict[str, Any]], downloaded_samples: list[str]) -> str:
    lines = [
        "# Telegram media inspection report", "",
        f"- **Group:** {summary['group_title']} (Telegram ID: `{summary['group_id']}`)",
        f"- **Generated:** {summary['generated_at']}",
        f"- **Messages scanned:** {summary['messages_scanned']}",
        f"- **Date range:** {summary['first_message_date'] or 'unknown'} → {summary['last_message_date'] or 'unknown'}",
        f"- **Messages with text/captions:** {summary['messages_with_text_or_caption']}",
        f"- **Media messages:** {summary['media_messages']}",
        f"- **Media sizes reported by Telegram:** {summary['media_reported_total_human']}",
        f"- **Messages whose text/caption contains 3+ digit tokens:** {summary['messages_with_numeric_tokens']}",
        f"- **Messages whose filename contains 3+ digit tokens:** {summary['messages_with_filename_numeric_tokens']}",
        f"- **Possible product-label captions (heuristic):** {summary['candidate_product_label_messages_heuristic']}",
        f"- **Multi-message album groups:** {summary['multi_message_albums']}", "",
        "> This is a diagnostic inventory, not a product-media matcher. Candidate label blocks are heuristic only. No Shopify connection or changes were made.", "",
        "## Counts by source chat", "", "| Source chat | Messages |", "|---|---:|"
    ]
    for source, count in summary.get("counts_by_source_chat", {}).items():
        lines.append(f"| `{source}` | {count} |")
    lines += ["", "## Counts by message kind", "", "| Type | Count |", "|---|---:|"]
    for kind, count in summary["counts_by_message_kind"].items():
        lines.append(f"| `{kind}` | {count} |")
    lines += ["", "## Counts by MIME type", "", "| MIME type | Count |", "|---|---:|"]
    for mime, count in summary["counts_by_mime_type"].items():
        lines.append(f"| `{mime}` | {count} |")
    lines += ["", "## Possible product-label sequence blocks", "", "These blocks simply start at short messages with both letters and a 3+ digit number; subsequent messages are listed until the next candidate label. This is for reviewing message order, not a confirmed media assignment.", "", "| Start message | Candidate caption | Messages until next label | Media messages | Media kinds | Filenames |", "|---:|---|---:|---:|---|---|"]
    for block in blocks[:100]:
        caption = str(block["label_text"]).replace("|", "\\|").replace("\n", " ")
        files = str(block["filenames"]).replace("|", "\\|")
        kinds = str(block["media_kinds"]).replace("|", "\\|")
        lines.append(f"| {block['start_message_id']} | {caption} | {block['message_count_until_next_label']} | {block['media_message_count']} | {kinds} | {files} |")
    if len(blocks) > 100:
        lines += ["", f"Showing the first 100 of {len(blocks)} blocks here; see `candidate_blocks.csv` for all blocks."]
    lines += ["", "## Sample media downloads", ""]
    if downloaded_samples:
        lines += [f"Downloaded {len(downloaded_samples)} media samples to the local `media_samples` folder:"]
        lines += [f"- `{Path(p).name}`" for p in downloaded_samples[:50]]
        if len(downloaded_samples) > 50:
            lines.append(f"- … and {len(downloaded_samples)-50} more")
    else:
        lines.append("No media files were downloaded. Telegram metadata was inspected only.")
    lines += ["", "## Files in this report", "", "- `messages.csv`: one row per scanned Telegram message, including caption, media class, MIME type, filename, size, document attributes and grouped ID.", "- `candidate_blocks.csv`: provisional chronological blocks for observing how product captions and media occur.", "- `summary.json`: machine-readable counts and example records.", "- `telegram_inspection_report.zip`: the four report files above; media binaries and credentials are excluded.", "", "**Privacy note:** captions and filenames may contain private business information. Inspect the CSV before sharing it. The Telegram session file and API credentials are never written into the report.", ""]
    return "\n".join(lines)


async def _resolve_group(client: Any, target: str | None) -> tuple[Any, str]:
    dialogs = []
    async for dialog in client.iter_dialogs(limit=500):
        entity = _safe_get(dialog, "entity")
        if entity is None:
            continue
        is_group = bool(_safe_get(dialog, "is_group", False))
        is_channel = bool(_safe_get(dialog, "is_channel", False))
        if not (is_group or is_channel):
            continue
        title = str(_safe_get(dialog, "name", "") or _safe_get(entity, "title", "") or _safe_get(entity, "username", "") or "(untitled)")
        dialogs.append((dialog, entity, title))

    if target:
        norm = target.strip().casefold()
        candidates = []
        for dialog, entity, title in dialogs:
            username = str(_safe_get(entity, "username", "") or "")
            entity_id = str(_safe_get(entity, "id", ""))
            name = str(_safe_get(dialog, "name", "") or title)
            if norm in {title.casefold(), name.casefold(), username.casefold(), entity_id, f"@{username}".casefold()}:
                candidates.append((entity, title))
        if len(candidates) == 1:
            return candidates[0]
        if len(candidates) > 1:
            print(f"More than one dialog matched {target!r}. Choose one below.")
        else:
            try:
                entity = await client.get_entity(target)
                title = str(_safe_get(entity, "title", "") or _safe_get(entity, "username", "") or target)
                return entity, title
            except Exception as exc:
                print(f"Could not resolve TELEGRAM_GROUP={target!r}: {exc}")
                print("Choose the group from your dialogs instead.")

    if not dialogs:
        raise RuntimeError("No Telegram dialogs were returned. Check that this account has joined the target group.")

    print("\nTelegram dialogs visible to this account (up to 250):")
    for index, (dialog, entity, title) in enumerate(dialogs, 1):
        group_type = "group/channel" if (_safe_get(dialog, "is_group", False) or _safe_get(dialog, "is_channel", False)) else "chat"
        uname = _safe_get(entity, "username", "")
        ident = _safe_get(entity, "id", "")
        print(f"  {index:3}. [{group_type}] {title}  (id={ident}{', @'+uname if uname else ''})")
    while True:
        answer = input("Enter the number of the exact product group to inspect (or Q to quit): ").strip()
        if answer.casefold() == "q":
            raise RuntimeError("Group selection cancelled.")
        try:
            index = int(answer)
            if 1 <= index <= len(dialogs):
                return dialogs[index - 1][1], dialogs[index - 1][2]
        except ValueError:
            pass
        print(f"Enter a number from 1 to {len(dialogs)}, or Q to quit.")


async def _history_sources(client: Any, entity: Any, title: str) -> tuple[list[tuple[Any, str, str]], dict[str, Any]]:
    """Return current and migrated legacy chat entities, if Telegram exposes them."""
    sources: list[tuple[Any, str, str]] = [(entity, title, "current")]
    migration: dict[str, Any] = {"migrated_from_chat_id": None, "migrated_from_max_id": None, "legacy_history_accessible": False, "migration_error": ""}
    try:
        from telethon import functions, types
        # A basic Chat can expose its destination channel directly.
        migrated_to = _safe_get(entity, "migrated_to")
        if migrated_to is not None:
            try:
                new_entity = await client.get_entity(migrated_to)
                new_title = str(_safe_get(new_entity, "title", "") or title)
                sources = [(entity, title, "legacy"), (new_entity, new_title, "current")]
                migration["migrated_to_channel_id"] = str(_safe_get(new_entity, "id", ""))
                migration["legacy_history_accessible"] = True
                return sources, migration
            except Exception as exc:
                migration["migration_error"] = f"Could not resolve migrated-to channel: {type(exc).__name__}: {exc}"

        # For a supergroup, Telegram exposes the original basic group in ChannelFull.
        if bool(_safe_get(entity, "megagroup", False)):
            full = await client(functions.channels.GetFullChannelRequest(entity))
            full_chat = _safe_get(full, "full_chat")
            old_id = _safe_get(full_chat, "migrated_from_chat_id")
            old_max_id = _safe_get(full_chat, "migrated_from_max_id")
            migration["migrated_from_chat_id"] = int(old_id) if old_id is not None else None
            migration["migrated_from_max_id"] = int(old_max_id) if old_max_id is not None else None
            if old_id is not None:
                old_entity = next((c for c in (_safe_get(full, "chats", []) or []) if _safe_get(c, "id") == old_id), None)
                if old_entity is None:
                    try:
                        old_entity = await client.get_entity(types.PeerChat(int(old_id)))
                    except Exception as exc:
                        migration["migration_error"] = f"Telegram exposed old chat ID {old_id}, but it could not be resolved: {type(exc).__name__}: {exc}"
                if old_entity is not None:
                    old_title = str(_safe_get(old_entity, "title", "") or f"legacy chat {old_id}")
                    sources.insert(0, (old_entity, old_title, "legacy"))
                    migration["legacy_history_accessible"] = True
    except Exception as exc:
        migration["migration_error"] = f"Could not inspect migration metadata: {type(exc).__name__}: {exc}"
    return sources, migration


async def inspect_telegram(
    group: str | None = None,
    limit: int = 500,
    output_root: str | Path = "data/telegram_inspection",
    download_sample: int = 0,
) -> Path:
    # Delayed imports keep the classification/report helpers testable without Telethon installed.
    from telethon import TelegramClient
    from .config import TELEGRAM_API_HASH, TELEGRAM_API_ID, TELEGRAM_GROUP, TELEGRAM_SESSION, telegram_session_file

    if not TELEGRAM_API_ID or not TELEGRAM_API_HASH:
        raise RuntimeError("Enter TELEGRAM_API_ID and TELEGRAM_API_HASH in .env. Get them from https://my.telegram.org/apps.")
    try:
        api_id = int(TELEGRAM_API_ID)
    except ValueError as exc:
        raise RuntimeError("TELEGRAM_API_ID must be numeric.") from exc
    session_file = telegram_session_file()
    python_cmd = ".venv\\Scripts\\python.exe" if sys.platform == "win32" else ".venv/bin/python"
    if not session_file.is_file():
        raise RuntimeError(f"No local Telegram session found. Run: {python_cmd} main.py telegram-login")
    if limit < 0:
        raise RuntimeError("--limit must be zero (all history) or a positive message count.")
    if download_sample < 0 or download_sample > 100:
        raise RuntimeError("--download-sample must be from 0 to 100 to avoid unexpectedly large downloads.")
    if limit == 0:
        if not sys.stdin.isatty():
            raise RuntimeError("--limit 0 scans all history and requires an interactive confirmation. Use a positive limit first.")
        confirmation = input("This will inspect ALL available history, which may take a long time. Type ALL to continue: ").strip()
        if confirmation != "ALL":
            raise RuntimeError("Full-history scan cancelled. Re-run with a smaller --limit.")

    target = (group or TELEGRAM_GROUP or "").strip() or None
    client = TelegramClient(str(TELEGRAM_SESSION), api_id, TELEGRAM_API_HASH)
    records: list[dict[str, Any]] = []
    downloaded_samples: list[str] = []
    try:
        await client.connect()
        if not await client.is_user_authorized():
            raise RuntimeError(f"Telegram session is not authorized. Run: {python_cmd} main.py telegram-login")
        entity, title = await _resolve_group(client, target)
        entity_id = _safe_get(entity, "id", "")
        sources, migration_info = await _history_sources(client, entity, title)
        print(f"\nInspecting group: {title} (ID: {entity_id})")
        print(f"History sources found: {len(sources)}")
        for source_entity, source_title, source_kind in sources:
            print(f"  - {source_kind}: {source_title} (ID: {_safe_get(source_entity, 'id', '')})")
        if migration_info.get("migration_error"):
            print(f"Migration metadata note: {migration_info['migration_error']}")
        print(f"Reading {'up to '+str(limit) if limit else 'all available'} messages per source in read-only mode…")
        print("No Shopify API is called. Media downloads are off unless --download-sample is specified.\n")

        output_base = Path(output_root)
        if not output_base.is_absolute():
            output_base = Path(__file__).resolve().parents[1] / output_base
        sample_dir = output_base / f"pending_media_samples_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
        media_downloaded = 0
        for source_entity, source_title, source_kind in sources:
            source_id = str(_safe_get(source_entity, "id", ""))
            source_count = 0
            try:
                async for message in client.iter_messages(source_entity, limit=limit or None):
                    record = classify_message(message)
                    record["source_chat_id"] = source_id
                    record["source_chat_title"] = source_title
                    record["history_source"] = source_kind
                    records.append(record)
                    source_count += 1
                    if download_sample and record["has_media"] and media_downloaded < download_sample:
                        sample_dir.mkdir(parents=True, exist_ok=True)
                        original = record["filename"] or f"message_{record['message_id']}{record['extension'] or ''}"
                        safe_original = SAFE_NAME_RE.sub("_", Path(original).name).strip("._")[:80] or "media"
                        ext = Path(safe_original).suffix or record["extension"]
                        destination = sample_dir / f"src{source_id}_msg_{record['message_id']}_{safe_original if Path(safe_original).suffix else 'media'+ext}"
                        try:
                            saved = await client.download_media(message, file=str(destination))
                            if saved:
                                downloaded_samples.append(str(Path(saved).resolve()))
                                media_downloaded += 1
                        except Exception as exc:
                            record["sample_download_error"] = type(exc).__name__ + ": " + str(exc)[:200]
                    if source_count % 100 == 0:
                        print(f"  {source_title}: inspected {source_count} messages…")
            except Exception as exc:
                migration_info.setdefault("source_errors", []).append({
                    "source_chat_id": source_id, "source_chat_title": source_title,
                    "error": f"{type(exc).__name__}: {exc}"
                })
                print(f"  Could not read source {source_title} (ID {source_id}): {type(exc).__name__}: {exc}")
        # Save discovery info into the report metadata without ever including credentials.
        for row in records:
            row["migration_info_json"] = json.dumps(migration_info, ensure_ascii=False)
    finally:
        await client.disconnect()

    records.sort(key=lambda row: (str(row.get("date", "")), str(row.get("source_chat_id", "")), int(row["message_id"]) if str(row["message_id"]).isdigit() else 0))
    # Album IDs are scoped to their originating chat.
    grouped_counts = Counter(f"{r.get('source_chat_id','')}:{r['grouped_id']}" for r in records if r["grouped_id"])
    for row in records:
        key = f"{row.get('source_chat_id','')}:{row['grouped_id']}"
        row["group_size"] = grouped_counts.get(key, 0) if row["grouped_id"] else 0

    root = Path(output_root)
    if not root.is_absolute():
        root = Path(__file__).resolve().parents[1] / root
    output_dir = write_report(records, title, str(entity_id), limit, root, downloaded_samples)
    # Move sample files into the final run's folder after report timestamp is known.
    if downloaded_samples:
        final_samples_dir = output_dir / "media_samples"
        final_samples_dir.mkdir(exist_ok=True)
        updated_paths = []
        for old in downloaded_samples:
            old_path = Path(old)
            dest = final_samples_dir / old_path.name
            try:
                old_path.replace(dest)
                updated_paths.append(str(dest.resolve()))
            except OSError:
                updated_paths.append(old)
        old_pending_dirs = {Path(p).parent for p in downloaded_samples}
        downloaded_samples = updated_paths
        # Re-render report with final folder locations; paths are only names in the report.
        summary = build_summary(records, title, str(entity_id), limit)
        (output_dir / "report.md").write_text(render_markdown_report(summary, build_candidate_blocks(records), downloaded_samples), encoding="utf-8")
        (output_dir / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
        archive = output_dir / "telegram_inspection_report.zip"
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for name in ("report.md", "summary.json", "messages.csv", "candidate_blocks.csv"):
                zf.write(output_dir / name, arcname=name)
        for old_dir in old_pending_dirs:
            try:
                old_dir.rmdir()
            except OSError:
                pass

    # Add the migration discovery after optional sample relocation so both report paths preserve it.
    summary_path = output_dir / "summary.json"
    summary_obj = json.loads(summary_path.read_text(encoding="utf-8"))
    summary_obj["migration"] = migration_info
    summary_obj["history_sources"] = [
        {"id": str(_safe_get(source_entity, "id", "")), "title": source_title, "kind": source_kind}
        for source_entity, source_title, source_kind in sources
    ]
    summary_path.write_text(json.dumps(summary_obj, indent=2, ensure_ascii=False), encoding="utf-8")
    report_path = output_dir / "report.md"
    report_text = report_path.read_text(encoding="utf-8")
    if "## History migration diagnostics" not in report_text:
        migration_lines = ["", "## History migration diagnostics", "", f"- Legacy history accessible through Telegram API: **{migration_info.get('legacy_history_accessible', False)}**", f"- Migrated from chat ID: `{migration_info.get('migrated_from_chat_id')}`", f"- Migration max message ID: `{migration_info.get('migrated_from_max_id')}`"]
        if migration_info.get("migrated_to_channel_id"):
            migration_lines.append(f"- Migrated to channel ID: `{migration_info['migrated_to_channel_id']}`")
        if migration_info.get("migration_error"):
            migration_lines.append(f"- Note: `{migration_info['migration_error']}`")
        if migration_info.get("source_errors"):
            migration_lines.append(f"- History source errors: {len(migration_info['source_errors'])}; see `summary.json` for details.")
        report_path.write_text(report_text + "\n".join(migration_lines) + "\n", encoding="utf-8")
    archive = output_dir / "telegram_inspection_report.zip"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name in ("report.md", "summary.json", "messages.csv", "candidate_blocks.csv"):
            zf.write(output_dir / name, arcname=name)

    print("\nInspection complete.")
    print(f"Report folder: {output_dir}")
    print(f"Summary:       {output_dir / 'report.md'}")
    print(f"Messages CSV:  {output_dir / 'messages.csv'}")
    print(f"Blocks CSV:    {output_dir / 'candidate_blocks.csv'}")
    print(f"Shareable ZIP: {output_dir / 'telegram_inspection_report.zip'}")
    if downloaded_samples:
        print(f"Media samples: {output_dir / 'media_samples'}")
    print("Review captions and filenames before sharing the report; they may contain private business information.")
    return output_dir


def run_inspection(group: str | None = None, limit: int = 500, output_root: str | Path = "data/telegram_inspection", download_sample: int = 0) -> Path:
    return asyncio.run(inspect_telegram(group, limit, output_root, download_sample))
