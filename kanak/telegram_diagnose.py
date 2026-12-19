from __future__ import annotations

import asyncio
import json
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

if sys.stdout and hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if sys.stderr and hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from .telegram_inspect import _safe_get, classify_message, _short


def _date_text(value: Any) -> str:
    try:
        return value.isoformat(timespec="seconds") if value else ""
    except Exception:
        return str(value or "")


def _dialog_row(dialog: Any, entity: Any) -> dict[str, Any]:
    title = str(
        _safe_get(dialog, "name", "")
        or _safe_get(entity, "title", "")
        or _safe_get(entity, "username", "")
        or "(untitled)"
    )
    last = _safe_get(dialog, "message")
    last_row = classify_message(last) if last is not None else {}
    return {
        "title": title,
        "id": str(_safe_get(entity, "id", "")),
        "entity_class": type(entity).__name__,
        "username": str(_safe_get(entity, "username", "") or ""),
        "is_group": bool(_safe_get(dialog, "is_group", False)),
        "is_channel": bool(_safe_get(dialog, "is_channel", False)),
        "is_user": bool(_safe_get(dialog, "is_user", False)),
        "megagroup": bool(_safe_get(entity, "megagroup", False)),
        "broadcast": bool(_safe_get(entity, "broadcast", False)),
        "unread_count": int(_safe_get(dialog, "unread_count", 0) or 0),
        "last_message_id": str(last_row.get("message_id", "") or ""),
        "last_message_date": str(last_row.get("date", "") or ""),
        "last_message_kind": str(last_row.get("message_kind", "") or ""),
        "last_message_preview": _short(str(last_row.get("text", "") or ""), 120),
    }


def _message_row(message: Any) -> dict[str, Any]:
    row = classify_message(message)
    return {
        "message_id": str(row.get("message_id", "")),
        "date": row.get("date", ""),
        "kind": row.get("message_kind", ""),
        "media_class": row.get("media_class", ""),
        "media_container": row.get("media_container", ""),
        "has_media": bool(row.get("has_media")),
        "filename": row.get("filename", ""),
        "mime_type": row.get("mime_type", ""),
        "size_bytes": row.get("size_bytes"),
        "grouped_id": row.get("grouped_id", ""),
        "caption_or_text": str(row.get("text", "") or "")[:500],
        "action_class": type(_safe_get(message, "action")).__name__ if _safe_get(message, "action") is not None else "",
    }


