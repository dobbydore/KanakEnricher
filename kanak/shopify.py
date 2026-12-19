from __future__ import annotations
import html
import json
import mimetypes
import re
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any
import requests
from .config import SHOPIFY_API_VERSION, SHOPIFY_ADMIN_TOKEN, SHOPIFY_STORE
from .db import connect, log, now_iso

# After a write, Shopify's read path can lag briefly. Verification re-reads this many times,
# waiting VERIFY_DELAY_SECONDS between attempts, before reporting a genuine mismatch.
VERIFY_ATTEMPTS = 3
VERIFY_DELAY_SECONDS = 3.0

# Shopify rejects any query whose *requested* cost exceeds 1,000 points (connections are sized by `first`).
# 25 products x (variants 10 + media 10) is ~650 points; the old 100 x (250 + 100) was ~35,000 and always failed.
# Products that overflow the small inner pages are re-read one at a time with PRODUCT_READ_QUERY (~360 points).
PRODUCTS_QUERY = """
query KanakProducts($cursor: String) {
  products(first: 25, after: $cursor) {
    pageInfo { hasNextPage endCursor }
    nodes {
      id handle title productType descriptionHtml status tags seo { title description }
      media(first: 10) { nodes { id alt mediaContentType status } pageInfo { hasNextPage } }
      variants(first: 10) { nodes { id sku price } pageInfo { hasNextPage } }
    }
  }
}
"""

PRODUCT_READ_QUERY = """
query KanakProductDetail($id: ID!) {
  product(id: $id) {
    id handle title productType descriptionHtml status tags seo { title description }
    media(first: 100) { nodes { id alt mediaContentType status } }
    variants(first: 250) { nodes { id sku price } }
  }
}
"""


def _html_text(value: str | None) -> str:
    """Visible text of an HTML fragment: tags removed, entities decoded, whitespace collapsed."""
    text = html.unescape(value or "")
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _html_equivalent(submitted: str | None, live: str | None) -> bool:
    """Shopify normalizes/sanitizes HTML on write, so compare exact first, then visible text."""
    if (submitted or "").strip() == (live or "").strip():
        return True
    return _html_text(submitted) == _html_text(live)


def _require_shopify() -> None:
    if not SHOPIFY_STORE or "your-store" in SHOPIFY_STORE:
        raise RuntimeError("Set SHOPIFY_STORE in .env to your shop's myshopify.com domain.")
    if not SHOPIFY_ADMIN_TOKEN or "replace_me" in SHOPIFY_ADMIN_TOKEN:
        raise RuntimeError("Set SHOPIFY_ADMIN_TOKEN in .env. Keep it private.")

def graphql(query: str, variables: dict[str, Any] | None = None) -> dict[str, Any]:
    _require_shopify()
    url = f"https://{SHOPIFY_STORE}/admin/api/{SHOPIFY_API_VERSION}/graphql.json"
    headers = {"X-Shopify-Access-Token": SHOPIFY_ADMIN_TOKEN, "Content-Type": "application/json", "Accept": "application/json"}
    for attempt in range(5):
        response = requests.post(url, headers=headers, json={"query": query, "variables": variables or {}}, timeout=(15, 120))
        if response.status_code == 429 or response.status_code >= 500:
            if attempt == 4:
                response.raise_for_status()
            time.sleep(min(2 ** attempt, 15))
            continue
        if response.status_code in {401, 403}:
            raise RuntimeError(f"Shopify returned HTTP {response.status_code}. Check the Admin API token and scopes.")
        response.raise_for_status()
        payload = response.json()
        if payload.get("errors"):
            messages = "; ".join(str(err.get("message", err)) for err in payload["errors"])
            texts = [str(err.get("message", "")).lower() for err in payload["errors"]]
            throttled = any((err.get("extensions") or {}).get("code") == "THROTTLED" or "throttled" in t for err, t in zip(payload["errors"], texts))
            internal = any("internal error" in t or "something went wrong on our end" in t for t in texts)
            if (throttled or internal) and attempt < 4:
                time.sleep(4 * (attempt + 1))  # bucket refills ~50-100 points/s; a 650-point page needs several seconds
                continue
            raise RuntimeError(f"Shopify GraphQL error: {messages}")
        return payload.get("data", {})
    raise RuntimeError("Shopify GraphQL request failed after retries.")

