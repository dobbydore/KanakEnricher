from kanak.white_sapphire import (
    WHITE_SAPPHIRE_SKUS,
    WHITE_SAPPHIRE_TITLES,
    WHITE_SAPPHIRE_PROVENANCE,
    WHITE_SAPPHIRE_MEDIA,
    is_white_sapphire_sku,
    normalize_white_sapphire_tags,
    build_white_sapphire_plan_for_sku,
)


def test_white_sapphire_closed_allowlist():
    assert len(WHITE_SAPPHIRE_SKUS) == 17
    expected = {"218", "201", "164", "170", "224", "188", "461", "208", "168", "277", "175", "254", "363", "237", "260", "217", "200"}
    assert set(WHITE_SAPPHIRE_SKUS) == expected
    for s in expected:
        assert is_white_sapphire_sku(s) is True
        assert is_white_sapphire_sku("0000" + s) is True
        assert is_white_sapphire_sku("'" + s) is True

    # Non-listed SKUs must be rejected from closed allowlist
    assert is_white_sapphire_sku("999") is False
    assert is_white_sapphire_sku("219") is False
    assert is_white_sapphire_sku("1698") is False


def test_white_sapphire_titles_and_provenance():
    assert len(WHITE_SAPPHIRE_TITLES) == 17
    assert WHITE_SAPPHIRE_TITLES["218"] == "Sri Lanka White Sapphire - 08.29 Carat"
    assert WHITE_SAPPHIRE_TITLES["363"] == "Sri Lanka White Sapphire - 8.69 Carat"
    assert WHITE_SAPPHIRE_PROVENANCE["message_id"] == "73731"
    assert "white sapphire" in WHITE_SAPPHIRE_PROVENANCE["seller_text"].lower()


def test_white_sapphire_tag_normalization():
    # Standard Yellow Sapphire tags
    tags1 = "pukhraj, gemstone, srilanka"
    norm1 = normalize_white_sapphire_tags(tags1)
    assert "pukhraj" not in [t.strip().lower() for t in norm1.split(",")]
    assert "white-sapphire" in norm1
    assert "white-pukhraj" in norm1
    assert "gemstone" in norm1
    assert "srilanka" in norm1

    # SKU 363 with legacy W-Pukhraj and white tag
    tags_363 = "white, W-Pukhraj, gemstone, srilanka"
    norm_363 = normalize_white_sapphire_tags(tags_363)
    assert "w-pukhraj" not in [t.strip().lower() for t in norm_363.split(",")]
    assert "white" in norm_363
    assert "white-sapphire" in norm_363
    assert "white-pukhraj" in norm_363


def test_sku_363_special_case_and_invariants():
    cat_row = {
        "handle": "srilanka-white-pukhraj-8-69-carat",
        "title": "Srilanka White Pukhraj - 8.69 Carat",
        "sku": "'0000363",
        "product_type": "W-Pukhraj",
        "tags": "white,pukhraj,gemstone,srilanka",
        "price": "45000",
    }
    shopify_prod = {
        "id": "gid://shopify/Product/123363",
        "title": "Srilanka White Pukhraj - 8.69 Carat",
        "variants": [{"id": "gid://shopify/ProductVariant/999363", "sku": "0000363", "price": "45000"}],
    }
    plan = build_white_sapphire_plan_for_sku("363", cat_row, shopify_prod)
    assert plan["is_sku_363_special_case"] is True
    assert plan["status"] == "READY_FOR_17_SKU_CORRECTION"
    # Title normalized
    assert plan["changes"]["title"]["after"] == "Sri Lanka White Sapphire - 8.69 Carat"
    # Product type updated
    assert plan["changes"]["product_type"]["after"] == "White Sapphire"
    # Handle strictly unchanged
    assert plan["changes"]["handle"]["changed"] is False
    assert plan["changes"]["handle"]["after"] == "srilanka-white-pukhraj-8-69-carat"
    # Price strictly unchanged
    assert plan["changes"]["price"]["changed"] is False
    # Media bundle verified
    assert plan["media_bundle"]["images"] == 2
    assert plan["media_bundle"]["videos"] == 1
    assert plan["media_bundle"]["filenames"] == ["363...MP4", "363..JPG", "363.JPG"]


def test_white_sapphire_blocks_on_live_data_mismatch():
    cat_row = {
        "handle": "srilanka-pukhraj-08-29-carat",
        "title": "Srilanka Pukhraj - 08.29 Carat",
        "sku": "'0000218",
        "product_type": "pukhraj",
        "tags": "pukhraj,gemstone,srilanka",
    }
    # No live product
    plan_no_live = build_white_sapphire_plan_for_sku("218", cat_row, None)
    assert plan_no_live["status"] == "BLOCKED_LIVE_DATA_MISMATCH"

    # Live product has multiple variants with this SKU
    dup_live = {
        "id": "gid://shopify/Product/111",
        "variants": [
            {"id": "gid://shopify/ProductVariant/1", "sku": "218"},
            {"id": "gid://shopify/ProductVariant/2", "sku": "0000218"},
        ],
    }
    plan_dup = build_white_sapphire_plan_for_sku("218", cat_row, dup_live)
    assert plan_dup["status"] == "BLOCKED_DUPLICATE_SKU"
