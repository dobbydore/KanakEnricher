from datetime import datetime, timezone
from types import SimpleNamespace

from kanak.telegram_inspect import build_candidate_blocks, build_summary, classify_message, write_report


def fake_message(**overrides):
    values = {
        "id": 10,
        "date": datetime(2026, 10, 16, 12, 0, tzinfo=timezone.utc),
        "message": "YELLOW SAPPHIRE, 2312",
        "photo": None,
        "document": None,
        "media": None,
        "grouped_id": None,
        "action": None,
        "file": None,
        "voice": None,
        "video_note": None,
        "sticker": None,
        "gif": None,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_text_label_candidates_and_numeric_tokens():
    row = classify_message(fake_message())
    assert row["message_kind"] == "text_only"
    assert row["numeric_tokens"] == "2312"
    assert row["label_candidate"] is True
    assert row["has_media"] is False


def test_document_video_metadata():
    filename_attr = SimpleNamespace(file_name="2313.MP4")
    video_attr = SimpleNamespace()
    video_attr.__class__.__name__
    doc = SimpleNamespace(mime_type="video/mp4", size=123456, attributes=[filename_attr, video_attr])
    # SimpleNamespace cannot alter an instance's class name, so MIME drives video classification.
    msg = fake_message(id=11, message="", document=doc,
                       file=SimpleNamespace(name="2313.MP4", mime_type="video/mp4", size=123456),
                       media=SimpleNamespace())
    row = classify_message(msg)
    assert row["message_kind"] == "document_video"
    assert row["filename"] == "2313.MP4"
    assert row["size_bytes"] == 123456
    assert row["extension"] == ".mp4"
    assert row["filename_numeric_tokens"] == "2313"


def test_photo_album_and_candidate_blocks():
    rows = [
        classify_message(fake_message(id=1, message="firoza, 1665")),
        classify_message(fake_message(id=2, message="", photo=object(), grouped_id=44,
                                      file=SimpleNamespace(name="", mime_type="image/jpeg", size=50))),
        classify_message(fake_message(id=3, message="", document=SimpleNamespace(mime_type="image/jpeg", size=60, attributes=[]),
                                      file=SimpleNamespace(name="1665.JPG", mime_type="image/jpeg", size=60))),
        classify_message(fake_message(id=4, message="emerald, 672")),
    ]
    assert rows[1]["message_kind"] == "photo"
    assert rows[2]["message_kind"] == "document_image"
    blocks = build_candidate_blocks(rows)
    assert len(blocks) == 2
    assert blocks[0]["media_message_count"] == 2
    assert "NOT confirmed" in blocks[0]["inspection_note"]
    summary = build_summary(rows, "kanak products", "123", 500)
    assert summary["messages_scanned"] == 4
    assert summary["multi_message_albums"] == 0  # only one message in this synthetic grouped album


def test_preamble_media_is_not_dropped_from_candidate_blocks():
    rows = [
        classify_message(fake_message(id=1, message="", document=SimpleNamespace(mime_type="video/mp4", size=9, attributes=[]),
                                      file=SimpleNamespace(name="unknown.mp4", mime_type="video/mp4", size=9))),
        classify_message(fake_message(id=2, message="YELLOW SAPPHIRE, 2312")),
    ]
    blocks = build_candidate_blocks(rows)
    assert len(blocks) == 2
    assert blocks[0]["media_message_count"] == 1
    assert "no candidate label precedes it" in blocks[0]["inspection_note"]


def test_report_outputs_review_files(tmp_path):
    rows = [classify_message(fake_message(id=1, message="STAR RUBY, 2347"))]
    folder = write_report(rows, "kanak products", "123", 500, tmp_path, [])
    assert (folder / "report.md").exists()
    assert (folder / "summary.json").exists()
    assert (folder / "messages.csv").exists()
    assert (folder / "candidate_blocks.csv").exists()
    assert (folder / "telegram_inspection_report.zip").exists()


def test_service_message_classification():
    msg = fake_message(id=99, message="", action=SimpleNamespace())
    row = classify_message(msg)
    assert row["message_kind"] == "service"
    assert row["media_container"] == "service"
    assert row["has_media"] is False


def test_captioned_and_captionless_album_members():
    album_id = 987654321
    m1 = fake_message(
        id=201,
        message="EMERALD, 672",
        grouped_id=album_id,
        document=SimpleNamespace(mime_type="image/jpeg", size=2048, attributes=[]),
        file=SimpleNamespace(name="672_1.JPG", mime_type="image/jpeg", size=2048),
        media=SimpleNamespace(),
    )
    m2 = fake_message(
        id=202,
        message="",
        grouped_id=album_id,
        document=SimpleNamespace(mime_type="image/jpeg", size=2048, attributes=[]),
        file=SimpleNamespace(name="672_2.JPG", mime_type="image/jpeg", size=2048),
        media=SimpleNamespace(),
    )
    r1 = classify_message(m1)
    r2 = classify_message(m2)
    assert r1["grouped_id"] == str(album_id)
    assert r2["grouped_id"] == str(album_id)
    assert r1["text"] == "EMERALD, 672"
    assert r2["text"] == ""

    blocks = build_candidate_blocks([r1, r2])
    assert len(blocks) == 1
    assert blocks[0]["media_message_count"] == 2
    assert blocks[0]["grouped_ids"] == str(album_id)

    summary = build_summary([r1, r2], "kanak products", "123", 500)
    assert summary["multi_message_albums"] == 1


def test_repeated_filenames_distinction():
    # Multiple messages with identical filename
    m1 = fake_message(
        id=301,
        message="YELLOW SAPPHIRE, 218",
        document=SimpleNamespace(mime_type="image/jpeg", size=500, attributes=[]),
        file=SimpleNamespace(name="photo.JPG", mime_type="image/jpeg", size=500),
        media=SimpleNamespace(),
    )
    m2 = fake_message(
        id=302,
        message="YELLOW SAPPHIRE, 201",
        document=SimpleNamespace(mime_type="image/jpeg", size=600, attributes=[]),
        file=SimpleNamespace(name="photo.JPG", mime_type="image/jpeg", size=600),
        media=SimpleNamespace(),
    )
    r1 = classify_message(m1)
    r2 = classify_message(m2)
    assert r1["filename"] == "photo.JPG"
    assert r2["filename"] == "photo.JPG"
    assert r1["message_id"] != r2["message_id"]


def test_missing_metadata_safeguard():
    # Corrupt or missing attributes
    m = fake_message(id=401, message=None, photo=None, document=None, file=None)
    row = classify_message(m)
    assert row["message_kind"] == "empty_or_other"
    assert row["has_media"] is False
    assert row["filename"] == ""
    assert row["size_bytes"] is None

