from __future__ import annotations
import csv
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any
from .db import connect, now_iso, log

SKU_KEYS = ("Variant SKU", "SKU", "sku")

def normalize_sku(value: Any) -> str:
    """Normalize Shopify-export SKU formatting for matching; never overwrite the original SKU."""
    if value is None:
        return ""
    text = str(value).strip().replace("\u200b", "")
    text = text.lstrip("'").strip()
    # Numeric SKUs may be padded with leading zeroes. Keep any non-digit SKU alphanumeric.
    compact = re.sub(r"\s+", "", text).upper()
    if compact.isdigit():
        return compact.lstrip("0") or "0"
    return re.sub(r"[^A-Z0-9]", "", compact)

def first(row: dict[str, str], *keys: str) -> str:
    for key in keys:
        value = row.get(key, "")
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""

def import_catalog_csv(path: str | Path) -> dict[str, int]:
    path = Path(path)
    items: dict[str, dict[str, Any]] = {}
    total_rows = 0
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if not reader.fieldnames:
            raise ValueError("CSV has no header row.")
        if "Handle" not in reader.fieldnames:
            raise ValueError("CSV must contain the Shopify export column 'Handle'.")
        for row in reader:
            total_rows += 1
            handle = first(row, "Handle")
            if not handle:
                continue
            existing = items.get(handle)
            if existing is None:
                sku = first(row, *SKU_KEYS)
                items[handle] = {
                    "handle": handle,
                    "title": first(row, "Title"),
                    "sku": sku,
                    "sku_norm": normalize_sku(sku),
                    "product_type": first(row, "Type", "Product Category"),
                    "price": first(row, "Variant Price"),
                    "carat": first(row, "Carat (product.metafields.filter.carat)", "Carat"),
                    "shape": first(row, "Shape (product.metafields.filter.shape)", "Shape"),
                    "body_html": first(row, "Body (HTML)"),
                    "seo_title": first(row, "SEO Title"),
                    "seo_description": first(row, "SEO Description"),
                    "tags": first(row, "Tags"),
                    "raw_json": row,
                }
            else:
                # Shopify exports sometimes use additional rows for product media. Preserve all source rows.
                raw = existing.get("_rows", [existing["raw_json"]])
                raw.append(row)
                existing["_rows"] = raw
                for key, col in (("body_html", "Body (HTML)"), ("seo_title", "SEO Title"), ("seo_description", "SEO Description")):
                    if not existing.get(key) and row.get(col):
                        existing[key] = row[col]
    if not items:
        raise ValueError("CSV contains no product rows (no row with a Handle); the existing catalogue was left untouched.")
    imported_at = now_iso()
    payload = []
    for item in items.values():
        rows = item.pop("_rows", None)
        if rows:
            item["raw_json"] = {"rows": rows}
        payload.append({**item, "raw_json": json.dumps(item["raw_json"], ensure_ascii=False), "imported_at": imported_at})
    with connect() as conn:
        conn.execute("DELETE FROM catalog_items")
        conn.executemany("""INSERT INTO catalog_items(handle,title,sku,sku_norm,product_type,price,carat,shape,body_html,seo_title,seo_description,tags,raw_json,imported_at)
          VALUES(:handle,:title,:sku,:sku_norm,:product_type,:price,:carat,:shape,:body_html,:seo_title,:seo_description,:tags,:raw_json,:imported_at)""",
          payload)
    with connect() as conn:
        norm_skus = [r[0] for r in conn.execute("SELECT sku_norm FROM catalog_items WHERE sku_norm<>''").fetchall()]
    counts = Counter(norm_skus)
    conflicts = sum(1 for sku, n in counts.items() if n > 1)
    log("catalog_import", f"Imported {len(items)} handles from {total_rows} CSV rows.", context={"rows": total_rows, "handles": len(items), "sku_conflicts": conflicts})
    return {"csv_rows": total_rows, "products": len(items), "sku_conflict_values": conflicts}

def get_catalog_items(auto_load: bool = True) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM catalog_items ORDER BY title COLLATE NOCASE").fetchall()
    if not rows and auto_load:
        default_csv = Path(__file__).resolve().parents[1] / "data" / "source" / "Kanak Products - Products.csv"
        if not default_csv.is_file():
            ws_csv = Path(__file__).resolve().parents[1] / "Kanak Products - Products.csv"
            default_csv = ws_csv if ws_csv.is_file() else default_csv
        if default_csv.is_file():
            try:
                import_catalog_csv(default_csv)
            except (ValueError, OSError) as exc:
                log("catalog_autoload_failed", f"Could not auto-load {default_csv}: {exc}", level="WARNING")
                return []
            with connect() as conn:
                rows = conn.execute("SELECT * FROM catalog_items ORDER BY title COLLATE NOCASE").fetchall()
    return [dict(row) for row in rows]

def get_catalog_by_handle(handle: str) -> dict[str, Any] | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM catalog_items WHERE handle=?", (handle,)).fetchone()
    return dict(row) if row else None

def catalog_sku_index() -> dict[str, list[dict[str, Any]]]:
    index: dict[str, list[dict[str, Any]]] = {}
    for item in get_catalog_items():
        if item["sku_norm"]:
            index.setdefault(item["sku_norm"], []).append(item)
    return index

