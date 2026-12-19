import json
from pathlib import Path
from unittest.mock import MagicMock
import pytest
from kanak import shopify
from kanak.db import connect


@pytest.fixture(autouse=True)
def mock_shopify_env(monkeypatch, tmp_path):
    monkeypatch.setattr(shopify, "SHOPIFY_STORE", "kanak-test.myshopify.com")
    monkeypatch.setattr(shopify, "SHOPIFY_ADMIN_TOKEN", "shpat_test_secret_token_12345")
    db_file = tmp_path / "test_shopify.db"
    monkeypatch.setattr("kanak.db.DATABASE_PATH", db_file)
    monkeypatch.setattr("kanak.config.DATABASE_PATH", db_file)
    from kanak.db import init_db
    init_db()


def test_forbidden_fields_in_update_product_raises_value_error():
    # Strict safety rule: price, inventory, sku, variants, handle, vendor, status cannot be mutated
    with pytest.raises(ValueError, match="Strict safety rule violated"):
        shopify.update_product("gid://shopify/Product/123", price="100.00")

    with pytest.raises(ValueError, match="Strict safety rule violated"):
        shopify.update_product("gid://shopify/Product/123", inventory=50)

    with pytest.raises(ValueError, match="Strict safety rule violated"):
        shopify.update_product("gid://shopify/Product/123", sku="218")

    with pytest.raises(ValueError, match="Strict safety rule violated"):
        shopify.update_product("gid://shopify/Product/123", variants=[])

    with pytest.raises(ValueError, match="Strict safety rule violated"):
        shopify.update_product("gid://shopify/Product/123", handle="new-handle")

    with pytest.raises(ValueError, match="Strict safety rule violated"):
        shopify.update_product("gid://shopify/Product/123", vendor="New Vendor")

    with pytest.raises(ValueError, match="Strict safety rule violated"):
        shopify.update_product("gid://shopify/Product/123", status="ACTIVE")


def test_sync_products_pagination_and_variant_vs_product_id(monkeypatch):
    """
    Test that sync_products correctly traverses paginated GraphQL responses
    and indexes product ID and variant IDs distinctly.
    """
    page1 = {
        "data": {
            "products": {
                "pageInfo": {"hasNextPage": True, "endCursor": "cursor_page_1"},
                "nodes": [
                    {
                        "id": "gid://shopify/Product/1001",
                        "handle": "sri-lanka-pukhraj-218",
                        "title": "Srilanka Pukhraj – 8.29 Carat",
                        "productType": "Yellow Sapphire",
                        "descriptionHtml": "<p>Original desc</p>",
                        "status": "ACTIVE",
                        "tags": ["gemstone", "pukhraj"],
                        "variants": {
                            "nodes": [
                                {
                                    "id": "gid://shopify/ProductVariant/2001",
                                    "sku": "218",
                                    "price": "15000.00",
                                }
                            ]
                        },
                        "media": {"nodes": []},
                    }
                ],
            }
        }
    }

    page2 = {
        "data": {
            "products": {
                "pageInfo": {"hasNextPage": False, "endCursor": None},
                "nodes": [
                    {
                        "id": "gid://shopify/Product/1002",
                        "handle": "sri-lanka-pukhraj-201",
                        "title": "Srilanka Pukhraj – 6.50 Carat",
                        "productType": "Yellow Sapphire",
                        "descriptionHtml": "",
                        "status": "ACTIVE",
                        "tags": ["gemstone", "pukhraj"],
                        "variants": {
                            "nodes": [
                                {
                                    "id": "gid://shopify/ProductVariant/2002",
                                    "sku": "201",
                                    "price": "12000.00",
                                }
                            ]
                        },
                        "media": {"nodes": []},
                    }
                ],
            }
        }
    }

    call_count = 0

    def mock_post(url, headers, json, timeout):
        nonlocal call_count
        call_count += 1
        resp = MagicMock()
        resp.status_code = 200
        cursor = json.get("variables", {}).get("cursor")
        if cursor is None:
            resp.json.return_value = page1
        elif cursor == "cursor_page_1":
            resp.json.return_value = page2
        else:
            raise ValueError(f"Unexpected cursor: {cursor}")
        return resp

    monkeypatch.setattr(shopify.requests, "post", mock_post)

    result = shopify.sync_products()
    assert result["products"] == 2
    assert call_count == 2

    # Verify database insertion separates product and variant IDs
    with connect() as conn:
        rows = conn.execute("SELECT product_id, handle, title, variants_json FROM shopify_products ORDER BY product_id").fetchall()
        assert len(rows) == 2
        p1 = rows[0]
        assert p1[0] == "gid://shopify/Product/1001"
        assert p1[1] == "sri-lanka-pukhraj-218"
        variants1 = json.loads(p1[3])
        assert len(variants1) == 1
        assert variants1[0]["id"] == "gid://shopify/ProductVariant/2001"
        assert variants1[0]["sku"] == "218"


