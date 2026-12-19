from __future__ import annotations
import json
import re
from collections import Counter
from typing import Any
from .catalog import get_catalog_items, normalize_sku
from .db import connect
from .gems import build_product_copy, BRAND


from .white_sapphire import (
    WHITE_SAPPHIRE_SKUS,
    WHITE_SAPPHIRE_TITLES,
    WHITE_SAPPHIRE_PROVENANCE,
    WHITE_SAPPHIRE_MEDIA,
    normalize_white_sapphire_tags,
    build_white_sapphire_plan_for_sku,
    is_white_sapphire_sku,
)


def _safe_json(value: str, fallback: Any):
    try:
        return json.loads(value)
    except (ValueError, TypeError):
        return fallback

def get_skipped_not_in_catalogue_rows() -> list[dict[str, Any]]:
    """Read skipped candidate groups that were excluded because they are not in the catalogue CSV."""
    import csv
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    candidates = []
    for base in (root / "data" / "telegram_inspection", root / "telegram_media_mapping_proposal"):
        if base.is_dir():
            candidates.extend(p for p in base.rglob("skipped_not_in_catalogue.csv") if p.is_file())
    if not candidates:
        return []
    csv_path = max(candidates, key=lambda p: p.stat().st_mtime)
    with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))

def build_review_rows(query: str = "", status_filter: str = "all") -> list[dict[str, Any]]:
    catalog = get_catalog_items()
    cat_norm_counts = Counter(i["sku_norm"] for i in catalog if i["sku_norm"])
    with connect() as conn:
        shopify = [dict(r) for r in conn.execute("SELECT * FROM shopify_products ORDER BY title COLLATE NOCASE").fetchall()]
        media = [dict(r) for r in conn.execute("SELECT * FROM telegram_media ORDER BY message_date, message_id").fetchall()]
        uploaded = { (r["product_id"], r["sha256"]) for r in conn.execute("SELECT product_id,sha256 FROM uploaded_media").fetchall() }
    variant_map: dict[str, list[dict[str, Any]]] = {}
    products_by_handle: dict[str, list[dict[str, Any]]] = {}
    for product in shopify:
        product["variants"] = _safe_json(product.get("variants_json", "[]"), [])
        product["media"] = _safe_json(product.get("media_json", "[]"), [])
        products_by_handle.setdefault(product.get("handle", ""), []).append(product)
        for variant in product["variants"]:
            norm = normalize_sku(variant.get("sku", ""))
            if norm:
                variant_map.setdefault(norm, []).append({"product": product, "variant": variant})
    media_by_sku: dict[str, list[dict[str, Any]]] = {}
    for entry in media:
        if entry.get("sku_norm"):
            media_by_sku.setdefault(entry["sku_norm"], []).append(entry)

    results = []
    q_lower = query.strip().lower() if query else ""
    for item in catalog:
        norm = item.get("sku_norm", "")
        if norm and cat_norm_counts[norm] > 1:
            match_status = "csv-sku-conflict"
            matched_product = None
            status_reason = f"SKU {item['sku']} normalizes to {norm}, shared by {cat_norm_counts[norm]} CSV products."
        elif norm and len(variant_map.get(norm, [])) == 1:
            match_status = "matched"
            matched_product = variant_map[norm][0]["product"]
            status_reason = "Unique normalized SKU match."
        elif norm and len(variant_map.get(norm, [])) > 1:
            match_status = "shopify-sku-conflict"
            matched_product = None
            status_reason = f"SKU matches {len(variant_map[norm])} Shopify variants; needs review."
        elif not norm and len(products_by_handle.get(item["handle"], [])) == 1:
            match_status = "handle-only"
            matched_product = products_by_handle[item["handle"]][0]
            status_reason = "Matched by handle only; SKU missing, review before writing."
        else:
            match_status = "no-shopify-match"
            matched_product = None
            status_reason = "No unique live Shopify SKU match."

        if q_lower:
            haystack = " ".join([item.get("title", ""), item.get("handle", ""), item.get("sku", ""), norm, matched_product.get("title", "") if matched_product else ""]).lower()
            if q_lower not in haystack:
                continue

        assigned_media = media_by_sku.get(norm, []) if norm else []
        if any(m.get("sku_match_count", 0) > 1 for m in assigned_media):
            media_issue = True
        else:
            media_issue = False
        # A media file is considered already processed by this app only if its digest was recorded for this product.
        pending_media = []
        seen_hashes = set()
        for m in assigned_media:
            digest = m.get("sha256", "")
            if not digest or digest in seen_hashes:
                continue
            seen_hashes.add(digest)
            if matched_product and (matched_product["product_id"], digest) in uploaded:
                continue
            pending_media.append(m)

        # White Sapphire 17-SKU special rules
        is_ws = is_white_sapphire_sku(norm)
        ws_plan = None
        if is_ws:
            ws_plan = build_white_sapphire_plan_for_sku(norm, item, matched_product, assigned_media)
            if match_status == "matched":
                if ws_plan["status"] == "READY_FOR_17_SKU_CORRECTION":
                    match_status = "white-sapphire-ready"
                    status_reason = "Verified single CSV row and 17-SKU correction rules applied."
                else:
                    status_reason = f"{ws_plan['status']}: {ws_plan['status_reason']}"

        generated = make_product_copy(item)
        google_category, google_condition = google_shopping_fields(item)
        row = {
            **item,
            "match_status": match_status,
            "status_reason": status_reason,
            "shopify": matched_product,
            "media": assigned_media,
            "pending_media": pending_media,
            "media_issue": media_issue,
            "generated": generated,
            "is_white_sapphire": is_ws,
            "white_sapphire_plan": ws_plan,
            "proposed_title": ws_plan["changes"]["title"]["after"] if ws_plan else item.get("title", ""),
            "proposed_type": ws_plan["changes"]["product_type"]["after"] if ws_plan else generated["product_type"],
            "proposed_tags": ws_plan["changes"]["tags"]["after"] if ws_plan else generated["tags"],
            "google_category": google_category,
            "google_condition": google_condition,
        }
        if status_filter != "all":
            if status_filter == "white-sapphire" and not is_ws:
                continue
            if status_filter == "with-media" and not assigned_media:
                continue
            if status_filter == "without-media" and assigned_media:
                continue
            if status_filter == "conflicts" and "conflict" not in match_status:
                continue
            if status_filter == "unmatched" and match_status in {"matched", "white-sapphire-ready", "handle-only"}:
                continue
            if status_filter == "matched" and match_status not in {"matched", "white-sapphire-ready"}:
                continue
        results.append(row)
    _dedupe_seo_titles(results)
    return results


