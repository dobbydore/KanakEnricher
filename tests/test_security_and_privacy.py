import csv
import json
import zipfile
from pathlib import Path
import pytest
from kanak import config
from kanak.telegram_map import write_mapping_report
from main import app


def test_shopify_write_disabled_by_default():
    # Write mode must default to False
    assert hasattr(config, "SHOPIFY_WRITE_ENABLED")
    # In base configuration without explicit .env override, write is disabled
    assert config.SHOPIFY_WRITE_ENABLED is False or str(config.SHOPIFY_WRITE_ENABLED).lower() in ("false", "0", "")


def test_no_product_creation_mutations_in_codebase():
    shopify_file = Path(__file__).resolve().parents[1] / "kanak" / "shopify.py"
    content = shopify_file.read_text(encoding="utf-8")
    assert "productCreate(" not in content
    assert "ProductCreateInput" not in content


def test_media_file_endpoint_directory_traversal_guard(tmp_path, monkeypatch):
    test_client = app.test_client()

    # Create allowed media dir and forbidden outside file
    media_dir = tmp_path / "media"
    media_dir.mkdir()
    secret_file = tmp_path / "secret.env"
    secret_file.write_text("SUPER_SECRET_KEY=12345", encoding="utf-8")

    monkeypatch.setattr("main.MEDIA_DIR", media_dir)

    # 1. Attempt directory traversal to secret file outside media_dir
    resp = test_client.get(f"/media-file?path={secret_file}")
    assert resp.status_code == 404
    assert b"SUPER_SECRET_KEY" not in resp.data

    # 2. Attempt relative traversal
    relative_traversal = str(media_dir / ".." / "secret.env")
    resp2 = test_client.get(f"/media-file?path={relative_traversal}")
    assert resp2.status_code == 404
    assert b"SUPER_SECRET_KEY" not in resp2.data

    # 3. Legitimate file inside media_dir should succeed
    legit_file = media_dir / "gem.jpg"
    legit_file.write_bytes(b"\xFF\xD8\xFF\xE0legit_jpeg_data")
    resp3 = test_client.get(f"/media-file?path={legit_file}")
    assert resp3.status_code == 200
    assert resp3.data == b"\xFF\xD8\xFF\xE0legit_jpeg_data"


def test_csrf_protection_on_post_mutations():
    test_client = app.test_client()
    # POST without CSRF token must be blocked with HTTP 400
    resp = test_client.post("/white-sapphire/apply", data={"confirm_apply": "true"})
    assert resp.status_code == 400


def test_no_credentials_in_generated_reports_and_zips(tmp_path):
    catalog_file = tmp_path / "catalog.csv"
    with catalog_file.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=["Handle", "Title", "Variant SKU", "Type"])
        writer.writeheader()
        writer.writerow({"Handle": "gem-1", "Title": "Gem 1", "Variant SKU": "218", "Type": "Sapphire"})

    messages_file = tmp_path / "messages.csv"
    with messages_file.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=[
                "source_chat_id", "source_chat_title", "history_source", "message_id",
                "date", "message_kind", "media_container", "text", "has_media",
                "filename", "mime_type", "size_bytes", "width", "height",
                "duration_seconds", "grouped_id", "group_size"
            ]
        )
        writer.writeheader()
        writer.writerow({
            "source_chat_id": "123", "source_chat_title": "kanak products", "history_source": "live",
            "message_id": "1", "date": "2026-01-01T10:00:00+00:00", "message_kind": "document_image",
            "media_container": "document", "text": "YELLOW SAPPHIRE, 218", "has_media": "True",
            "filename": "218.JPG", "mime_type": "image/jpeg", "size_bytes": "500", "width": "100",
            "height": "100", "duration_seconds": "", "grouped_id": "", "group_size": ""
        })

    out_dir = tmp_path / "proposal"
    write_mapping_report(input_csv=messages_file, output_dir=out_dir, catalogue_csv=catalog_file)

    # Check all files in out_dir
    forbidden_tokens = ["shpat_", "api_hash", "TELEGRAM_API_ID", ".session", "api_token"]
    for path in out_dir.rglob("*"):
        if path.is_file() and path.suffix in (".md", ".json", ".csv"):
            text = path.read_text(encoding="utf-8", errors="ignore")
            for token in forbidden_tokens:
                assert token not in text, f"Sensitive token '{token}' leaked in {path.name}"

    # Check zip archive
    zip_path = out_dir / "telegram_media_mapping_proposal.zip"
    assert zip_path.exists()
    with zipfile.ZipFile(zip_path, "r") as zf:
        namelist = zf.namelist()
        for name in namelist:
            assert not name.endswith(".session")
            assert not name.endswith(".env")
            assert "token" not in name.lower()
