from __future__ import annotations

import csv
import json
import re
import zipfile
from collections import Counter, defaultdict
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

# Labels in this group typically look like "YELLOW SAPPHIRE, 2312" or
# "RED CORAL , 02". Anchor the SKU at the end so correction messages that
# mention many numbers are not mistaken for product labels.
_PRODUCT_LABEL_RE = re.compile(
    r"^\s*(?P<name>.+?[A-Za-z].*?)(?:\s*[,;:–—-]\s*|\s+)(?P<sku>\d{1,12})\s*[.,;:]*\s*$",
    re.IGNORECASE,
)
_FILENAME_SKU_RE = re.compile(r"^\s*(?P<sku>\d{1,12})(?=[^0-9]|$)")
_DIGITS_RE = re.compile(r"\d+")


def _truthy(value: Any) -> bool:
    return str(value or "").strip().casefold() in {"true", "1", "yes", "y"}


def normalize_sku(value: str) -> str:
    value = str(value or "").strip()
    if not value.isdigit():
        return ""
    # Normalize leading zeros only for comparison; retain source spellings in output.
    return str(int(value))


_GEMSTONE_TERMS = (
    "white sapphire", "yellow sapphire", "blue sapphire", "star ruby", "white zircon",
    "blue zircon", "red coral", "white coral", "black pearl", "white pearl",
    "hessonite", "turquoise", "firoza", "emerald", "sapphire", "ruby", "topaz",
    "gomed", "opal", "lajward", "hakik", "cat's eye", "cats eye",
)


@lru_cache(maxsize=8192)
def parse_correction_note(text: str) -> dict[str, Any] | None:
    value = re.sub(r"\s+", " ", str(text or "")).strip()
    lower = value.casefold()
    numbers = _DIGITS_RE.findall(value)
    if len(value) < 80 or len(numbers) < 5 or not re.search(r"\bcode\b", lower):
        return None
    if not re.search(r"\b(?:stones?|these|all|correct|actually|labelled|written|sapphire)\b", lower):
        return None
    occurrences: list[tuple[int, int, str]] = []
    occupied: list[tuple[int, int]] = []
    # Match longer gemstone terms first, so "white sapphire" is not reduced to "sapphire".
    for term in sorted(_GEMSTONE_TERMS, key=len, reverse=True):
        for match in re.finditer(re.escape(term), lower):
            span = (match.start(), match.end())
            if any(span[0] < end and span[1] > start for start, end in occupied):
                continue
            occupied.append(span)
            occurrences.append((match.start(), match.end(), term))
    if not occurrences:
        return None
    # The destination type is taken from the final gemstone term in the note,
    # matching messages such as "... code numbers are ... these stones are white sapphire".
    occurrences.sort(key=lambda item: item[0])
    target = occurrences[-1][2]
    sku_values = []
    for number in numbers:
        normalized = normalize_sku(number)
        if normalized and normalized not in {normalize_sku(x) for x in sku_values}:
            sku_values.append(number)
    return {
        "source_text": value,
        "override_product_type": target.upper(),
        "sku_values_raw": sku_values,
        "sku_values_norm": [normalize_sku(x) for x in sku_values],
    }


@lru_cache(maxsize=8192)
def parse_product_label(text: str) -> dict[str, str] | None:
    raw_text = str(text or "").strip()
    if not raw_text or len(raw_text) > 300:
        return None
    if parse_correction_note(raw_text):
        return None

    value = re.sub(r"\s+", " ", raw_text).strip()
    match = _PRODUCT_LABEL_RE.fullmatch(value)

    # If no full match and multi-line, test first line
    if not match and "\n" in raw_text:
        first_line = re.sub(r"\s+", " ", raw_text.splitlines()[0]).strip()
        match = _PRODUCT_LABEL_RE.fullmatch(first_line)

    # If no match, test if there is a prefix delimiter like "NAME, SKU - 8.75 Carat"
    if not match:
        first_part = re.split(r"\s+[-–—]\s+", value)[0].strip()
        if first_part and first_part != value:
            match = _PRODUCT_LABEL_RE.fullmatch(first_part)

    if not match:
        return None

    name = match.group("name").strip(" ,;:-–—.")
    sku = match.group("sku")
    # Avoid long explanatory messages or captions whose "name" still contains
    # several unrelated numeric codes or sentences.
    if not name or not re.search(r"[A-Za-z]", name):
        return None
    if _DIGITS_RE.findall(name):
        return None
    if len(name) > 70 or len(name.split()) > 5:
        return None
    return {"label_text": value, "product_type": name, "sku_raw": sku, "sku_norm": normalize_sku(sku)}