def find_catalog_row_by_sku(sku: str) -> tuple[dict[str, Any] | None, str]:
    """
    Look up a catalogue item using the hierarchical matching strategy:
    1. Exact raw SKU match
    2. Normalized SKU match
    Returns (item, status) where status is 'matched', 'duplicate_conflict', or 'not_found'.
    """
    if not sku:
        return None, "not_found"
    raw_target = str(sku).strip().lstrip("'")
    norm_target = normalize_sku(sku)
    items = get_catalog_items()
    
    # 1. Exact raw match
    raw_matches = [i for i in items if i.get("sku", "").strip().lstrip("'") == raw_target]
    if len(raw_matches) == 1:
        return raw_matches[0], "matched"
    if len(raw_matches) > 1:
        return None, "duplicate_conflict"
        
    # 2. Normalized match
    if norm_target:
        norm_matches = [i for i in items if i.get("sku_norm", "") == norm_target]
        if len(norm_matches) == 1:
            return norm_matches[0], "matched"
        if len(norm_matches) > 1:
            return None, "duplicate_conflict"
            
    return None, "not_found"

def audit_catalog(path: str | Path) -> dict[str, Any]:
    """
    Audit the catalogue CSV without modifying database or external stores.
    Returns dynamic counts and findings according to Section 4 & Section 9.
    """
    path = Path(path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Catalogue CSV not found: {path}")

    with path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if not reader.fieldnames:
            raise ValueError("CSV has no header row.")
        rows = list(reader)

    total_rows = len(rows)
    handles = [r.get("Handle", "") for r in rows if r.get("Handle")]
    unique_handles = len(set(handles))

    skus = [r.get("Variant SKU", r.get("SKU", "")) for r in rows]
    non_empty_skus = [s for s in skus if str(s).strip()]
    unique_raw_skus = len(set(non_empty_skus))
    raw_counts = Counter(non_empty_skus)
    duplicate_raw_skus = {k: v for k, v in raw_counts.items() if v > 1}

    norm_skus = [n for n in (normalize_sku(s) for s in non_empty_skus) if n]
    norm_counts = Counter(norm_skus)
    duplicate_norm_skus = {k: v for k, v in norm_counts.items() if v > 1}

    bodies = [r.get("Body (HTML)", "") for r in rows]
    blank_descriptions = sum(1 for b in bodies if not str(b or "").strip())

    images = [r.get("Image Src", "") for r in rows if r.get("Image Src")]
    img_counts = Counter(images)
    placeholder_info = None
    if img_counts:
        most_common_img, most_common_count = img_counts.most_common(1)[0]
        placeholder_info = {
            "url": most_common_img,
            "count": most_common_count,
            "is_intentional": True,  # Per owner confirmation
        }

    # Verify 17 White Sapphire SKUs
    from .white_sapphire import WHITE_SAPPHIRE_SKUS, WHITE_SAPPHIRE_TITLES
    ws_results = {}
    rows_by_norm: dict[str, list[dict[str, str]]] = {}
    for r in rows:
        n = normalize_sku(r.get("Variant SKU", r.get("SKU", "")))
        if n:
            rows_by_norm.setdefault(n, []).append(r)
    for sku in WHITE_SAPPHIRE_SKUS:
        matches = rows_by_norm.get(sku, [])
        ws_results[sku] = {
            "sku": sku,
            "match_count": len(matches),
            "handles": [m.get("Handle") for m in matches],
            "titles": [m.get("Title") for m in matches],
            "types": [m.get("Type") for m in matches],
            "proposed_title": WHITE_SAPPHIRE_TITLES[sku],
            "is_unique": len(matches) == 1,
        }

    warnings = []
    if len(duplicate_norm_skus) > 0:
        warnings.append(f"{len(duplicate_norm_skus)} normalized SKUs appear in multiple CSV rows and will be blocked from automatic write.")
    if blank_descriptions > 0:
        warnings.append(f"{blank_descriptions} products have blank Body (HTML) descriptions in CSV (intentional per catalogue source).")
    if placeholder_info and placeholder_info["count"] > 100:
        warnings.append(f"{placeholder_info['count']} rows share the same placeholder image URL (confirmed intentional by store owner).")

    return {
        "csv_path": str(path),
        "total_rows": total_rows,
        "unique_handles": unique_handles,
        "non_empty_skus": len(non_empty_skus),
        "unique_raw_skus": unique_raw_skus,
        "duplicate_raw_sku_values": len(duplicate_raw_skus),
        "duplicate_norm_sku_values": len(duplicate_norm_skus),
        "blank_descriptions": blank_descriptions,
        "placeholder_image": placeholder_info,
        "white_sapphire_17_audit": ws_results,
        "white_sapphire_all_unique": all(r["is_unique"] for r in ws_results.values()),
        "warnings": warnings,
    }

def stats() -> dict[str, int]:
    with connect() as conn:
        return {
            "catalog_products": conn.execute("SELECT COUNT(*) FROM catalog_items").fetchone()[0],
            "catalog_blank_sku": conn.execute("SELECT COUNT(*) FROM catalog_items WHERE sku_norm='' ").fetchone()[0],
            "shopify_products": conn.execute("SELECT COUNT(*) FROM shopify_products").fetchone()[0],
            "telegram_media": conn.execute("SELECT COUNT(*) FROM telegram_media").fetchone()[0],
            "mapped_media": conn.execute("SELECT COUNT(*) FROM telegram_media WHERE sku_norm<>'' AND file_path<>''").fetchone()[0],
            "uploaded_media": conn.execute("SELECT COUNT(*) FROM uploaded_media").fetchone()[0],
        }