def test_update_product_pre_backup_and_post_verification(monkeypatch, tmp_path):
    """
    Test update_product creates pre-mutation backup and verifies live state.
    """
    live_state = {
        "id": "gid://shopify/Product/1001",
        "handle": "sri-lanka-white-sapphire-218",
        "title": "Sri Lanka White Sapphire - 08.29 Carat",
        "productType": "White Sapphire",
        "tags": ["gemstone", "white-sapphire", "white-pukhraj"],
        "descriptionHtml": "<p>Updated</p>",
    }

    # Mock get_live_product
    monkeypatch.setattr(shopify, "get_live_product", lambda pid: live_state)

    # Mock graphql mutation response
    mutation_response = {
        "productUpdate": {
            "product": live_state,
            "userErrors": [],
        }
    }
    monkeypatch.setattr(shopify, "graphql", lambda query, vars=None: mutation_response)

    updated = shopify.update_product(
        "gid://shopify/Product/1001",
        title="Sri Lanka White Sapphire - 08.29 Carat",
        product_type="White Sapphire",
        tags=["gemstone", "white-sapphire", "white-pukhraj"],
    )

    assert updated["title"] == "Sri Lanka White Sapphire - 08.29 Carat"
    assert updated["productType"] == "White Sapphire"

    # Verify backup file was created
    backup_dir = Path(shopify.__file__).resolve().parents[1] / "data" / "backups"
    assert backup_dir.exists()
    backups = list(backup_dir.glob("backup_*.json"))
    assert len(backups) > 0


def test_update_product_post_verification_mismatch_raises_error(monkeypatch):
    """
    Test that if post-write read-back verification detects a mismatch, an error is raised.
    """
    stale_state = {
        "id": "gid://shopify/Product/1001",
        "title": "Old Stale Title",
        "productType": "Yellow Sapphire",
    }
    monkeypatch.setattr(shopify, "get_live_product", lambda pid: stale_state)
    mutation_response = {
        "productUpdate": {
            "product": stale_state,
            "userErrors": [],
        }
    }
    monkeypatch.setattr(shopify, "graphql", lambda query, vars=None: mutation_response)

    with pytest.raises(RuntimeError, match="Post-write verification failed"):
        shopify.update_product(
            "gid://shopify/Product/1001",
            title="Sri Lanka White Sapphire - 08.29 Carat",
            product_type="White Sapphire",
        )


def test_update_product_post_verification_checks_tags(monkeypatch):
    """
    Read-back verification must cover tags, not just title/type, so a failed tag
    write is surfaced instead of being logged as verified.
    """
    live_state = {
        "id": "gid://shopify/Product/1001",
        "title": "Sri Lanka White Sapphire - 08.29 Carat",
        "productType": "White Sapphire",
        "tags": ["old-tag"],
    }
    monkeypatch.setattr(shopify, "get_live_product", lambda pid: live_state)
    monkeypatch.setattr(shopify, "graphql", lambda query, vars=None: {"productUpdate": {"product": live_state, "userErrors": []}})

    with pytest.raises(RuntimeError, match="tags"):
        shopify.update_product(
            "gid://shopify/Product/1001",
            title="Sri Lanka White Sapphire - 08.29 Carat",
            product_type="White Sapphire",
            tags=["gemstone", "white-sapphire"],
        )