def filename_sku(filename: str) -> str:
    stem = Path(str(filename or "")).stem
    match = _FILENAME_SKU_RE.match(stem)
    return match.group("sku") if match else ""


def normalize_catalogue_sku(value: str) -> str:
    value = str(value or "").strip().lstrip("'").replace("\u200b", "")
    compact = re.sub(r"\s+", "", value).upper()
    if compact.isdigit():
        return compact.lstrip("0") or "0"
    return re.sub(r"[^A-Z0-9]", "", compact)


def read_catalogue_index(path: Path | None) -> dict[str, list[dict[str, str]]]:
    if path is None or not path.is_file():
        return {}
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    index: dict[str, dict[str, dict[str, str]]] = defaultdict(dict)
    for row in rows:
        sku = row.get("Variant SKU", row.get("SKU", row.get("sku", "")))
        normalized = normalize_catalogue_sku(sku)
        handle = str(row.get("Handle", "") or "").strip()
        if not normalized or not handle:
            continue
        if handle not in index[normalized]:
            index[normalized][handle] = {
                "handle": handle,
                "title": str(row.get("Title", "") or "").strip(),
                "sku": str(sku or "").strip(),
                "type": str(row.get("Type", row.get("Product Category", "")) or "").strip(),
            }
    return {sku: list(items.values()) for sku, items in index.items()}