def sync_products() -> dict[str, int]:
    products: list[dict[str, Any]] = []
    cursor = None
    while True:
        data = graphql(PRODUCTS_QUERY, {"cursor": cursor})
        connection = data.get("products") or {}
        for node in connection.get("nodes") or []:
            overflow = any(((node.get(k) or {}).get("pageInfo") or {}).get("hasNextPage") for k in ("variants", "media"))
            if overflow:
                node = graphql(PRODUCT_READ_QUERY, {"id": node["id"]}).get("product") or node
            products.append(node)
        page = connection.get("pageInfo") or {}
        if not page.get("hasNextPage"):
            break
        cursor = page.get("endCursor")
        if not cursor:
            raise RuntimeError("Shopify reported another page but did not return endCursor.")
    synced = now_iso()
    with connect() as conn:
        conn.execute("DELETE FROM shopify_products")
        conn.executemany("""INSERT OR REPLACE INTO shopify_products(product_id,handle,title,description_html,status,tags_json,variants_json,media_json,raw_json,synced_at)
            VALUES(?,?,?,?,?,?,?,?,?,?)""", [(
            product.get("id", ""), product.get("handle", ""), product.get("title", ""), product.get("descriptionHtml", ""),
            product.get("status", ""), json.dumps(product.get("tags", []), ensure_ascii=False),
            json.dumps((product.get("variants") or {}).get("nodes", []), ensure_ascii=False),
            json.dumps((product.get("media") or {}).get("nodes", []), ensure_ascii=False),
            json.dumps(product, ensure_ascii=False), synced,
        ) for product in products])
    log("shopify_sync", f"Synchronized {len(products)} existing Shopify products.", context={"products": len(products), "api_version": SHOPIFY_API_VERSION})
    return {"products": len(products)}

PRODUCTS_ANALYZE_QUERY = """
query KanakAnalyze($cursor: String) {
  products(first: 25, after: $cursor) {
    pageInfo { hasNextPage endCursor }
    nodes {
      id handle title productType tags descriptionHtml seo { title description }
      metafields(first: 25) { nodes { namespace key value } pageInfo { hasNextPage } }
      variants(first: 5) { nodes { sku } }
    }
  }
}
"""


def analyze_products(max_products: int = 0) -> dict[str, Any]:
    """Read the live store and report description/SEO uniqueness and metafield coverage."""
    products: list[dict[str, Any]] = []
    metafield_counts: Counter[str] = Counter()
    metafield_samples: dict[str, str] = {}
    metafield_truncated = 0
    cursor = None
    while True:
        data = graphql(PRODUCTS_ANALYZE_QUERY, {"cursor": cursor})
        connection = data.get("products") or {}
        for node in connection.get("nodes") or []:
            products.append(node)
            for mf in ((node.get("metafields") or {}).get("nodes") or []):
                key = f"{mf.get('namespace')}.{mf.get('key')}"
                metafield_counts[key] += 1
                metafield_samples.setdefault(key, (mf.get("value") or "")[:100])
            if ((node.get("metafields") or {}).get("pageInfo") or {}).get("hasNextPage"):
                metafield_truncated += 1
            if max_products and len(products) >= max_products:
                break
        if max_products and len(products) >= max_products:
            break
        page = connection.get("pageInfo") or {}
        if not page.get("hasNextPage"):
            break
        cursor = page.get("endCursor")

    descriptions = [_html_text(p.get("descriptionHtml")) for p in products]
    seo_titles = [((p.get("seo") or {}).get("title") or "").strip() for p in products]
    seo_descs = [((p.get("seo") or {}).get("description") or "").strip() for p in products]
    return {
        "products": products,
        "count": len(products),
        "desc_empty": sum(1 for d in descriptions if not d),
        "desc_unique": len(set(descriptions)),
        "desc_top": Counter(descriptions).most_common(10),
        "seo_title_empty": sum(1 for s in seo_titles if not s),
        "seo_title_unique": len(set(seo_titles)),
        "seo_desc_empty": sum(1 for s in seo_descs if not s),
        "seo_desc_unique": len(set(seo_descs)),
        "metafield_counts": metafield_counts,
        "metafield_samples": metafield_samples,
        "metafield_truncated": metafield_truncated,
    }