def _dedupe_seo_titles(results: list[dict[str, Any]]) -> None:
    """Append the product code to any SEO titles that would otherwise repeat, keeping titles unique and <=70 chars."""
    suffix = f" | {BRAND}"
    counts = Counter(r["generated"]["seo_title"] for r in results)
    for r in results:
        gen = r["generated"]
        if counts[gen["seo_title"]] <= 1:
            continue
        code = (r.get("sku") or "").lstrip("'").strip()
        if not code:
            continue
        base = gen["seo_title"]
        stem = base[: -len(suffix)] if base.endswith(suffix) else base
        tail = suffix if base.endswith(suffix) else ""
        for candidate in (f"{stem} Ref {code}{tail}", f"{stem} Ref {code}", f"{stem} | {code}"):
            if len(candidate) <= 70:
                gen["seo_title"] = candidate
                break

def make_product_copy(item: dict[str, Any]) -> dict[str, str]:
    """Unique per-product description + SEO + short description from the product's own attributes."""
    return build_product_copy(
        title=item.get("title", ""),
        product_type=item.get("product_type", ""),
        sku=item.get("sku", ""),
        shape=item.get("shape", ""),
        handle=item.get("handle", ""),
        existing_tags=item.get("tags", ""),
    )


def google_shopping_fields(item: dict[str, Any]) -> tuple[str, str]:
    """Read the Google Shopping category and condition recorded in the source CSV row, if any."""
    try:
        raw = json.loads(item.get("raw_json") or "{}")
    except (TypeError, ValueError):
        raw = {}
    rows = raw.get("rows") if isinstance(raw, dict) and raw.get("rows") else [raw]
    first = rows[0] if rows else {}
    category = str(first.get("Google Shopping / Google Product Category") or "").strip()
    condition = str(first.get("Google Shopping / Condition") or "").strip()
    return category, condition


def html_escape(value: str) -> str:
    return (value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;").replace("'", "&#39;"))