def read_messages(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    for r in rows:
        if "text" not in r and "caption_text" in r:
            r["text"] = r["caption_text"]
        if "has_media" not in r:
            r["has_media"] = "True"
    rows.sort(key=lambda r: (r.get("date", ""), r.get("source_chat_id", ""), int(r.get("message_id", "0") or 0)))
    return rows


def map_media_records(rows: list[dict[str, str]], catalogue_index: dict[str, list[dict[str, str]]] | None = None) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any], list[dict[str, Any]]]:
    media_items: list[dict[str, Any]] = []
    active_label: dict[str, str] | None = None
    active_source_id = ""
    correction_notes: list[dict[str, Any]] = []
    correction_overrides: dict[str, dict[str, str]] = {}
    for row in rows:
        correction = parse_correction_note(str(row.get("text", "") or ""))
        if correction:
            correction_row = {
                "source_chat_id": str(row.get("source_chat_id", "")),
                "message_id": str(row.get("message_id", "")),
                "date": str(row.get("date", "")),
                "override_product_type": correction["override_product_type"],
                "sku_values_raw": ";".join(correction["sku_values_raw"]),
                "sku_values_norm": ";".join(correction["sku_values_norm"]),
                "note_text": correction["source_text"],
            }
            correction_notes.append(correction_row)
            for sku_raw, sku_norm in zip(correction["sku_values_raw"], correction["sku_values_norm"]):
                correction_overrides[sku_norm] = {
                    "sku_raw": sku_raw,
                    "product_type": correction["override_product_type"],
                    "message_id": correction_row["message_id"],
                }

    def add_media(row: dict[str, str], label: dict[str, str] | None, filename_code: str, status: str, reason: str) -> None:
        caption = str(row.get("text", "") or "").strip()
        direct = parse_product_label(caption)
        proposed = (direct or {}).get("sku_raw", "") or (label or {}).get("sku_raw", "") or filename_code
        proposed_norm = normalize_sku(proposed)
        direct_norm = (direct or {}).get("sku_norm", "")
        context_norm = (label or {}).get("sku_norm", "")
        filename_norm = normalize_sku(filename_code)
        final_status = status
        final_reason = reason
        if direct and filename_code and direct_norm != filename_norm:
            final_status = "review_caption_filename_conflict"
            final_reason = f"Caption SKU {direct['sku_raw']} differs from filename SKU {filename_code}."
        elif label and filename_code and context_norm != filename_norm:
            final_status = "review_context_filename_conflict"
            final_reason = f"Nearby standalone label SKU {label['sku_raw']} differs from filename SKU {filename_code}."
            proposed = filename_code
            proposed_norm = filename_norm
        elif direct and filename_code and direct_norm == filename_norm:
            final_status = "high_caption_filename_agreement"
            final_reason = "Product caption and filename SKU agree."
        elif direct and not filename_code:
            final_status = "high_caption_direct_media"
            final_reason = "Product label and media are in the same Telegram message; filename has no SKU."
        elif label and filename_code and context_norm == filename_norm:
            final_status = "high_sequence_filename_agreement"
            final_reason = "Filename SKU agrees with the preceding standalone product label."
        elif label and not filename_code:
            final_status = "review_context_only_no_filename_sku"
            final_reason = "Media follows a product label but the filename contains no readable SKU."
        elif filename_code:
            final_status = "medium_filename_only_candidate"
            final_reason = "Numeric SKU-like prefix found in filename; no matching product label in this message block."
            proposed = filename_code
            proposed_norm = filename_norm
        else:
            final_status = "unmatched_no_sku_evidence"
            final_reason = "Neither the media caption, active label nor filename yielded a product SKU."
            proposed = ""
            proposed_norm = ""
        media_items.append({
            "source_chat_id": str(row.get("source_chat_id", "")),
            "source_chat_title": str(row.get("source_chat_title", "")),
            "history_source": str(row.get("history_source", "")),
            "message_id": str(row.get("message_id", "")),
            "date": str(row.get("date", "")),
            "message_kind": str(row.get("message_kind", "")),
            "media_container": str(row.get("media_container", "")),
            "caption_text": caption,
            "caption_product_type": (direct or {}).get("product_type", "") or (label or {}).get("product_type", ""),
            "correction_override_product_type": correction_overrides.get(proposed_norm, {}).get("product_type", ""),
            "correction_override_message_id": correction_overrides.get(proposed_norm, {}).get("message_id", ""),
            "caption_sku_raw": (direct or {}).get("sku_raw", ""),
            "context_label_message_id": (label or {}).get("message_id", ""),
            "context_label_text": (label or {}).get("label_text", ""),
            "filename": str(row.get("filename", "")),
            "filename_sku_raw": filename_code,
            "proposed_sku_raw": proposed,
            "proposed_sku_norm": proposed_norm,
            "grouped_id": str(row.get("grouped_id", "")),
            "group_size": str(row.get("group_size", "")),
            "mime_type": str(row.get("mime_type", "")),
            "size_bytes": str(row.get("size_bytes", "")),
            "width": str(row.get("width", "")),
            "height": str(row.get("height", "")),
            "duration_seconds": str(row.get("duration_seconds", "")),
            "assignment_status": final_status,
            "evidence": final_reason,
        })

    for row in rows:
        row_source_id = str(row.get("source_chat_id", ""))
        if active_source_id and row_source_id != active_source_id:
            active_label = None
        active_source_id = row_source_id
        text = str(row.get("text", "") or "").strip()
        media = _truthy(row.get("has_media"))
        direct = parse_product_label(text)
        file_code = filename_sku(str(row.get("filename", "")))

        if direct:
            label = {**direct, "message_id": str(row.get("message_id", ""))}
            if media:
                # Direct caption + media is a self-contained product post.
                add_media(row, None, file_code, "", "")
                # Preserve context for any immediately following sibling files with the same SKU,
                # but only filenames agreeing with this SKU can attach automatically.
                active_label = label
            else:
                active_label = label
            continue

        if text:
            # A non-product text message (such as the correction note) closes the prior block.
            active_label = None
            if media:
                # If a file has a non-product caption but filename encodes a SKU, preserve the
                # filename as a reviewable candidate instead of using the explanatory text.
                add_media(row, None, file_code, "", "")
            continue

        if media:
            add_media(row, active_label, file_code, "", "")
            # Keep context through a run of matching media. A mismatching filename is flagged
            # and does not receive a high-confidence association.

    # Mark repeated filename+size combinations for inspection; don't delete/dedupe them without
    # a content hash, since different files can share a name and byte size.
    dupes: dict[tuple[str, str, str], list[int]] = defaultdict(list)
    for index, item in enumerate(media_items):
        if item["filename"] and item["size_bytes"]:
            dupes[(item["source_chat_id"], item["filename"].casefold(), item["size_bytes"])].append(index)
    for indices in dupes.values():
        if len(indices) > 1:
            for index in indices:
                media_items[index]["duplicate_filename_size_candidate"] = "true"
    for item in media_items:
        item.setdefault("duplicate_filename_size_candidate", "false")

    groups_map: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in media_items:
        if item["proposed_sku_norm"]:
            groups_map[item["proposed_sku_norm"]].append(item)

    groups: list[dict[str, Any]] = []
    catalogue_index = catalogue_index or {}
    for sku_norm, items in sorted(groups_map.items(), key=lambda kv: (int(kv[0]) if kv[0].isdigit() else 10**20, kv[0])):
        labels = []
        raw_skus = []
        for item in items:
            if item["caption_product_type"]:
                labels.append(item["caption_product_type"])
            if item["proposed_sku_raw"]:
                raw_skus.append(item["proposed_sku_raw"])
        label_counts = Counter(labels)
        category_names = list(label_counts)
        statuses = Counter(item["assignment_status"] for item in items)
        correction_override = correction_overrides.get(sku_norm, {})
        image_count = sum(1 for item in items if item["mime_type"].lower().startswith("image/") or item["message_kind"] in {"photo", "document_image"})
        video_count = sum(1 for item in items if item["mime_type"].lower().startswith("video/") or item["message_kind"] in {"document_video", "video_note"})
        evidence_conflict = any(s.startswith("review_") for s in statuses) or len(category_names) > 1
        catalogue_matches = catalogue_index.get(sku_norm, [])
        if len(catalogue_matches) == 1:
            catalogue_status = "unique_catalogue_match"
        elif len(catalogue_matches) > 1:
            catalogue_status = "catalogue_sku_conflict"
        else:
            catalogue_status = "not_found_in_catalogue"
        if catalogue_status == "catalogue_sku_conflict":
            status = "review_catalogue_sku_conflict"
        elif correction_override:
            status = "review_correction_override"
        elif evidence_conflict:
            status = "review_evidence_conflict"
        elif catalogue_status == "not_found_in_catalogue":
            status = "SKIPPED_NOT_IN_CATALOGUE"
        else:
            status = "candidate_ready_for_catalogue_check"
        groups.append({
            "sku_norm": sku_norm,
            "sku_raw_variants": ";".join(sorted(set(raw_skus), key=lambda x: (len(x), x))),
            "product_type_candidates": "; ".join(category_names),
            "correction_override_product_type": correction_override.get("product_type", ""),
            "correction_override_message_id": correction_override.get("message_id", ""),
            "effective_product_type_candidate": correction_override.get("product_type", "") or (category_names[0] if len(category_names) == 1 else ""),
            "product_type_label_count": len(category_names),
            "media_count": len(items),
            "image_count": image_count,
            "video_count": video_count,
            "other_media_count": len(items) - image_count - video_count,
            "caption_filename_agreement_count": statuses.get("high_caption_filename_agreement", 0),
            "sequence_filename_agreement_count": statuses.get("high_sequence_filename_agreement", 0),
            "caption_direct_media_count": statuses.get("high_caption_direct_media", 0),
            "filename_only_candidate_count": statuses.get("medium_filename_only_candidate", 0),
            "conflict_count": sum(v for k, v in statuses.items() if k.startswith("review_")),
            "unmatched_count": statuses.get("unmatched_no_sku_evidence", 0),
            "total_reported_bytes": sum(int(item["size_bytes"]) for item in items if str(item["size_bytes"]).isdigit()),
            "filenames": ";".join(item["filename"] for item in items if item["filename"]),
            "message_ids": ";".join(f"{item['source_chat_id']}:{item['message_id']}" for item in items),
            "grouped_ids": ";".join(sorted({item["grouped_id"] for item in items if item["grouped_id"]})),
            "assignment_statuses": ";".join(f"{k}:{v}" for k, v in sorted(statuses.items())),
            "catalogue_match_status": catalogue_status,
            "catalogue_product_count": len(catalogue_matches),
            "catalogue_handles": ";".join(item["handle"] for item in catalogue_matches),
            "catalogue_titles": " | ".join(item["title"] for item in catalogue_matches),
            "catalogue_types": " | ".join(item["type"] for item in catalogue_matches),
            "shopify_update": "not_performed",
            "group_status": status,
        })

    summary = {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "message_records": len(rows),
        "media_records": len(media_items),
        "product_label_messages": sum(1 for row in rows if parse_product_label(row.get("text", ""))),
        "sku_groups": len(groups),
        "correction_note_messages": len(correction_notes),
        "sku_groups_with_correction_overrides": sum(1 for group in groups if group.get("correction_override_product_type")),
        "groups_with_unique_catalogue_match": sum(1 for group in groups if group.get("catalogue_match_status") == "unique_catalogue_match"),
        "groups_with_catalogue_sku_conflict": sum(1 for group in groups if group.get("catalogue_match_status") == "catalogue_sku_conflict"),
        "groups_not_found_in_catalogue": sum(1 for group in groups if group.get("catalogue_match_status") == "not_found_in_catalogue"),
        "media_items_with_sku_candidate": sum(1 for item in media_items if item["proposed_sku_norm"]),
        "high_caption_filename_agreement": sum(1 for item in media_items if item["assignment_status"] == "high_caption_filename_agreement"),
        "high_sequence_filename_agreement": sum(1 for item in media_items if item["assignment_status"] == "high_sequence_filename_agreement"),
        "high_caption_direct_media": sum(1 for item in media_items if item["assignment_status"] == "high_caption_direct_media"),
        "medium_filename_only_candidate": sum(1 for item in media_items if item["assignment_status"] == "medium_filename_only_candidate"),
        "review_required_items": sum(1 for item in media_items if item["assignment_status"].startswith("review_")),
        "groups_requiring_review": sum(1 for group in groups if str(group.get("group_status", "")).startswith("review_")),
        "groups_ready_for_catalogue_check": sum(1 for group in groups if group.get("group_status") == "candidate_ready_for_catalogue_check"),
        "unmatched_items": sum(1 for item in media_items if item["assignment_status"] == "unmatched_no_sku_evidence"),
        "duplicate_filename_size_candidates": sum(1 for item in media_items if item["duplicate_filename_size_candidate"] == "true"),
        "safety_note": "This is a proposal report only. It does not connect to Shopify, upload media, or change products. SKU candidates still need catalogue uniqueness checks.",
    }
    return media_items, groups, summary, correction_notes


