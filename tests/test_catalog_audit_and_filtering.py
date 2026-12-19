import csv
from pathlib import Path
import pytest
from kanak.catalog import audit_catalog, normalize_sku
from kanak.telegram_map import (
    filename_sku,
    map_media_records,
    parse_product_label,
    read_catalogue_index,
    write_mapping_report,
)
from kanak.matching import get_skipped_not_in_catalogue_rows


def test_normalize_sku_preserves_raw_and_handles_leading_zeros():
    # Leading zeroes, export apostrophes, spacing
    assert normalize_sku("'0000218") == "218"
    assert normalize_sku("0000218") == "218"
    assert normalize_sku("218") == "218"
    assert normalize_sku("'02") == "2"
    assert normalize_sku("02") == "2"
    assert normalize_sku(" 1698 ") == "1698"


def test_two_digit_sku_and_punctuation_parsing():
    # 2-digit SKUs
    p1 = parse_product_label("RED CORAL, 02")
    assert p1 is not None
    assert p1["product_type"] == "RED CORAL"
    assert p1["sku_raw"] == "02"
    assert p1["sku_norm"] == "2"

    # Line breaks and extra whitespace
    p2 = parse_product_label("\n  YELLOW SAPPHIRE ,  2312 \n")
    assert p2 is not None
    assert p2["product_type"] == "YELLOW SAPPHIRE"
    assert p2["sku_norm"] == "2312"

    # Multiple numbers in caption: phone numbers / carats should not break primary SKU
    p3 = parse_product_label("FIROZA (TURQUOISE), 2443 - 8.75 Carat (Weight: 1.75 g)")
    assert p3 is not None
    assert p3["sku_norm"] == "2443"
    assert "FIROZA" in p3["product_type"]


def test_catalog_audit_handles_placeholders_and_blank_descriptions(tmp_path):
    csv_file = tmp_path / "test_products.csv"
    placeholder_url = "https://cdn.shopify.com/s/files/1/0609/4376/1517/files/1664_cb22d7a6-8dc3-4500-9320-192229d88141.png"
    with csv_file.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=[
                "Handle", "Title", "Body (HTML)", "Vendor", "Type", "Tags",
                "Variant SKU", "Variant Grams", "Variant Price", "Image Src"
            ]
        )
        writer.writeheader()
        # Row 1: Valid product, placeholder image, blank description
        writer.writerow({
            "Handle": "prod-1", "Title": "Yellow Sapphire 1", "Body (HTML)": "",
            "Vendor": "Kanak", "Type": "Yellow Sapphire", "Tags": "gemstone",
            "Variant SKU": "'0000218", "Variant Grams": "5.0", "Variant Price": "15000",
            "Image Src": placeholder_url,
        })
        # Row 2: Same placeholder image (intentional per store owner)
        writer.writerow({
            "Handle": "prod-2", "Title": "Yellow Sapphire 2", "Body (HTML)": "",
            "Vendor": "Kanak", "Type": "Yellow Sapphire", "Tags": "gemstone",
            "Variant SKU": "'0000201", "Variant Grams": "6.0", "Variant Price": "20000",
            "Image Src": placeholder_url,
        })
        # Row 3: Duplicate SKU (conflict)
        writer.writerow({
            "Handle": "prod-3", "Title": "Yellow Sapphire 3 (Dup)", "Body (HTML)": "<p>Some desc</p>",
            "Vendor": "Kanak", "Type": "Yellow Sapphire", "Tags": "gemstone",
            "Variant SKU": "218", "Variant Grams": "5.0", "Variant Price": "15000",
            "Image Src": "https://example.com/other.jpg",
        })

    audit = audit_catalog(csv_file)
    assert audit["total_rows"] == 3
    assert audit["blank_descriptions"] == 2
    assert audit["duplicate_norm_sku_values"] == 1  # 218 is duplicated across prod-1 and prod-3
    assert audit["placeholder_image"]["count"] == 2