async def diagnose_telegram(group: str | None = None, output_root: str | Path = "data/telegram_diagnostic") -> Path:
    from telethon import TelegramClient
    from .config import TELEGRAM_API_HASH, TELEGRAM_API_ID, TELEGRAM_GROUP, TELEGRAM_SESSION, telegram_session_file

    if not TELEGRAM_API_ID or not TELEGRAM_API_HASH:
        raise RuntimeError("Enter TELEGRAM_API_ID and TELEGRAM_API_HASH in .env. Get them from https://my.telegram.org/apps.")
    try:
        api_id = int(TELEGRAM_API_ID)
    except ValueError as exc:
        raise RuntimeError("TELEGRAM_API_ID must be numeric.") from exc
    python_cmd = ".venv\\Scripts\\python.exe" if sys.platform == "win32" else ".venv/bin/python"
    if not telegram_session_file().is_file():
        raise RuntimeError(f"No local Telegram session found. Run: {python_cmd} main.py telegram-login")

    client = TelegramClient(str(TELEGRAM_SESSION), api_id, TELEGRAM_API_HASH)
    rows: list[dict[str, Any]] = []
    try:
        await client.connect()
        if not await client.is_user_authorized():
            raise RuntimeError(f"Telegram session is not authorized. Run: {python_cmd} main.py telegram-login")

        me = await client.get_me()
        account = {
            "user_id": str(_safe_get(me, "id", "")),
            "username": str(_safe_get(me, "username", "") or ""),
            "first_name": str(_safe_get(me, "first_name", "") or ""),
            "last_name": str(_safe_get(me, "last_name", "") or ""),
        }
        print("\nSigned-in Telegram API account:")
        print(f"  user_id: {account['user_id']}")
        print(f"  username: @{account['username']}" if account["username"] else "  username: (none)")
        print(f"  name: {(account['first_name'] + ' ' + account['last_name']).strip()}")

        dialogs: list[tuple[Any, Any, dict[str, Any]]] = []
        async for dialog in client.iter_dialogs(limit=1000):
            entity = _safe_get(dialog, "entity")
            if entity is None:
                continue
            is_group = bool(_safe_get(dialog, "is_group", False))
            is_channel = bool(_safe_get(dialog, "is_channel", False))
            if not (is_group or is_channel):
                continue
            data = _dialog_row(dialog, entity)
            dialogs.append((dialog, entity, data))

        if not dialogs:
            raise RuntimeError("No groups or channels are visible to this Telegram account.")

        print("\nGroups/channels visible to this account:")
        for i, (_, _, row) in enumerate(dialogs, 1):
            peer_type = "megagroup" if row["megagroup"] else ("broadcast/channel" if row["broadcast"] else ("group" if row["is_group"] else "channel"))
            print(
                f" {i:3}. {row['title']} | id={row['id']} | type={peer_type} | "
                f"entity={row['entity_class']} | last_id={row['last_message_id'] or '-'} | "
                f"last_date={row['last_message_date'] or '-'} | last_kind={row['last_message_kind'] or '-'}"
            )

        target = (group or TELEGRAM_GROUP or "").strip()
        selected: tuple[Any, Any, dict[str, Any]] | None = None
        if target:
            norm = target.casefold()
            candidates = []
            for item in dialogs:
                row = item[2]
                allowed = {row["title"].casefold(), row["username"].casefold(), row["id"], ("@" + row["username"]).casefold()}
                if norm in allowed:
                    candidates.append(item)
            if len(candidates) == 1:
                selected = candidates[0]
            elif len(candidates) > 1:
                print(f"\nConfigured target {target!r} matches multiple dialogs.")
        if selected is None:
            while True:
                answer = input("\nEnter the number of the exact product group to diagnose (or Q to quit): ").strip()
                if answer.casefold() == "q":
                    raise RuntimeError("Telegram diagnostic cancelled.")
                try:
                    idx = int(answer)
                    if 1 <= idx <= len(dialogs):
                        selected = dialogs[idx - 1]
                        break
                except ValueError:
                    pass
                print(f"Enter a number from 1 to {len(dialogs)}, or Q to quit.")

        dialog, entity, chosen = selected
        print("\nSelected target:")
        for key in ("title", "id", "entity_class", "username", "is_group", "is_channel", "megagroup", "broadcast", "unread_count", "last_message_id", "last_message_date", "last_message_kind"):
            print(f"  {key}: {chosen.get(key)}")

        migration_info: dict[str, Any] = {"migrated_from_chat_id": None, "migrated_from_max_id": None, "legacy_chat_title": "", "legacy_recent_messages": [], "error": ""}
        if bool(_safe_get(entity, "megagroup", False)):
            try:
                from telethon import functions, types
                full = await client(functions.channels.GetFullChannelRequest(entity))
                full_chat = _safe_get(full, "full_chat")
                old_id = _safe_get(full_chat, "migrated_from_chat_id")
                old_max_id = _safe_get(full_chat, "migrated_from_max_id")
                migration_info["migrated_from_chat_id"] = int(old_id) if old_id is not None else None
                migration_info["migrated_from_max_id"] = int(old_max_id) if old_max_id is not None else None
                if old_id is not None:
                    old_entity = next((c for c in (_safe_get(full, "chats", []) or []) if _safe_get(c, "id") == old_id), None)
                    if old_entity is None:
                        try:
                            old_entity = await client.get_entity(types.PeerChat(int(old_id)))
                        except Exception:
                            old_entity = None
                    if old_entity is not None:
                        migration_info["legacy_chat_title"] = str(_safe_get(old_entity, "title", "") or "")
                        try:
                            old_msgs = await client.get_messages(old_entity, limit=5)
                            if not isinstance(old_msgs, (list, tuple)):
                                old_msgs = [old_msgs] if old_msgs is not None else []
                            migration_info["legacy_recent_messages"] = [_message_row(m) for m in reversed(old_msgs) if m is not None]
                        except Exception as exc:
                            migration_info["error"] = f"Could not read legacy history: {type(exc).__name__}: {exc}"
            except Exception as exc:
                migration_info["error"] = f"Could not read migration metadata: {type(exc).__name__}: {exc}"

        # Two independent, bounded views: the dialog's latest message, and fetched messages from history.
        fetched = await client.get_messages(entity, limit=10)
        if not isinstance(fetched, (list, tuple)):
            fetched = [fetched] if fetched is not None else []
        rows = [_message_row(m) for m in fetched if m is not None]
        rows.reverse()  # chronological display
        iterator_ids = []
        async for message in client.iter_messages(entity, limit=10):
            iterator_ids.append(str(_safe_get(message, "id", "")))

        result = {
            "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "signed_in_account": account,
            "target": chosen,
            "migration": migration_info,
            "visible_group_or_channel_count": len(dialogs),
            "get_messages_returned": len(fetched),
            "iter_messages_returned": len(iterator_ids),
            "get_messages_ids_chronological": [r["message_id"] for r in rows],
            "iter_messages_ids_newest_first": iterator_ids,
            "recent_messages": rows,
            "interpretation": (
                "Only a single service message was visible in this diagnostic sample; verify the selected dialog and account access."
                if len(rows) == 1 and rows[0]["kind"] == "service"
                else "This diagnostic sample contains messages; compare the selected target ID and message/media details with the intended group."
            ),
        }

        root = Path(output_root)
        if not root.is_absolute():
            root = Path(__file__).resolve().parents[1] / root
        root.mkdir(parents=True, exist_ok=True)
        out = root / f"telegram_diagnostic_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
        out.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")

        print(f"\nFetched via get_messages: {len(fetched)}; via iter_messages: {len(iterator_ids)}")
        print("Recent messages (chronological):")
        for row in rows:
            text = re.sub(r"\s+", " ", row["caption_or_text"]).strip()
            if len(text) > 100:
                text = text[:99] + "…"
            print(
                f"  id={row['message_id']} | {row['date']} | kind={row['kind']} | "
                f"media={row['media_class'] or '-'} | file={row['filename'] or '-'} | "
                f"mime={row['mime_type'] or '-'} | grouped_id={row['grouped_id'] or '-'} | "
                f"text={text or '-'}"
            )
        print(f"\nDiagnostic JSON saved to: {out}")
        print("This command does not download media and does not call Shopify.")
        return out
    finally:
        await client.disconnect()