def write_mapping_report(input_csv: str | Path, output_dir: str | Path | None = None, catalogue_csv: str | Path | None = None) -> Path:
    input_path = Path(input_csv).expanduser().resolve()
    if not input_path.is_file():
        raise FileNotFoundError(f"Messages CSV not found: {input_path}")
    records = read_messages(input_path)
    if catalogue_csv is None:
        default_catalogue = Path(__file__).resolve().parents[1] / "data" / "source" / "Kanak Products - Products.csv"
        if not default_catalogue.is_file():
            # Try workspace root if running from child
            ws_cat = Path(__file__).resolve().parents[1] / "Kanak Products - Products.csv"
            default_catalogue = ws_cat if ws_cat.is_file() else default_catalogue
        catalogue_path = default_catalogue if default_catalogue.is_file() else None
    else:
        catalogue_path = Path(catalogue_csv).expanduser().resolve()
    catalogue_index = read_catalogue_index(catalogue_path)
    media, groups, summary, correction_notes = map_media_records(records, catalogue_index)
    summary["catalogue_csv"] = str(catalogue_path) if catalogue_path else "not_supplied"
    if output_dir:
        out = Path(output_dir).expanduser().resolve()
    else:
        out = input_path.parent / "media_mapping_proposal"
    out.mkdir(parents=True, exist_ok=True)
    
    timestamp = summary["generated_at"]

    # Strict separation according to Section 5 & Section 11:
    # 1. Active catalogue groups: only those with a catalogue match
    # 2. Skipped groups: not found in CSV (strictly excluded from product_media_groups.csv)
    # 3. Ambiguous groups: conflicts / duplicate SKUs
    # 4. Unmatched media: media items without any candidate SKU
    if catalogue_path:
        active_groups = [g for g in groups if g.get("catalogue_match_status") != "not_found_in_catalogue"]
        skipped_groups = [g for g in groups if g.get("catalogue_match_status") == "not_found_in_catalogue"]
        ambiguous_groups = [g for g in groups if g.get("catalogue_match_status") == "catalogue_sku_conflict" or str(g.get("group_status", "")).startswith("review_")]
    else:
        active_groups = groups
        skipped_groups = []
        ambiguous_groups = [g for g in groups if str(g.get("group_status", "")).startswith("review_")]

    unmatched_media = [m for m in media if m.get("assignment_status") == "unmatched_no_sku_evidence"]

    media_fields = list(media[0].keys()) if media else ["source_chat_id", "message_id", "filename", "proposed_sku_norm", "assignment_status"]
    group_fields = list(groups[0].keys()) if groups else ["sku_norm", "media_count", "group_status"]
    
    # 1. correction_overrides.csv
    with (out / "correction_overrides.csv").open("w", newline="", encoding="utf-8-sig") as handle:
        fields = ["source_chat_id", "message_id", "date", "override_product_type", "sku_values_raw", "sku_values_norm", "note_text"]
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(correction_notes)

    # 2. media_items.csv
    with (out / "media_items.csv").open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=media_fields)
        writer.writeheader()
        writer.writerows(media)

    # 3. product_media_groups.csv (Active queue only)
    with (out / "product_media_groups.csv").open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=group_fields)
        writer.writeheader()
        writer.writerows(active_groups)

    # 4. skipped_not_in_catalogue.csv (Dedicated audit record)
    skipped_fields = ["sku_norm", "sku_raw_variants", "media_count", "image_count", "video_count", "filenames", "message_ids", "reason", "action_eligibility", "timestamp"]
    with (out / "skipped_not_in_catalogue.csv").open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=skipped_fields)
        writer.writeheader()
        for g in skipped_groups:
            writer.writerow({
                "sku_norm": g["sku_norm"],
                "sku_raw_variants": g["sku_raw_variants"],
                "media_count": g["media_count"],
                "image_count": g["image_count"],
                "video_count": g["video_count"],
                "filenames": g["filenames"],
                "message_ids": g["message_ids"],
                "reason": "SKIPPED_NOT_IN_CATALOGUE",
                "action_eligibility": "INELIGIBLE_FOR_APPLY",
                "timestamp": timestamp,
            })

    # 5. ambiguous_matches.csv
    ambiguous_fields = ["sku_norm", "sku_raw_variants", "catalogue_product_count", "catalogue_handles", "catalogue_titles", "media_count", "filenames", "message_ids", "reason", "action_eligibility", "timestamp"]
    with (out / "ambiguous_matches.csv").open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=ambiguous_fields)
        writer.writeheader()
        for g in ambiguous_groups:
            writer.writerow({
                "sku_norm": g["sku_norm"],
                "sku_raw_variants": g["sku_raw_variants"],
                "catalogue_product_count": g.get("catalogue_product_count", 0),
                "catalogue_handles": g.get("catalogue_handles", ""),
                "catalogue_titles": g.get("catalogue_titles", ""),
                "media_count": g["media_count"],
                "filenames": g["filenames"],
                "message_ids": g["message_ids"],
                "reason": g.get("group_status", "BLOCKED_DUPLICATE_SKU"),
                "action_eligibility": "BLOCKED_FROM_APPLY",
                "timestamp": timestamp,
            })

    # 6. unmatched_media.csv
    unmatched_fields = ["source_chat_id", "message_id", "date", "filename", "mime_type", "caption_text", "assignment_status", "evidence", "timestamp"]
    with (out / "unmatched_media.csv").open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=unmatched_fields)
        writer.writeheader()
        for m in unmatched_media:
            writer.writerow({
                "source_chat_id": m.get("source_chat_id", ""),
                "message_id": m.get("message_id", ""),
                "date": m.get("date", ""),
                "filename": m.get("filename", ""),
                "mime_type": m.get("mime_type", ""),
                "caption_text": m.get("caption_text", ""),
                "assignment_status": m.get("assignment_status", "unmatched_no_sku_evidence"),
                "evidence": m.get("evidence", "No SKU detected"),
                "timestamp": timestamp,
            })

    # 7. summary.json
    summary["active_catalogue_groups"] = len(active_groups)
    summary["skipped_not_in_catalogue_groups"] = len(skipped_groups)
    summary["ambiguous_groups"] = len(ambiguous_groups)
    summary["unmatched_media_items"] = len(unmatched_media)
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    # 8. mapping_report.md and report.md
    counts = Counter(item["assignment_status"] for item in media)
    lines = [
        "# Telegram media mapping proposal", "",
        f"- Source records: **{summary['message_records']:,}**",
        f"- Media records: **{summary['media_records']:,}**",
        f"- Product-label messages: **{summary['product_label_messages']:,}**",
        f"- SKU candidate groups total: **{summary['sku_groups']:,}**",
        f"- Active catalogue groups (in product_media_groups.csv): **{len(active_groups):,}**",
        f"- Groups with unique catalogue match: **{summary.get('groups_with_unique_catalogue_match', 0):,}**",
        f"- Groups with conflicting catalogue SKUs: **{summary.get('groups_with_catalogue_sku_conflict', 0):,}**",
        f"- **SKIPPED_NOT_IN_CATALOGUE** groups (excluded from apply queue): **{len(skipped_groups):,}**",
        f"- Groups requiring review for any reason: **{summary.get('groups_requiring_review', 0):,}**",
        f"- Groups ready for catalogue verification: **{summary.get('groups_ready_for_catalogue_check', 0):,}**",
        f"- Correction-note messages: **{summary.get('correction_note_messages', 0):,}**",
        f"- SKU groups covered by correction overrides: **{summary.get('sku_groups_with_correction_overrides', 0):,}**", "",
        "## Absolute Rule for Unmatched Products", "",
        f"**{len(skipped_groups)}** candidate product groups were identified in Telegram but not found in the supplied catalogue CSV. "
        "Per strict system requirements, these groups are **excluded from the active product enrichment queue** and will **never be uploaded or applied to Shopify**. "
        "They are logged in `skipped_not_in_catalogue.csv` for audit purposes only.", "",
        "## Assignment evidence", "",
        "| Evidence/status | Media messages |", "|---|---:|",
    ]
    for key, count in sorted(counts.items()):
        lines.append(f"| `{key}` | {count:,} |")
    lines += [
        "", "## Important limitations", "",
        "- This is a SKU/media mapping proposal, not a final product assignment.",
        "- Filename-only matches must be checked against the product catalogue and unique SKU rules.",
        "- Catalogue counts use normalized SKU values; duplicate SKU products are flagged rather than selected automatically.",
        "- SKU groups with category conflicts or context/filename mismatches require review.",
        "- Repeated filename+size combinations are flagged, not automatically deleted.",
        "- No media binaries were downloaded and no Shopify changes were made.",
        "", "## Generated Files", "",
        "- `media_items.csv`: one row per media message with match evidence.",
        "- `product_media_groups.csv`: grouped view of active catalogue matches only.",
        "- `skipped_not_in_catalogue.csv`: audit log of Telegram SKU groups absent from CSV (ineligible for apply).",
        "- `ambiguous_matches.csv`: duplicate SKU conflicts and ambiguous items (blocked from automatic apply).",
        "- `unmatched_media.csv`: media items with no detected SKU candidate.",
        "- `correction_overrides.csv`: long correction notes and the SKU/category overrides extracted from them.",
        "- `summary.json`: machine-readable totals.",
        "- `mapping_report.md` / `report.md`: human-readable report.",
    ]
    report_content = "\n".join(lines) + "\n"
    (out / "report.md").write_text(report_content, encoding="utf-8")
    (out / "mapping_report.md").write_text(report_content, encoding="utf-8")

    archive = out / "telegram_media_mapping_proposal.zip"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name in (
            "report.md", "mapping_report.md", "summary.json", "media_items.csv",
            "product_media_groups.csv", "skipped_not_in_catalogue.csv",
            "ambiguous_matches.csv", "unmatched_media.csv", "correction_overrides.csv"
        ):
            if (out / name).is_file():
                zf.write(out / name, arcname=name)
    return out