def test_update_product_description_verification_tolerates_shopify_html_normalization(monkeypatch):
    """
    Shopify sanitizes/normalizes description HTML on write. Verification must treat a
    semantically equal description (entities decoded, whitespace added) as a success,
    while still failing when the visible text genuinely differs.
    """
    submitted = "<p>Explore this Gem &amp; Co</p><ul><li><strong>Type:</strong> Firoza</li></ul>"

    normalized_live = {
        "id": "gid://shopify/Product/1001",
        "descriptionHtml": "<p>Explore this Gem &#38; Co</p>\n  <ul> <li> <strong>Type:</strong> Firoza</li></ul>",
    }
    monkeypatch.setattr(shopify, "get_live_product", lambda pid: normalized_live)
    monkeypatch.setattr(shopify, "graphql", lambda query, vars=None: {"productUpdate": {"product": normalized_live, "userErrors": []}})

    result = shopify.update_product("gid://shopify/Product/1001", description_html=submitted)
    assert result is not None

    wrong_live = {
        "id": "gid://shopify/Product/1001",
        "descriptionHtml": "<p>Something completely different</p>",
    }
    monkeypatch.setattr(shopify, "get_live_product", lambda pid: wrong_live)
    with pytest.raises(RuntimeError, match="descriptionHtml"):
        shopify.update_product("gid://shopify/Product/1001", description_html=submitted)


def test_upload_product_media_idempotency_and_video_polling(monkeypatch, tmp_path):
    """
    Test staged uploads, video status polling, and idempotency prevention of duplicate uploads.
    """
    dummy_img = tmp_path / "218.JPG"
    dummy_img.write_bytes(b"image binary data")
    dummy_video = tmp_path / "218.MP4"
    dummy_video.write_bytes(b"video binary data")

    media_items = [
        {"file_path": str(dummy_img), "sha256": "hash_img_218", "media_type": "IMAGE"},
        {"file_path": str(dummy_video), "sha256": "hash_vid_218", "media_type": "VIDEO"},
    ]

    # Mock graphql for stagedUploadsCreate and productCreateMedia
    def mock_graphql(query, vars=None):
        if "stagedUploadsCreate" in query:
            return {
                "stagedUploadsCreate": {
                    "stagedTargets": [
                        {"url": "https://upload.example.com/target1", "resourceUrl": "https://cdn.shopify.com/r1", "parameters": []},
                        {"url": "https://upload.example.com/target2", "resourceUrl": "https://cdn.shopify.com/r2", "parameters": []},
                    ],
                    "userErrors": [],
                }
            }
        elif "productCreateMedia" in query:
            return {
                "productCreateMedia": {
                    "media": [
                        {"id": "gid://shopify/MediaImage/1", "mediaContentType": "IMAGE", "status": "READY"},
                        {"id": "gid://shopify/Video/2", "mediaContentType": "VIDEO", "status": "PROCESSING"},
                    ],
                    "mediaUserErrors": [],
                }
            }
        return {}

    monkeypatch.setattr(shopify, "graphql", mock_graphql)

    # Mock binary upload post
    mock_post_resp = MagicMock()
    mock_post_resp.status_code = 201
    monkeypatch.setattr(shopify.requests, "post", lambda url, data, files, timeout: mock_post_resp)

    # Mock live product media polling: first call returns READY
    monkeypatch.setattr(
        shopify,
        "get_live_product",
        lambda pid: {
            "media": {
                "nodes": [
                    {"id": "gid://shopify/MediaImage/1", "mediaContentType": "IMAGE", "status": "READY"},
                    {"id": "gid://shopify/Video/2", "mediaContentType": "VIDEO", "status": "READY"},
                ]
            }
        },
    )

    result = shopify.upload_product_media("gid://shopify/Product/1001", media_items)
    assert result["attached"] == 2
    assert result["skipped"] == 0

    # Test idempotency: second call with same media items skips both
    result2 = shopify.upload_product_media("gid://shopify/Product/1001", media_items)
    assert result2["attached"] == 0
    assert result2["skipped"] == 2
