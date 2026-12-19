from __future__ import annotations

import re
from typing import Any

# Closed allowlist of exactly 17 SKUs
WHITE_SAPPHIRE_SKUS = (
    "218", "201", "164", "170", "224", "188", "461", "208", "168",
    "277", "175", "254", "363", "237", "260", "217", "200"
)

# O(1) membership for the hot per-row lookups in is_white_sapphire_sku / build_white_sapphire_plan_for_sku.
_WS_SKUS_SET = frozenset(WHITE_SAPPHIRE_SKUS)

WHITE_SAPPHIRE_PROVENANCE = {
    "source": "Telegram seller correction",
    "message_id": "73731",
    "date": "2025-09-18T10:09:09+00:00",
    "seller_text": (
        "some stones are white sapphire......jinko maine yellow sapphire likha hai... "
        "code numbers are......218 , 201, 164 , 170 , 224 , 188 , 461 , 208 , 168 , "
        "277 , 175 , 254 , 363 , 237 , 260 , 217 , 200 , ye sare stones white sapphire hai..."
    ),
    "reason": "Seller explicitly corrected category from Yellow Sapphire / Pukhraj to White Sapphire."
}

# Approved proposed customer-facing titles from review specification
WHITE_SAPPHIRE_TITLES: dict[str, str] = {
    "218": "Sri Lanka White Sapphire - 08.29 Carat",
    "201": "Sri Lanka White Sapphire - 06.70 Carat",
    "164": "Sri Lanka White Sapphire - 05.65 Carat",
    "170": "Sri Lanka White Sapphire - 07.47 Carat",
    "224": "Sri Lanka White Sapphire - 05.27 Carat",
    "188": "Sri Lanka White Sapphire - 07.36 Carat",
    "461": "Sri Lanka White Sapphire - 06.92 Carat",
    "208": "Sri Lanka White Sapphire - 05.76 Carat",
    "168": "Sri Lanka White Sapphire - 07.25 Carat",
    "277": "Sri Lanka White Sapphire - 08.18 Carat",
    "175": "Sri Lanka White Sapphire - 06.97 Carat",
    "254": "Sri Lanka White Sapphire - 09.45 Carat",
    "363": "Sri Lanka White Sapphire - 8.69 Carat",
    "237": "Sri Lanka White Sapphire - 06.04 Carat",
    "260": "Sri Lanka White Sapphire - 06.26 Carat",
    "217": "Sri Lanka White Sapphire - 06.86 Carat",
    "200": "Sri Lanka White Sapphire - 07.08 Carat",
}

# Expected media filenames and message IDs from inspected scan data
WHITE_SAPPHIRE_MEDIA: dict[str, dict[str, Any]] = {
    "218": {"message_ids": ["73494", "73495", "73496"], "filenames": ["218...MP4", "218..JPG", "218.JPG"], "images": 2, "videos": 1},
    "201": {"message_ids": ["73474", "73475", "73476"], "filenames": ["201...MP4", "201..JPG", "201.JPG"], "images": 2, "videos": 1},
    "164": {"message_ids": ["73434", "73435", "73436"], "filenames": ["164...MP4", "164..JPG", "164.JPG"], "images": 2, "videos": 1},
    "170": {"message_ids": ["73440", "73441", "73442"], "filenames": ["170...MP4", "170..JPG", "170.JPG"], "images": 2, "videos": 1},
    "224": {"message_ids": ["73500", "73501", "73502"], "filenames": ["224...MP4", "224..JPG", "224.JPG"], "images": 2, "videos": 1},
    "188": {"message_ids": ["73458", "73459", "73460"], "filenames": ["188...MP4", "188..JPG", "188.JPG"], "images": 2, "videos": 1},
    "461": {"message_ids": ["73722", "73723", "73724"], "filenames": ["461...MP4", "461..JPG", "461.JPG"], "images": 2, "videos": 1},
    "208": {"message_ids": ["73484", "73485", "73486"], "filenames": ["208...MP4", "208..JPG", "208.JPG"], "images": 2, "videos": 1},
    "168": {"message_ids": ["73437", "73438", "73439"], "filenames": ["168...MP4", "168..JPG", "168.JPG"], "images": 2, "videos": 1},
    "277": {"message_ids": ["73539", "73540", "73541"], "filenames": ["277...MP4", "277..JPG", "277.JPG"], "images": 2, "videos": 1},
    "175": {"message_ids": ["73446", "73447", "73448"], "filenames": ["175...MP4", "175..JPG", "175.JPG"], "images": 2, "videos": 1},
    "254": {"message_ids": ["73527", "73528", "73529"], "filenames": ["254...MP4", "254..JPG", "254.JPG"], "images": 2, "videos": 1},
    "363": {"message_ids": ["73629", "73630", "73631"], "filenames": ["363...MP4", "363..JPG", "363.JPG"], "images": 2, "videos": 1},
    "237": {"message_ids": ["73512", "73513", "73514"], "filenames": ["237...MP4", "237..JPG", "237.JPG"], "images": 2, "videos": 1},
    "260": {"message_ids": ["73533", "73534", "73535"], "filenames": ["260...MP4", "260..JPG", "260.JPG"], "images": 2, "videos": 1},
    "217": {"message_ids": ["73491", "73492", "73493"], "filenames": ["217...MP4", "217..JPG", "217.JPG"], "images": 2, "videos": 1},
    "200": {"message_ids": ["73471", "73472", "73473"], "filenames": ["200...MP4", "200..JPG", "200.JPG"], "images": 2, "videos": 1},
}