def latest_messages_csv(root: str | Path) -> Path:
    """Newest messages.csv under `root` (falling back to media_items.csv). Never searches above `root`:
    climbing to the project's parent folders made rglob walk data/media (thousands of files) or an unrelated drive."""
    root_path = Path(root).expanduser().resolve()
    for name in ("messages.csv", "media_items.csv"):
        candidates = [p for p in root_path.rglob(name) if p.is_file()] if root_path.is_dir() else []
        if candidates:
            return max(candidates, key=lambda p: p.stat().st_mtime)
    raise FileNotFoundError(f"No messages.csv or media_items.csv found under {root_path}. Run telegram-inspect first, or pass --input.")


# Statuses whose SKU evidence is self-consistent (caption agrees with filename, direct caption+media, or
# filename agrees with the preceding product label). Safer to auto-apply than review_*/medium_* variants.
HIGH_CONFIDENCE_STATUSES = (
    "high_caption_filename_agreement",
    "high_caption_direct_media",
    "high_sequence_filename_agreement",
)


def latest_media_items_csv(root: str | Path) -> Path:
    """Newest media_items.csv produced by `telegram-map` under `root`."""
    root_path = Path(root).expanduser().resolve()
    candidates = [p for p in root_path.rglob("media_items.csv") if p.is_file()] if root_path.is_dir() else []
    if not candidates:
        raise FileNotFoundError(f"No media_items.csv found under {root_path}. Run: python main.py telegram-map")
    return max(candidates, key=lambda p: p.stat().st_mtime)