def get_live_product(product_id: str) -> dict[str, Any] | None:
    """Fetch fresh product record from live Shopify store."""
    try:
        data = graphql(PRODUCT_READ_QUERY, {"id": product_id})
        return data.get("product")
    except Exception as exc:
        log("shopify_read_failed", f"Could not read live product {product_id}: {exc}", level="WARNING")
        return None

def backup_product(product: dict[str, Any]) -> Path:
    """Save a pre-write machine-readable backup of product state."""
    backup_dir = Path(__file__).resolve().parents[1] / "data" / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    clean_id = re.sub(r"[^0-9A-Za-z_-]", "_", str(product.get("id", "product")))
    filename = f"backup_{clean_id}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    backup_path = backup_dir / filename
    backup_path.write_text(json.dumps(product, indent=2, ensure_ascii=False), encoding="utf-8")
    return backup_path

def update_product(
    product_id: str,
    *,
    title: str | None = None,
    product_type: str | None = None,
    tags: str | list[str] | None = None,
    description_html: str | None = None,
    seo_title: str | None = None,
    seo_description: str | None = None,
    **forbidden_fields,
) -> dict[str, Any]:
    """
    Update allowed content fields on an existing Shopify product.
    Strictly forbids updating price, inventory, sku, variants, handle, vendor, or status.
    """
    if forbidden_fields:
        forbidden = list(forbidden_fields.keys())
        raise ValueError(f"Strict safety rule violated: cannot update fields {forbidden} through this tool.")

    product_input: dict[str, Any] = {"id": product_id}
    if title is not None:
        product_input["title"] = str(title).strip()
    if product_type is not None:
        product_input["productType"] = str(product_type).strip()
    if tags is not None:
        if isinstance(tags, list):
            product_input["tags"] = [str(t).strip() for t in tags if str(t).strip()]
        else:
            product_input["tags"] = [t.strip() for t in str(tags).split(",") if t.strip()]
    if description_html is not None:
        product_input["descriptionHtml"] = str(description_html)
    
    seo = {}
    if seo_title is not None:
        seo["title"] = str(seo_title).strip()
    if seo_description is not None:
        seo["description"] = str(seo_description).strip()
    if seo:
        product_input["seo"] = seo

    if len(product_input) == 1:
        return {"dry_run": True, "message": "No fields selected."}

    # 1. Fetch pre-mutation state and create backup
    live_before = get_live_product(product_id)
    if not live_before:
        raise RuntimeError(f"Could not read live product {product_id} for the pre-write backup; no changes were made.")
    backup_product(live_before)

    # 2. Execute mutation
    mutation = """
    mutation UpdateKanakProduct($product: ProductUpdateInput!) {
      productUpdate(product: $product) {
        product {
          id handle title productType tags descriptionHtml seo { title description }
        }
        userErrors { field message }
      }
    }
    """
    payload = graphql(mutation, {"product": product_input}).get("productUpdate") or {}
    errors = payload.get("userErrors") or []
    if errors:
        raise RuntimeError("Shopify product update failed: " + "; ".join(e.get("message", str(e)) for e in errors))
    
    updated_product = payload.get("product") or {}

    # 3. Post-write verification of every field that was requested.
    # Shopify's read path can briefly lag the write, so re-read a few times before declaring failure.
    def _verify(live: dict[str, Any]) -> str | None:
        expected = {}
        if title is not None:
            expected["title"] = product_input["title"]
        if product_type is not None:
            expected["productType"] = product_input["productType"]
        for field, want in expected.items():
            got = live.get(field)
            if got != want:
                return f"{field} is '{got}', expected '{want}'"
        if description_html is not None:
            if not _html_equivalent(product_input["descriptionHtml"], live.get("descriptionHtml")):
                return "descriptionHtml content differs from what was submitted."
        if tags is not None:
            got_tags = live.get("tags")
            if got_tags is not None and set(map(str, got_tags)) != set(product_input["tags"]):
                return f"tags are '{got_tags}', expected '{product_input['tags']}'"
        if seo:
            live_seo = live.get("seo") or {}
            if "title" in seo:
                got = live_seo.get("title")
                # Shopify stores null when the SEO title equals the product title (it is then "default").
                if got != seo["title"] and not (got is None and seo["title"] == (live.get("title") or "").strip()):
                    return f"seo.title is '{got}', expected '{seo['title']}'"
            if "description" in seo:
                got = live_seo.get("description")
                if got != seo["description"] and not (got is None and seo["description"] == _html_text(live.get("descriptionHtml"))):
                    return f"seo.description is '{got}', expected '{seo['description']}'"
        return None

    live_after = None
    problem = "could not read live product after update."
    for attempt in range(max(1, VERIFY_ATTEMPTS)):
        live_after = get_live_product(product_id)
        problem = "could not read live product after update." if live_after is None else _verify(live_after)
        if problem is None:
            break
        if attempt < max(1, VERIFY_ATTEMPTS) - 1 and VERIFY_DELAY_SECONDS:
            time.sleep(VERIFY_DELAY_SECONDS)
    if problem is not None:
        raise RuntimeError(f"Post-write verification failed for {product_id}: {problem}")

    log("shopify_update", f"Updated and verified content fields for {product_id}.", context={"product_id": product_id, "fields": list(product_input.keys())})
    return updated_product