def is_white_sapphire_sku(sku: str) -> bool:
    """Check if normalized numeric SKU is in the closed 17-SKU allowlist."""
    norm = str(sku or "").strip().lstrip("'").lstrip("0") or "0"
    return norm in _WS_SKUS_SET


def normalize_white_sapphire_tags(current_tags: str | list[str]) -> str:
    """
    Remove standalone legacy 'pukhraj' or 'W-Pukhraj' tokens (case-insensitive);
    retain unrelated existing tags; ensure 'white-sapphire' and 'white-pukhraj' are present;
    preserve 'gemstone' and 'srilanka' if already present; do not duplicate tags.
    """
    if isinstance(current_tags, list):
        tag_list = [str(t).strip() for t in current_tags if str(t).strip()]
    else:
        tag_list = [t.strip() for t in str(current_tags or "").split(",") if t.strip()]

    # Filter out legacy yellow sapphire / pukhraj conflict tokens
    filtered = []
    for tag in tag_list:
        tag_lower = tag.casefold()
        if tag_lower in {"pukhraj", "w-pukhraj", "yellow sapphire", "yellow-sapphire"}:
            continue
        filtered.append(tag)

    # Required additions
    required = ["white-sapphire", "white-pukhraj"]
    result = list(filtered)
    existing_lower = {t.casefold() for t in result}
    for req in required:
        if req.casefold() not in existing_lower:
            result.append(req)
            existing_lower.add(req.casefold())

    return ", ".join(result)


def build_white_sapphire_plan_for_sku(
    sku: str,
    catalog_row: dict[str, Any],
    shopify_product: dict[str, Any] | None = None,
    media_records: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """
    Generate field-level before/after plan for one of the 17 White Sapphire SKUs.
    """
    catalog_row = catalog_row or {}
    norm = str(sku).strip().lstrip("'").lstrip("0")
    if norm not in _WS_SKUS_SET:
        raise ValueError(f"SKU {sku} is not in the 17 White Sapphire allowlist.")

    current_title = catalog_row.get("title", "")
    proposed_title = WHITE_SAPPHIRE_TITLES[norm]

    current_type = catalog_row.get("product_type", catalog_row.get("Type", ""))
    proposed_type = "White Sapphire"

    current_tags = catalog_row.get("tags", catalog_row.get("Tags", ""))
    proposed_tags = normalize_white_sapphire_tags(current_tags)

    handle = catalog_row.get("handle", catalog_row.get("Handle", ""))

    expected_media = WHITE_SAPPHIRE_MEDIA.get(norm, {})

    # Evaluate live Shopify matching
    status = "READY_FOR_17_SKU_CORRECTION"
    reason = "Verified single CSV row and 17-SKU correction rules applied."

    if not catalog_row:
        status = "SKIPPED_NOT_IN_CATALOGUE"
        reason = "SKU not found in catalogue CSV."
    elif not shopify_product:
        status = "BLOCKED_LIVE_DATA_MISMATCH"
        reason = "Shopify product not synced or not found for this SKU."
    else:
        # Check for ambiguity in Shopify variants
        variants = shopify_product.get("variants", [])
        if isinstance(variants, dict):
            variants = variants.get("nodes", [])
        matching_variants = [
            v for v in variants
            if str(v.get("sku", "")).strip().lstrip("'").lstrip("0") == norm
        ]
        if len(matching_variants) == 0:
            status = "BLOCKED_LIVE_DATA_MISMATCH"
            reason = f"No live Shopify variant has SKU {sku}."
        elif len(matching_variants) > 1:
            status = "BLOCKED_DUPLICATE_SKU"
            reason = f"Multiple live Shopify variants have SKU {sku}."

    return {
        "sku": norm,
        "raw_sku": catalog_row.get("sku", catalog_row.get("Variant SKU", sku)),
        "handle": handle,
        "provenance": WHITE_SAPPHIRE_PROVENANCE,
        "status": status,
        "status_reason": reason,
        "changes": {
            "title": {
                "before": current_title,
                "after": proposed_title,
                "changed": current_title != proposed_title,
            },
            "product_type": {
                "before": current_type,
                "after": proposed_type,
                "changed": current_type.casefold() != proposed_type.casefold(),
            },
            "tags": {
                "before": current_tags,
                "after": proposed_tags,
                "changed": current_tags != proposed_tags,
            },
            "handle": {
                "before": handle,
                "after": handle,
                "changed": False,  # MUST NEVER CHANGE
            },
            "price": {"changed": False, "note": "Strictly unchanged"},
            "inventory": {"changed": False, "note": "Strictly unchanged"},
            "variants": {"changed": False, "note": "Strictly unchanged"},
            "vendor": {"changed": False, "note": "Strictly unchanged"},
            "status": {"changed": False, "note": "Strictly unchanged"},
        },
        "media_bundle": expected_media,
        "is_sku_363_special_case": norm == "363",
    }