def test_skipped_not_in_catalogue_strict_exclusion(tmp_path):
    """
    Test absolute rule: SKUs not in the catalogue CSV are marked SKIPPED_NOT_IN_CATALOGUE,
    written to skipped_not_in_catalogue.csv, and strictly excluded from product_media_groups.csv.
    """
    catalog_file = tmp_path / "catalog.csv"
    with catalog_file.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=["Handle", "Title", "Variant SKU", "Type"])
        writer.writeheader()
        writer.writerow({"Handle": "in-catalog", "Title": "Catalog Sapphire", "Variant SKU": "218", "Type": "Sapphire"})

    index = read_catalogue_index(catalog_file)

    # Message rows:
    # 1. SKU 218 (in catalog)
    # 2. SKU 99999 (NOT in catalog)
    rows = [
        {
            "source_chat_id": "123", "source_chat_title": "kanak products", "history_source": "live",
            "message_id": "101", "date": "2026-01-01T10:00:00+00:00",
            "message_kind": "document_image", "media_container": "document",
            "text": "SAPPHIRE, 218", "has_media": "True", "filename": "218.JPG",
            "mime_type": "image/jpeg", "size_bytes": "1000", "width": "100", "height": "100",
            "duration_seconds": "", "grouped_id": "", "group_size": "",
        },
        {
            "source_chat_id": "123", "source_chat_title": "kanak products", "history_source": "live",
            "message_id": "102", "date": "2026-01-01T10:05:00+00:00",
            "message_kind": "document_image", "media_container": "document",
            "text": "RARE OPAL, 99999", "has_media": "True", "filename": "99999.JPG",
            "mime_type": "image/jpeg", "size_bytes": "1000", "width": "100", "height": "100",
            "duration_seconds": "", "grouped_id": "", "group_size": "",
        },
    ]

    media_items, raw_groups, summary, corrections = map_media_records(rows, index)

    # In raw groups, 99999 is identified as not_found_in_catalogue
    grp_218 = next(g for g in raw_groups if g["sku_norm"] == "218")
    assert grp_218["catalogue_match_status"] == "unique_catalogue_match"
    grp_99999 = next(g for g in raw_groups if g["sku_norm"] == "99999")
    assert grp_99999["catalogue_match_status"] == "not_found_in_catalogue"

    # Write messages to a CSV to invoke write_mapping_report
    messages_csv = tmp_path / "messages.csv"
    with messages_csv.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)

    out_dir = tmp_path / "reports"
    write_mapping_report(input_csv=messages_csv, output_dir=out_dir, catalogue_csv=catalog_file)

    skipped_file = out_dir / "skipped_not_in_catalogue.csv"
    assert skipped_file.exists()

    with skipped_file.open(encoding="utf-8-sig") as f:
        reader = list(csv.DictReader(f))
        skipped_skus = [r["sku_norm"] for r in reader]
        assert "99999" in skipped_skus
        assert "218" not in skipped_skus
        for r in reader:
            assert r["reason"] == "SKIPPED_NOT_IN_CATALOGUE"
            assert r["action_eligibility"] == "INELIGIBLE_FOR_APPLY"

    # product_media_groups.csv must NOT have 99999
    active_csv = out_dir / "product_media_groups.csv"
    assert active_csv.exists()
    with active_csv.open(encoding="utf-8-sig") as f:
        reader = list(csv.DictReader(f))
        assert all(r["sku_norm"] != "99999" for r in reader)
        assert any(r["sku_norm"] == "218" for r in reader)


def test_idempotent_mapping_runs():
    rows = [
        {
            "source_chat_id": "123", "source_chat_title": "kanak products", "history_source": "live",
            "message_id": "1", "date": "2026-01-01T10:00:00+00:00",
            "message_kind": "text_only", "media_container": "none",
            "text": "FIROZA, 1698", "has_media": "False", "filename": "",
            "mime_type": "", "size_bytes": "0", "width": "", "height": "",
            "duration_seconds": "", "grouped_id": "", "group_size": "",
        },
        {
            "source_chat_id": "123", "source_chat_title": "kanak products", "history_source": "live",
            "message_id": "2", "date": "2026-01-01T10:01:00+00:00",
            "message_kind": "document_image", "media_container": "document",
            "text": "", "has_media": "True", "filename": "1698.JPG",
            "mime_type": "image/jpeg", "size_bytes": "500", "width": "100", "height": "100",
            "duration_seconds": "", "grouped_id": "", "group_size": "",
        },
    ]

    items1, groups1, summary1, _ = map_media_records(rows)
    items2, groups2, summary2, _ = map_media_records(rows)

    assert len(items1) == len(items2)
    assert len(groups1) == len(groups2)
    assert summary1 == summary2
    assert items1[0]["assignment_status"] == items2[0]["assignment_status"]
