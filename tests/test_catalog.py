from kanak.catalog import normalize_sku
from kanak.matching import make_product_copy


def test_normalize_sku_export_prefix_and_zero_padding():
    assert normalize_sku("'00002443") == "2443"
    assert normalize_sku("00002320") == "2320"
    assert normalize_sku(" ABC-12 ") == "ABC12"
    assert normalize_sku("") == ""


def test_description_draft_uses_only_supplied_attributes():
    draft = make_product_copy({
        "title": "Irani Firoza 8.75 Carat",
        "sku": "'00002443",
        "carat": "8.75",
        "shape": "Oval",
        "product_type": "Gemstone",
    })
    assert "Irani Firoza 8.75 Carat" in draft["description_html"]
    assert "8.75 carat" in draft["description_html"]
    assert "2443" in draft["description_html"]
    assert "certification" in draft["description_html"]
    assert "untreated" not in draft["description_html"].lower()
    assert len(draft["seo_description"]) <= 158


def test_description_html_escapes_catalogue_values():
    draft = make_product_copy({"title": "<script>alert(1)</script>", "sku": "X&Y"})
    assert "<script>" not in draft["description_html"]
    assert "&lt;script&gt;" in draft["description_html"]
    assert "X&amp;Y" in draft["description_html"]