PRODUCT_METAFIELD_QUERY = """
query KanakProductMetafield($id: ID!, $namespace: String!, $key: String!) {
  product(id: $id) {
    id
    metafield(namespace: $namespace, key: $key) { id namespace key value updatedAt }
  }
}
"""


def set_product_metafield(
    product_id: str,
    namespace: str,
    key: str,
    value: str,
    mf_type: str = "single_line_text_field",
) -> dict[str, Any]:
    """Set one product metafield with a pre-write backup and a verified read-back."""
    value = (value or "").strip()
    if not value:
        return {"skipped": True, "reason": "empty value"}
    before = (graphql(PRODUCT_METAFIELD_QUERY, {"id": product_id, "namespace": namespace, "key": key}).get("product") or {})
    backup_product({"id": product_id, "namespace": namespace, "key": key, "previous_metafield": before.get("metafield")})
    mutation = """
    mutation SetKanakMetafield($metafields: [MetafieldsSetInput!]!) {
      metafieldsSet(metafields: $metafields) {
        metafields { id namespace key value }
        userErrors { field message }
      }
    }
    """
    payload = graphql(mutation, {"metafields": [{"ownerId": product_id, "namespace": namespace, "key": key, "type": mf_type, "value": value}]}).get("metafieldsSet") or {}
    errors = payload.get("userErrors") or []
    if errors:
        raise RuntimeError("metafieldsSet failed: " + "; ".join(e.get("message", str(e)) for e in errors))

    problem = "metafield did not match after write."
    for attempt in range(max(1, VERIFY_ATTEMPTS)):
        after = (graphql(PRODUCT_METAFIELD_QUERY, {"id": product_id, "namespace": namespace, "key": key}).get("product") or {})
        got = (after.get("metafield") or {}).get("value")
        if got == value:
            problem = None
            break
        problem = f"metafield {namespace}.{key} is {got!r}, expected {value!r}"
        if attempt < max(1, VERIFY_ATTEMPTS) - 1 and VERIFY_DELAY_SECONDS:
            time.sleep(VERIFY_DELAY_SECONDS)
    if problem is not None:
        raise RuntimeError(f"Post-write verification failed for {product_id}: {problem}")

    log("shopify_metafield", f"Set and verified metafield {namespace}.{key} for {product_id}.", context={"product_id": product_id})
    return {"skipped": False, "namespace": namespace, "key": key}