async def list_telegram_dialogs() -> list[dict[str, Any]]:
    from telethon import TelegramClient
    from .config import TELEGRAM_API_HASH, TELEGRAM_API_ID, TELEGRAM_SESSION, telegram_session_file

    if not TELEGRAM_API_ID or not TELEGRAM_API_HASH:
        raise RuntimeError("Enter TELEGRAM_API_ID and TELEGRAM_API_HASH in .env.")
    try:
        api_id = int(TELEGRAM_API_ID)
    except ValueError as exc:
        raise RuntimeError("TELEGRAM_API_ID must be numeric.") from exc
    if not telegram_session_file().is_file():
        raise RuntimeError("No local Telegram session found. Run telegram-login first.")

    client = TelegramClient(str(TELEGRAM_SESSION), api_id, TELEGRAM_API_HASH)
    results = []
    try:
        await client.connect()
        if not await client.is_user_authorized():
            raise RuntimeError("Telegram session is not authorized. Run telegram-login first.")

        async for dialog in client.iter_dialogs(limit=500):
            entity = _safe_get(dialog, "entity")
            if entity is None:
                continue
            is_group = bool(_safe_get(dialog, "is_group", False))
            is_channel = bool(_safe_get(dialog, "is_channel", False))
            if not (is_group or is_channel):
                continue
            row = _dialog_row(dialog, entity)
            results.append(row)
        return results
    finally:
        await client.disconnect()


def run_dialogs() -> list[dict[str, Any]]:
    dialogs = asyncio.run(list_telegram_dialogs())
    print(f"\nFound {len(dialogs)} accessible Telegram groups/channels:")
    for i, d in enumerate(dialogs, 1):
        ptype = "megagroup" if d["megagroup"] else ("channel" if d["is_channel"] else "group")
        uname = f" (@{d['username']})" if d['username'] else ""
        print(f" {i:3}. {d['title']}{uname} | ID: {d['id']} | Type: {ptype} | Unread: {d['unread_count']}")
    return dialogs


def run_diagnose(group: str | None = None, output_root: str | Path = "data/telegram_diagnostic") -> Path:
    return asyncio.run(diagnose_telegram(group, output_root))