def apply_mapping_proposal(
    proposal_csv: str | Path,
    statuses: list[str] | tuple[str, ...] | None = None,
    commit: bool = False,
    expand_groups: bool = False,
) -> dict[str, int]:
    """Copy proposed SKUs from the offline `telegram-map` proposal into the local telegram_media index.

    Only rows whose `assignment_status` is in `statuses` (default: the high-confidence set) and whose
    proposed SKU exists in the catalogue are considered. With `expand_groups=True`, sibling album files
    (same Telegram `grouped_id`) that carry no direct evidence but whose directly-evidenced album-mates
    all agree on one catalogue SKU inherit that SKU. An existing, *different* mapping is never
    overwritten — it is reported as a conflict. Local database only; no Shopify writes. Dry-run unless
    `commit=True`. Re-running is idempotent.
    """
    from .catalog import catalog_sku_index
    from .db import connect, log

    status_set = frozenset(statuses or HIGH_CONFIDENCE_STATUSES)
    path = Path(proposal_csv)
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))

    sku_index = catalog_sku_index()

    # Album consensus: when every directly-evidenced (high-confidence) file in one Telegram album points
    # at the same catalogue SKU, sibling files that only have a context label can safely inherit it.
    album_skus: dict[tuple[str, str], set[str]] = defaultdict(set)
    if expand_groups:
        for row in rows:
            if str(row.get("assignment_status", "")).strip() not in status_set:
                continue
            chat_key = str(row.get("source_chat_id", "")).strip()
            grouped_id = str(row.get("grouped_id", "")).strip()
            proposed = str(row.get("proposed_sku_norm", "")).strip()
            if chat_key and grouped_id and proposed in sku_index:
                album_skus[(chat_key, grouped_id)].add(proposed)
    consensus = {key: next(iter(skus)) for key, skus in album_skus.items() if len(skus) == 1}

    pending: list[tuple[int, str, str, str]] = []  # (match_count, proposed, chat_key, message_id)
    counts: Counter[str] = Counter()
    for row in rows:
        status = str(row.get("assignment_status", "")).strip()
        proposed = str(row.get("proposed_sku_norm", "")).strip()
        chat_key = str(row.get("source_chat_id", "")).strip()
        message_id = str(row.get("message_id", "")).strip()
        grouped_id = str(row.get("grouped_id", "")).strip()
        from_group = False
        if status in status_set:
            pass
        elif expand_groups and grouped_id and (chat_key, grouped_id) in consensus:
            inherited = consensus[(chat_key, grouped_id)]
            if proposed and proposed != inherited:
                counts["skipped_group_conflict"] += 1
                continue
            proposed = inherited
            from_group = True
        else:
            counts["skipped_status"] += 1
            continue
        if not proposed or not chat_key or not message_id:
            counts["skipped_incomplete"] += 1
            continue
        if proposed not in sku_index:
            counts["not_in_catalogue"] += 1
            continue
        if from_group:
            counts["expanded_group"] += 1
        pending.append((len(sku_index[proposed]), proposed, chat_key, message_id))

    with connect() as conn:
        for match_count, proposed, chat_key, message_id in pending:
            current = conn.execute(
                "SELECT sku_norm FROM telegram_media WHERE chat_key=? AND message_id=?",
                (chat_key, message_id),
            ).fetchone()
            if current is None:
                counts["not_in_db"] += 1
                continue
            existing = current["sku_norm"]
            if existing == proposed:
                counts["already_mapped"] += 1
                continue
            if existing:
                counts["conflict_kept"] += 1
                continue
            counts["to_map"] += 1
            if commit:
                conn.execute(
                    "UPDATE telegram_media SET sku_norm=?, sku_match_count=? WHERE chat_key=? AND message_id=?",
                    (proposed, match_count, chat_key, message_id),
                )
                counts["mapped"] += 1

    if commit:
        log("telegram_mapping_apply",
            f"Mapped {counts['mapped']} Telegram media row(s) from {path.name}.",
            context={"proposal": str(path), "mapped": counts["mapped"], "conflicts": counts["conflict_kept"],
                     "not_in_db": counts["not_in_db"], "expand_groups": expand_groups, "statuses": sorted(status_set)})
    return dict(counts)