def upload_product_media(product_id: str, media_items: list[dict[str, Any]], alt_text: str = "") -> dict[str, Any]:
    """
    Stage local image/video files, attach them to existing product, and verify processing.
    """
    if not media_items:
        return {"attached": 0, "skipped": 0, "media_ids": []}
    valid: list[dict[str, Any]] = []
    for item in media_items:
        path = Path(item.get("file_path", ""))
        digest = item.get("sha256", "")
        if not path.is_file() or not digest:
            continue
        valid.append({**item, "path": path})
    if not valid:
        return {"attached": 0, "skipped": len(media_items), "media_ids": []}
    with connect() as conn:
        already = {r[0] for r in conn.execute("SELECT sha256 FROM uploaded_media WHERE product_id=?", (product_id,)).fetchall()}
    todo = [item for item in valid if item["sha256"] not in already]
    if not todo:
        return {"attached": 0, "skipped": len(media_items), "media_ids": []}

    staged_input = []
    for item in todo:
        path = item["path"]
        mime_type = item.get("mime_type") or mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        kind = item.get("media_type")
        resource = "VIDEO" if kind == "VIDEO" else "PRODUCT_IMAGE"
        target = {"resource": resource, "filename": path.name, "mimeType": mime_type, "httpMethod": "POST"}
        if resource == "VIDEO":
            target["fileSize"] = str(path.stat().st_size)
        staged_input.append(target)
    stage_mutation = """
    mutation StageKanakUploads($input: [StagedUploadInput!]!) {
      stagedUploadsCreate(input: $input) {
        stagedTargets { url resourceUrl parameters { name value } }
        userErrors { field message }
      }
    }
    """
    staged_payload = graphql(stage_mutation, {"input": staged_input}).get("stagedUploadsCreate") or {}
    errors = staged_payload.get("userErrors") or []
    if errors:
        raise RuntimeError("Could not stage uploads: " + "; ".join(e.get("message", str(e)) for e in errors))
    targets = staged_payload.get("stagedTargets") or []
    if len(targets) != len(todo):
        raise RuntimeError(f"Shopify returned {len(targets)} staged targets for {len(todo)} files.")

    media_inputs = []
    uploaded_digests = []
    for item, target in zip(todo, targets):
        path = item["path"]
        params = {p["name"]: p["value"] for p in target.get("parameters", [])}
        mime_type = item.get("mime_type") or mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        with path.open("rb") as handle:
            response = requests.post(target["url"], data=params, files={"file": (path.name, handle, mime_type)}, timeout=(30, 600))
        if response.status_code not in (200, 201, 204):
            raise RuntimeError(f"Staged upload failed for {path.name}: HTTP {response.status_code} {response.text[:300]}")
        content_type = "VIDEO" if item.get("media_type") == "VIDEO" else "IMAGE"
        product_alt = (alt_text or item.get("alt", "") or "Gemstone product media").strip()[:512]
        media_inputs.append({"originalSource": target["resourceUrl"], "mediaContentType": content_type, "alt": product_alt})
        uploaded_digests.append(item["sha256"])

    mutation = """
    mutation CreateKanakProductMedia($productId: ID!, $media: [CreateMediaInput!]!) {
      productCreateMedia(productId: $productId, media: $media) {
        media { id alt mediaContentType status }
        mediaUserErrors { field message }
      }
    }
    """
    attach_payload = graphql(mutation, {"productId": product_id, "media": media_inputs}).get("productCreateMedia") or {}
    errors = attach_payload.get("mediaUserErrors") or []
    if errors:
        raise RuntimeError("Uploaded files but Shopify could not create media: " + "; ".join(e.get("message", str(e)) for e in errors))
    nodes = attach_payload.get("media") or []

    # Record the idempotency rows NOW: the files are already attached. If the processing check below times out,
    # a retry must not stage and attach the same files a second time.
    new_ids = [n.get("id", "") for n in nodes]
    with connect() as conn:
        conn.executemany("INSERT OR IGNORE INTO uploaded_media(product_id,sha256,media_id,uploaded_at) VALUES(?,?,?,?)",
                         [(product_id, digest, (new_ids[i] if i < len(new_ids) else ""), now_iso()) for i, digest in enumerate(uploaded_digests)])
    log("shopify_media", f"Attached {len(media_inputs)} media item(s) to {product_id}.", context={"product_id": product_id, "sha256s": uploaded_digests})

    # Verify processing of the media we just attached (not older media on the product). Videos can take a minute.
    if any(item.get("media_type") == "VIDEO" for item in todo):
        wanted = {i for i in new_ids if i}
        ready = False
        for _ in range(30):
            product_detail = get_live_product(product_id)
            live_media = [m for m in ((product_detail or {}).get("media") or {}).get("nodes", []) if not wanted or m.get("id") in wanted]
            if any(m.get("status") == "FAILED" for m in live_media):
                raise RuntimeError("One or more uploaded media files failed processing in Shopify.")
            videos = [m for m in live_media if m.get("mediaContentType") == "VIDEO"]
            if videos and all(m.get("status") == "READY" for m in videos):
                ready = True
                break
            time.sleep(2)
        if not ready:
            raise RuntimeError("Timed out waiting for uploaded video(s) to finish processing in Shopify; they are attached and recorded, so do not re-upload.")

    return {"attached": len(media_inputs), "skipped": len(media_items) - len(todo), "media_ids": [n.get("id", "") for n in nodes]}