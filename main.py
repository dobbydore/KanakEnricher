from __future__ import annotations
import argparse
import csv
import json
import os
import re
import secrets
import hmac
import sys
import time
from collections import Counter
from pathlib import Path

if sys.stdout and hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if sys.stderr and hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from urllib.parse import quote
from flask import Flask, abort, flash, redirect, render_template, request, send_file, session, url_for
from werkzeug.utils import secure_filename

from kanak.catalog import (
    import_catalog_csv, get_catalog_items, get_catalog_by_handle,
    stats, audit_catalog, normalize_sku
)
from kanak.config import (
    FLASK_SECRET_KEY, HOST, PORT, MEDIA_DIR, MAX_UPLOAD_MB, SHOPIFY_API_VERSION,
    SHOPIFY_STORE, SHOPIFY_WRITE_ENABLED, TELEGRAM_GROUP, telegram_session_file
)
from kanak.db import connect, init_db, log, now_iso
from kanak.jobs import get_job, submit
from kanak.matching import build_review_rows, get_skipped_not_in_catalogue_rows
from kanak.shopify import (
    sync_products, update_product, upload_product_media, get_live_product, graphql, analyze_products,
    set_product_metafield, _html_text as _plain_text,
)
from kanak.telegram_sync import login as telegram_login, run_scan
from kanak.telegram_inspect import run_inspection
from kanak.telegram_diagnose import run_diagnose, run_dialogs
from kanak.telegram_map import (
    write_mapping_report, latest_messages_csv, latest_media_items_csv,
    apply_mapping_proposal, HIGH_CONFIDENCE_STATUSES,
)
from kanak.white_sapphire import (
    WHITE_SAPPHIRE_SKUS, WHITE_SAPPHIRE_TITLES, WHITE_SAPPHIRE_PROVENANCE,
    WHITE_SAPPHIRE_MEDIA, build_white_sapphire_plan_for_sku,
    normalize_white_sapphire_tags, is_white_sapphire_sku
)

BASE_DIR = Path(__file__).resolve().parent
UPLOAD_DIR = BASE_DIR / "data" / "uploads"
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
app = Flask(__name__)
app.secret_key = FLASK_SECRET_KEY
app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_MB * 1024 * 1024

init_db()


@app.before_request
def protect_post_forms():
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        expected = session.get("_csrf_token", "")
        supplied = request.form.get("_csrf", "")
        if not expected or not supplied or not hmac.compare_digest(expected, supplied):
            abort(400, description="Form security token was missing or expired. Reload the page and retry.")

@app.context_processor
def inject_csrf_token():
    token = session.get("_csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["_csrf_token"] = token
    return {"csrf_token": token}

@app.template_filter("filesize")
def filesize(value):
    try:
        size = Path(value).stat().st_size
        for unit in ("B", "KB", "MB", "GB"):
            if size < 1024 or unit == "GB":
                return f"{size:.1f} {unit}" if unit != "B" else f"{size} B"
            size /= 1024
    except Exception:
        return ""

@app.context_processor
def inject_globals():
    return {"write_enabled": SHOPIFY_WRITE_ENABLED, "shopify_store": SHOPIFY_STORE, "api_version": SHOPIFY_API_VERSION}

@app.route("/")
def index():
    current = stats()
    with connect() as conn:
        conflicts = conn.execute("""SELECT COUNT(*) FROM (SELECT sku_norm FROM catalog_items WHERE sku_norm<>'' GROUP BY sku_norm HAVING COUNT(*)>1)""").fetchone()[0]
        matched_rows = build_review_rows(status_filter="matched") if current["catalog_products"] and current["shopify_products"] else []
        matched_count = len(matched_rows)
        unmatched_media = conn.execute("SELECT COUNT(*) FROM telegram_media WHERE sku_norm='' ").fetchone()[0]
        logs = [dict(r) for r in conn.execute("SELECT * FROM operations_log ORDER BY id DESC LIMIT 8").fetchall()]
    return render_template("index.html", stats=current, conflicts=conflicts, matched_count=matched_count, unmatched_media=unmatched_media, logs=logs)

@app.route("/catalog/import", methods=["POST"])
def catalog_import():
    upload = request.files.get("catalog_csv")
    if not upload or not upload.filename:
        flash("Choose your Shopify product CSV export first.", "error")
        return redirect(url_for("index"))
    filename = secure_filename(upload.filename)
    if not filename.lower().endswith(".csv"):
        flash("The catalogue file must be a .csv file.", "error")
        return redirect(url_for("index"))
    saved = UPLOAD_DIR / filename
    upload.save(saved)
    try:
        result = import_catalog_csv(saved)
    except Exception as exc:
        flash(f"CSV import failed: {exc}", "error")
        return redirect(url_for("index"))
    flash(f"Imported {result['products']:,} unique handles from {result['csv_rows']:,} CSV rows; {result['sku_conflict_values']} normalized SKU conflicts need review.", "success")
    return redirect(url_for("review"))

@app.route("/shopify/sync", methods=["POST"])
def shopify_sync():
    job_id = submit("Shopify read-only sync", sync_products)
    flash(f"Shopify sync started. Job: {job_id}", "info")
    return redirect(url_for("job_page", job_id=job_id))

@app.route("/telegram/scan", methods=["POST"])
def telegram_scan():
    group = (request.form.get("group") or TELEGRAM_GROUP).strip()
    try:
        limit = int(request.form.get("limit", "500") or 500)
        if limit < 0:
            raise ValueError
    except ValueError:
        flash("Message limit must be a non-negative integer (0 means all history).", "error")
        return redirect(url_for("index"))
    job_id = submit("Telegram media scan", run_scan, group or None, limit)
    flash(f"Telegram scan started. Job: {job_id}", "info")
    return redirect(url_for("job_page", job_id=job_id))

@app.route("/jobs/<job_id>")
def job_page(job_id: str):
    job = get_job(job_id)
    if not job:
        abort(404)
    return render_template("job.html", job=job)

@app.route("/white-sapphire")
def white_sapphire_page():
    all_rows = build_review_rows(status_filter="white-sapphire")
    rows_by_sku: dict[str, dict] = {}
    for r in all_rows:
        if r.get("sku_norm"):
            rows_by_sku.setdefault(r["sku_norm"], r)
    targets = []
    for sku in WHITE_SAPPHIRE_SKUS:
        matched_row = rows_by_sku.get(sku)
        if matched_row and matched_row.get("white_sapphire_plan"):
            targets.append(matched_row["white_sapphire_plan"])
        else:
            plan = build_white_sapphire_plan_for_sku(sku, matched_row or {}, None)
            targets.append(plan)
    
    matched_count = sum(1 for t in targets if t.get("handle"))
    live_synced_count = sum(1 for t in targets if t.get("status") == "READY_FOR_17_SKU_CORRECTION")
    return render_template("white_sapphire.html", targets=targets, matched_count=matched_count, live_synced_count=live_synced_count)

@app.route("/white-sapphire/apply", methods=["POST"])
def apply_white_sapphire():
    if not request.form.get("confirm_apply"):
        flash("You must check the confirmation box to proceed with the White Sapphire update.", "error")
        return redirect(url_for("white_sapphire_page"))
    
    all_rows = build_review_rows(status_filter="white-sapphire")
    targets = [r for r in all_rows if r.get("is_white_sapphire")]
    
    if not SHOPIFY_WRITE_ENABLED:
        log("dry_run_white_sapphire", f"Dry run: prepared changes for {len(targets)} White Sapphire targets; live writes disabled.", context={"targets": len(targets)})
        flash(f"Dry run only: prepared field and media updates for {len(targets)} White Sapphire targets. To enable writes, set SHOPIFY_WRITE_ENABLED=true in .env and restart.", "info")
        return redirect(url_for("white_sapphire_page"))
    
    update_fields = bool(request.form.get("update_fields"))
    attach_media = bool(request.form.get("attach_media"))
    if not update_fields and not attach_media:
        flash("Choose at least one operation: update content fields and/or attach media.", "error")
        return redirect(url_for("white_sapphire_page"))
    
    success_count = 0
    errors = []
    for r in targets:
        plan = r.get("white_sapphire_plan")
        if not plan or plan.get("status") != "READY_FOR_17_SKU_CORRECTION":
            continue
        product_id = (r.get("shopify") or {}).get("product_id")
        if not product_id:
            errors.append(f"SKU {r['sku_norm']}: no unique live Shopify product to update.")
            log("white_sapphire_apply_error", f"Skipped SKU {r['sku_norm']}: no unique live Shopify product.", level="WARNING")
            continue
        try:
            operated = False
            if update_fields:
                update_product(
                    product_id,
                    title=plan["changes"]["title"]["after"],
                    product_type=plan["changes"]["product_type"]["after"],
                    tags=plan["changes"]["tags"]["after"],
                )
                operated = True
            if attach_media and r.get("pending_media"):
                upload_product_media(product_id, r["pending_media"], alt_text=plan["changes"]["title"]["after"])
                operated = True
            if not operated:
                continue
            success_count += 1
            log("white_sapphire_apply", f"Successfully applied White Sapphire corrections to {r['handle']}.", context={"sku": r["sku_norm"], "product_id": product_id})
        except Exception as exc:
            errors.append(f"SKU {r['sku_norm']}: {exc}")
            log("white_sapphire_apply_error", f"Error updating SKU {r['sku_norm']}: {exc}", level="ERROR")

    if errors:
        flash(f"Completed {success_count} updates with {len(errors)} error(s): " + "; ".join(errors[:3]), "error")
    else:
        flash(f"Successfully updated and verified all {success_count} approved White Sapphire products in Shopify!", "success")
    return redirect(url_for("white_sapphire_page"))

@app.route("/skipped")
def skipped_page():
    items = get_skipped_not_in_catalogue_rows()
    return render_template("skipped.html", items=items)

@app.route("/conflicts")
def conflicts_page():
    items = get_catalog_items()
    from collections import defaultdict
    by_norm = defaultdict(list)
    for i in items:
        if i.get("sku_norm"):
            by_norm[i["sku_norm"]].append(i)
    csv_conflicts = []
    for norm, group in by_norm.items():
        if len(group) > 1:
            csv_conflicts.append({
                "sku_norm": norm,
                "handles": [g["handle"] for g in group],
                "titles": [g["title"] for g in group],
            })
    return render_template("conflicts.html", csv_conflicts=csv_conflicts)

@app.route("/review")
def review():
    q = request.args.get("q", "").strip()
    status_filter = request.args.get("status", "all")
    try:
        page = max(1, int(request.args.get("page", "1") or 1))
    except (TypeError, ValueError):
        page = 1
    rows = build_review_rows(q, status_filter)
    per_page = 60
    total = len(rows)
    pages = max(1, (total + per_page - 1) // per_page)
    page = min(page, pages)
    start = (page - 1) * per_page
    return render_template("review.html", rows=rows[start:start+per_page], q=q, status_filter=status_filter, page=page, pages=pages, total=total)

@app.route("/product/<path:handle>")
def product_detail(handle: str):
    rows = build_review_rows()
    row = next((r for r in rows if r["handle"] == handle), None)
    if not row:
        abort(404)
    with connect() as conn:
        live = conn.execute("SELECT raw_json FROM shopify_products WHERE product_id=?", ((row.get("shopify") or {}).get("product_id", ""),)).fetchone() if row.get("shopify") else None
    shopify_raw = json.loads(live["raw_json"]) if live else {}
    seo = shopify_raw.get("seo") or {}
    return render_template("product.html", row=row, shopify_seo=seo)

@app.route("/product/<path:handle>/apply", methods=["POST"])
def apply_product(handle: str):
    rows = build_review_rows()
    row = next((r for r in rows if r["handle"] == handle), None)
    if not row:
        abort(404)
    if not request.form.get("confirm_apply"):
        flash("Tick the confirmation box to proceed.", "error")
        return redirect(url_for("product_detail", handle=handle))
    if row["match_status"] not in {"matched", "white-sapphire-ready"} or not row.get("shopify"):
        flash("Writes are blocked unless the CSV SKU matches exactly one Shopify variant and one CSV product.", "error")
        return redirect(url_for("product_detail", handle=handle))
    
    do_ws_fields = bool(request.form.get("apply_white_sapphire_fields")) and row.get("is_white_sapphire")
    if do_ws_fields and (row.get("white_sapphire_plan") or {}).get("status") != "READY_FOR_17_SKU_CORRECTION":
        flash(f"White Sapphire fields are blocked: plan status is {(row.get('white_sapphire_plan') or {}).get('status')}.", "error")
        return redirect(url_for("product_detail", handle=handle))
    do_description = bool(request.form.get("description"))
    do_seo = bool(request.form.get("seo"))
    do_media = bool(request.form.get("media"))
    
    title = row["proposed_title"] if do_ws_fields else None
    product_type = row["proposed_type"] if do_ws_fields else None
    tags = row["proposed_tags"] if do_ws_fields else None
    description_html = request.form.get("description_html", row["generated"]["description_html"]) if do_description else None
    seo_title = request.form.get("seo_title", row["generated"]["seo_title"]) if do_seo else None
    seo_description = request.form.get("seo_description", row["generated"]["seo_description"]) if do_seo else None
    
    if not any([do_ws_fields, do_description, do_seo, do_media]):
        flash("Choose at least one operation.", "error")
        return redirect(url_for("product_detail", handle=handle))
    if do_media and row.get("media_issue"):
        flash("Media matching is ambiguous because the SKU belongs to multiple CSV items. Resolve the conflict first.", "error")
        return redirect(url_for("product_detail", handle=handle))
    
    product_id = row["shopify"]["product_id"]
    if not SHOPIFY_WRITE_ENABLED:
        log("dry_run", f"Prepared selected changes for {product_id}; writes are disabled.", context={"handle": handle, "ws_fields": do_ws_fields, "description": do_description, "seo": do_seo, "media": do_media})
        flash("Dry run only: no Shopify changes were made. To enable writes, set SHOPIFY_WRITE_ENABLED=true in .env, restart the app, then review and confirm again.", "info")
        return redirect(url_for("product_detail", handle=handle))
    try:
        results = []
        if do_ws_fields or do_description or do_seo:
            result = update_product(
                product_id,
                title=title,
                product_type=product_type,
                tags=tags,
                description_html=description_html,
                seo_title=seo_title,
                seo_description=seo_description,
            )
            results.append("content fields updated and verified")
        if do_media:
            media_result = upload_product_media(product_id, row["pending_media"], alt_text=row["title"])
            results.append(f"{media_result['attached']} media attached; {media_result['skipped']} skipped/already processed")
        log("product_apply", f"Applied updates to handle {handle}.", context={"product_id": product_id, "ws_fields": do_ws_fields, "description": do_description, "seo": do_seo, "media": do_media})
        flash("Completed: " + "; ".join(results) + ". Product status, price, variants and inventory were not changed.", "success")
    except Exception as exc:
        log("product_apply", f"Update failed for handle {handle}: {exc}", level="ERROR", context={"product_id": product_id})
        flash(f"Update failed: {exc}", "error")
    return redirect(url_for("product_detail", handle=handle))

@app.route("/media-file")
def local_media():
    requested = (request.args.get("path") or "").strip()
    if not requested:
        abort(404)
    path = Path(requested).resolve()
    allowed = MEDIA_DIR.resolve()
    if allowed not in path.parents or not path.is_file():
        abort(404)
    return send_file(path, conditional=True)

@app.route("/settings")
def settings():
    from kanak.config import TELEGRAM_API_ID, TELEGRAM_API_HASH, TELEGRAM_GROUP
    return render_template("settings.html", has_shop=bool(SHOPIFY_STORE and SHOPIFY_STORE != "your-store.myshopify.com"), has_token=bool(os.getenv("SHOPIFY_ADMIN_TOKEN", "").strip() and "replace_me" not in os.getenv("SHOPIFY_ADMIN_TOKEN", "")), has_tg_api=bool(TELEGRAM_API_ID and TELEGRAM_API_HASH), has_tg_group=bool(TELEGRAM_GROUP), has_tg_session=telegram_session_file().exists())

@app.errorhandler(413)
def too_large(_err):
    flash(f"File exceeds the configured upload limit ({MAX_UPLOAD_MB} MB).", "error")
    return redirect(url_for("index"))

@app.errorhandler(Exception)
def handle_unexpected(exc):
    from werkzeug.exceptions import HTTPException
    if isinstance(exc, HTTPException):
        return exc
    app.logger.exception("Unhandled application error")
    return render_template("error.html", error=str(exc)), 500


def _find_row(rows, sku: str = "", handle: str = ""):
    """Row for a SKU (normalized) or handle; None if absent."""
    if sku:
        norm = normalize_sku(sku)
        return next((r for r in rows if r.get("sku_norm") == norm), None)
    return next((r for r in rows if r["handle"] == handle), None)


def _classify_error(message: str) -> str:
    text = (message or "").lower()
    if "does not permit more than" in text and "video" in text:
        return "plan_video_limit"
    if "failed processing" in text:
        return "media_processing_failed"
    if "internal error" in text or "something went wrong on our end" in text:
        return "shopify_internal_error"
    if "verification failed" in text:
        return "verification_failed"
    if "could not stage" in text:
        return "media_stage_failed"
    if "metafield" in text:
        return "metafield_error"
    if "product/myshopify" in text or "http 40" in text or "http 42" in text:
        return "auth_or_http"
    return "other"


def main():
    parser = argparse.ArgumentParser(
        prog="kanak",
        description="Kanak Enricher: Loose gemstones catalogue and Telegram media enrichment tool"
    )
    subparsers = parser.add_subparsers(dest="command", help="Available subcommands")

    # 1. serve
    p_serve = subparsers.add_parser("serve", help="Run local review web interface (default)")
    p_serve.add_argument("--port", type=int, default=PORT, help=f"Port to bind (default {PORT})")
    p_serve.add_argument("--host", default=HOST, help=f"Host to bind (default {HOST})")

    # 2. telegram-login
    p_login = subparsers.add_parser("telegram-login", help="Authenticate local Telegram session interactively")

    # 3. telegram-dialogs
    p_dialogs = subparsers.add_parser("telegram-dialogs", help="List accessible Telegram dialogs/groups with IDs")

    # 4. telegram-diagnose
    p_diagnose = subparsers.add_parser("telegram-diagnose", help="Diagnose account access, pagination, and history sources")
    p_diagnose.add_argument("--group", default="", help="Target group username/link/ID")
    p_diagnose.add_argument("--out", default="data/telegram_diagnostic", help="Folder for diagnostic JSON output")

    # 5. telegram-inspect
    p_inspect = subparsers.add_parser("telegram-inspect", help="Inspect Telegram messages and media metadata (read-only)")
    p_inspect.add_argument("--group", default="", help="Telegram group title, username, link, or numeric ID")
    p_inspect.add_argument("--limit", type=int, default=500, help="Messages to inspect (default 500; 0 means all history)")
    p_inspect.add_argument("--out", default="data/telegram_inspection", help="Folder for diagnostic reports")
    p_inspect.add_argument("--download-sample", type=int, default=0, help="Download up to N media files as samples (0-100)")

    # 6. telegram-download-sample
    p_sample = subparsers.add_parser("telegram-download-sample", help="Download a small sample of Telegram media files safely")
    p_sample.add_argument("--group", default="", help="Telegram group identifier")
    p_sample.add_argument("--count", type=int, default=10, help="Number of media files to sample (default 10, max 100)")
    p_sample.add_argument("--limit", type=int, default=200, help="Recent messages window to scan for samples")
    # 6b. telegram-sync
    p_tgsync = subparsers.add_parser("telegram-sync", help="Download Telegram media files and index them into local database")
    p_tgsync.add_argument("--group", default="", help="Telegram group identifier")
    p_tgsync.add_argument("--limit", type=int, default=0, help="Messages limit (0 for all)")

    # 7. telegram-map
    p_map = subparsers.add_parser("telegram-map", help="Generate deterministic SKU-to-media grouping proposal (offline, read-only)")
    p_map.add_argument("--input", default="", help="Existing messages.csv from Telegram inspection")
    p_map.add_argument("--catalog", default="", help="Path to Shopify product CSV export")
    p_map.add_argument("--out", default="", help="Destination folder for proposal output")

    # 7b. telegram-map-apply
    p_mapapply = subparsers.add_parser("telegram-map-apply", help="Apply high-confidence SKU mappings from the offline proposal into the local media index (dry-run unless --commit)")
    p_mapapply.add_argument("--input", default="", help="Path to media_items.csv (default: newest under data/telegram_inspection)")
    p_mapapply.add_argument("--statuses", default="", help="Comma-separated assignment_status values to apply (default: high-confidence set)")
    p_mapapply.add_argument("--expand-groups", action="store_true", help="Also map whole Telegram albums: sibling files inherit a SKU their evidenced album-mates all agree on")
    p_mapapply.add_argument("--commit", action="store_true", help="Write the mappings into the local database (otherwise dry-run)")

    # 8. catalogue-audit
    p_audit = subparsers.add_parser("catalogue-audit", help="Audit catalogue CSV headers, rows, placeholder images, and 17 White Sapphire SKUs")
    p_audit.add_argument("--catalog", default="", help="Path to Shopify product CSV export")
    p_audit.add_argument("--out", default="", help="Optional JSON file path to write audit findings")

    # 9. shopify-sync
    p_sync = subparsers.add_parser("shopify-sync", help="Perform read-only GraphQL sync of existing Shopify products and variants")

    # 10. review-export
    p_export = subparsers.add_parser("review-export", help="Export matched review rows, White Sapphire targets, and skipped items")
    p_export.add_argument("--out", default="data/exports/catalogue_review.csv", help="Destination export file path")
    p_export.add_argument("--format", choices=["csv", "json"], default="csv", help="Export format (csv or json)")

    # 11. shopify-preview
    p_prev = subparsers.add_parser("shopify-preview", help="Preview exact field-level before/after changes before writing to Shopify")
    p_prev.add_argument("--sku", default="", help="Preview a specific SKU")
    p_prev.add_argument("--handle", default="", help="Preview a specific handle")
    p_prev.add_argument("--white-sapphire", action="store_true", help="Preview all 17 White Sapphire correction targets")
    p_prev.add_argument("--all", action="store_true", help="Preview all matched catalogue items")

    # 12. shopify-apply
    p_apply = subparsers.add_parser("shopify-apply", help="Guarded apply workflow: updates approved products in Shopify with verification")
    p_apply.add_argument("--sku", default="", help="Apply to a specific SKU")
    p_apply.add_argument("--handle", default="", help="Apply to a specific handle")
    p_apply.add_argument("--all-matched", action="store_true", help="Apply enriched fields + media to every catalogue item with a unique live Shopify match")
    p_apply.add_argument("--limit", type=int, default=0, help="Bulk only: process at most N matched items (0 = all); useful for a small live test batch")
    p_apply.add_argument("--white-sapphire", action="store_true", help="Apply the 17 White Sapphire corrections")
    p_apply.add_argument("--confirm", action="store_true", help="Explicit confirmation of product approval (required)")
    p_apply.add_argument("--fields", action="store_true", help="Also push catalogue title to non-White-Sapphire items (bulk only)")
    p_apply.add_argument("--no-product-type", action="store_true", help="Bulk only: skip writing product type")
    p_apply.add_argument("--no-tags", action="store_true", help="Bulk only: skip writing gem keyword tags")
    p_apply.add_argument("--no-google", action="store_true", help="Bulk only: skip writing Google Shopping metafields")
    p_apply.add_argument("--description", action="store_true", help="Update description HTML (single-product --sku/--handle only)")
    p_apply.add_argument("--seo", action="store_true", help="Update SEO title and description (single-product --sku/--handle only)")
    p_apply.add_argument("--no-description", action="store_true", help="Bulk only: skip the generated description HTML")
    p_apply.add_argument("--no-seo", action="store_true", help="Bulk only: skip the generated SEO title/description")
    p_apply.add_argument("--no-short-description", action="store_true", help="Bulk only: skip writing the unique c_f.short_description metafield")
    p_apply.add_argument("--media", action="store_true", help="Attach verified Telegram media (single-product --sku/--handle only)")
    p_apply.add_argument("--no-media", action="store_true", help="Bulk only: skip attaching media (use when media was uploaded separately)")
    p_apply.add_argument("--images-only", action="store_true", help="Attach images only; skip videos (for plans limited to 250 videos)")

    # 12b. shopify-probe
    p_probe = subparsers.add_parser("shopify-probe", help="Diagnostic: write SEO to one product and report mutation vs live read-back")
    p_probe.add_argument("--handle", default="", help="Product handle to probe")
    p_probe.add_argument("--product-id", default="", help="Shopify product GID to probe (alternative to --handle)")
    p_probe.add_argument("--seo-title", default="", help="SEO title to write (defaults to the product title)")

    # 12c. shopify-analyze
    p_an = subparsers.add_parser("shopify-analyze", help="Read-only: analyse live descriptions, SEO and metafield coverage")
    p_an.add_argument("--limit", type=int, default=0, help="Analyse at most N products (0 = all)")
    p_an.add_argument("--out", default="data/exports/shopify_analysis.csv", help="CSV destination for the per-product scan")

    # 12d. copy-preview
    p_cp = subparsers.add_parser("copy-preview", help="Preview the generated description, SEO and short description for every catalogue product")
    p_cp.add_argument("--limit", type=int, default=0, help="Preview at most N products (0 = all)")
    p_cp.add_argument("--out", default="data/exports/copy_preview.csv", help="CSV destination for the generated copy")

    # 13. init-db
    p_init = subparsers.add_parser("init-db", help="Initialize local SQLite database schema")

    # 14. status
    subparsers.add_parser("status", help="Print a mapping/enrichment status summary")

    # 15. media-unmapped
    p_unmapped = subparsers.add_parser("media-unmapped", help="List Telegram media with no SKU mapping and why")
    p_unmapped.add_argument("--input", default="", help="media_items.csv (default: newest under data/telegram_inspection)")
    p_unmapped.add_argument("--out", default="", help="Also write the list to this CSV path")

    # Parse args: if no command provided, default to serve
    if len(sys.argv) == 1:
        args = parser.parse_args(["serve"])
    else:
        args = parser.parse_args()

    # Route execution
    if args.command == "telegram-login":
        import asyncio
        asyncio.run(telegram_login())

    elif args.command == "telegram-dialogs":
        run_dialogs()

    elif args.command == "telegram-diagnose":
        run_diagnose(args.group or None, args.out)

    elif args.command == "telegram-inspect":
        run_inspection(args.group or None, args.limit, args.out, args.download_sample)

    elif args.command == "telegram-download-sample":
        run_inspection(args.group or None, limit=args.limit, output_root=args.out, download_sample=min(args.count, 100))

    elif args.command == "telegram-sync":
        print(f"Starting Telegram media download & indexing (limit: {'all' if not args.limit else args.limit})...")
        res = run_scan(args.group or None, args.limit or None)
        print(f"\nTelegram media sync complete!")
        print(f"Messages scanned:     {res['messages_scanned']:,}")
        print(f"Media files downloaded: {res['media_downloaded']:,}")
        print(f"Database records saved: {res['media_records_saved']:,}")

    elif args.command == "telegram-map":
        source_csv = Path(args.input).expanduser() if args.input else latest_messages_csv(BASE_DIR / "data" / "telegram_inspection")
        out_dir = Path(args.out).expanduser() if args.out else None
        output_dir = write_mapping_report(source_csv, output_dir=out_dir, catalogue_csv=(args.catalog or None))
        print("\nTelegram media mapping proposal generated (read-only, no Shopify writes).")
        print(f"Report:                   {output_dir / 'report.md'}")
        print(f"Active Media Groups:      {output_dir / 'product_media_groups.csv'}")
        print(f"Skipped Not in CSV:       {output_dir / 'skipped_not_in_catalogue.csv'}")
        print(f"Ambiguous / Duplicate:    {output_dir / 'ambiguous_matches.csv'}")
        print(f"Unmatched Media:          {output_dir / 'unmatched_media.csv'}")
        print(f"White Sapphire Overrides: {output_dir / 'correction_overrides.csv'}")
        print(f"Shareable ZIP:            {output_dir / 'telegram_media_mapping_proposal.zip'}")

    elif args.command == "telegram-map-apply":
        proposal = Path(args.input).expanduser() if args.input else latest_media_items_csv(BASE_DIR / "data" / "telegram_inspection")
        statuses = [s.strip() for s in args.statuses.split(",") if s.strip()] or list(HIGH_CONFIDENCE_STATUSES)
        summary = apply_mapping_proposal(proposal, statuses=statuses, commit=args.commit, expand_groups=args.expand_groups)
        mode = "COMMITTED" if args.commit else "DRY-RUN (no changes written)"
        print(f"\n=== Telegram SKU mapping apply [{mode}] ===")
        print(f"Proposal:             {proposal}")
        print(f"Statuses applied:     {', '.join(statuses)}")
        print(f"Whole-album expand:   {'on' if args.expand_groups else 'off'}")
        print(f"Rows to map:          {summary.get('to_map', 0):,}")
        if args.expand_groups:
            print(f"  from album inherit: {summary.get('expanded_group', 0):,}")
        if args.commit:
            print(f"Mapped now:           {summary.get('mapped', 0):,}")
        print(f"Already mapped:       {summary.get('already_mapped', 0):,}")
        print(f"Kept (conflict):      {summary.get('conflict_kept', 0):,} (existing mapping differs; not overwritten)")
        print(f"Group conflicts:      {summary.get('skipped_group_conflict', 0):,}")
        print(f"Not in database:      {summary.get('not_in_db', 0):,} (no downloaded media row for that message)")
        print(f"Not in catalogue:     {summary.get('not_in_catalogue', 0):,}")
        print(f"Skipped (status):     {summary.get('skipped_status', 0):,}")
        print(f"Skipped (incomplete): {summary.get('skipped_incomplete', 0):,}")
        if not args.commit:
            print("\nDry run only. Re-run with --commit to write these mappings into the local media index.")
        else:
            print("\nMappings written. Open /review or re-run telegram-sync to see them.")

    elif args.command == "catalogue-audit":
        cat_file = args.catalog or (BASE_DIR / "data" / "source" / "Kanak Products - Products.csv")
        if not Path(cat_file).is_file():
            cat_file = BASE_DIR / "Kanak Products - Products.csv"
        report = audit_catalog(cat_file)
        print("\n=== Catalogue CSV Audit ===")
        print(f"Source file:             {report['csv_path']}")
        print(f"Total rows:              {report['total_rows']:,}")
        print(f"Unique handles:          {report['unique_handles']:,}")
        print(f"Non-empty SKUs:          {report['non_empty_skus']:,}")
        print(f"Unique raw SKUs:         {report['unique_raw_skus']:,}")
        print(f"Duplicate raw SKUs:      {report['duplicate_raw_sku_values']:,}")
        print(f"Duplicate norm SKUs:     {report['duplicate_norm_sku_values']:,}")
        print(f"Blank descriptions:      {report['blank_descriptions']:,}")
        if report.get("placeholder_image"):
            print(f"Placeholder image count: {report['placeholder_image']['count']:,} (URL: {report['placeholder_image']['url']})")
        print("\n--- 17 White Sapphire SKUs Check ---")
        ws = report["white_sapphire_17_audit"]
        for s, info in ws.items():
            print(f"  SKU {s:3}: {info['match_count']} match -> Title: '{info['titles'][0] if info['titles'] else 'None'}' -> Proposed: '{info['proposed_title']}'")
        print(f"\nAll 17 White Sapphire SKUs unique in CSV: {report['white_sapphire_all_unique']}")
        if report["warnings"]:
            print("\nWarnings:")
            for w in report["warnings"]:
                print(f"  - {w}")
        if args.out:
            Path(args.out).write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
            print(f"Audit report saved to: {args.out}")

    elif args.command == "shopify-sync":
        print(f"Connecting to Shopify store: {SHOPIFY_STORE} (API version: {SHOPIFY_API_VERSION})...")
        res = sync_products()
        print(f"Shopify read-only sync complete: {res['products']:,} products synchronized.")

    elif args.command == "review-export":
        rows = build_review_rows()
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        if args.format == "json":
            out_path.write_text(json.dumps(rows, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
        else:
            fields = ["handle", "title", "sku", "sku_norm", "product_type", "match_status", "status_reason", "is_white_sapphire", "proposed_title", "proposed_type", "proposed_tags"]
            with out_path.open("w", newline="", encoding="utf-8-sig") as f:
                writer = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
                writer.writeheader()
                writer.writerows(rows)
        print(f"Exported {len(rows):,} review rows to: {out_path}")

    elif args.command == "shopify-preview":
        all_rows = build_review_rows()
        rows_by_sku = {r["sku_norm"]: r for r in all_rows if r.get("sku_norm")}
        if args.white_sapphire:
            print("\n=== Shopify Preview: 17 White Sapphire Corrections ===")
            print(f"Provenance: Telegram message {WHITE_SAPPHIRE_PROVENANCE['message_id']} ({WHITE_SAPPHIRE_PROVENANCE['date']})")
            print("Guaranteed: Handles, SKUs, prices, inventory, and variants are strictly UNCHANGED.\n")
            for sku in WHITE_SAPPHIRE_SKUS:
                row = rows_by_sku.get(sku)
                if not row:
                    plan = build_white_sapphire_plan_for_sku(sku, {}, None)
                else:
                    plan = row.get("white_sapphire_plan") or build_white_sapphire_plan_for_sku(sku, row, row.get("shopify"))
                print(f"SKU {sku:3} | Handle: {plan['handle']}")
                print(f"  Title:        '{plan['changes']['title']['before']}' -> '{plan['changes']['title']['after']}'")
                print(f"  Product Type: '{plan['changes']['product_type']['before']}' -> '{plan['changes']['product_type']['after']}'")
                print(f"  Tags:         '{plan['changes']['tags']['before']}' -> '{plan['changes']['tags']['after']}'")
                print(f"  Media:        {', '.join(plan['media_bundle']['filenames'])}")
                print(f"  Status:       {plan['status']} ({plan['status_reason']})\n")
        elif args.sku or args.handle:
            row = _find_row(all_rows, args.sku, args.handle)
            label = f"SKU {args.sku}" if args.sku else f"handle {args.handle}"
            if not row:
                print(f"{label} not found in catalogue review.")
            else:
                print(f"\n=== Shopify Preview for {label} ===")
                print(f"Handle:       {row['handle']}")
                print(f"Current Title:{row['title']}")
                print(f"Proposed Title:{row.get('proposed_title', row['title'])}")
                print(f"Match Status: {row['match_status']} ({row['status_reason']})")
                print(f"Live Shopify: {(row.get('shopify') or {}).get('product_id', 'Not synced')}")
        elif args.all:
            ready = [r for r in all_rows if r["match_status"] in {"matched", "white-sapphire-ready"}]
            print(f"\n=== Shopify Preview: {len(ready):,} matched catalogue items (of {len(all_rows):,}) ===")
            for r in ready:
                print(f"SKU {r['sku_norm']:>8} | {r['handle']} | {r['match_status']} | '{r['title']}' -> '{r['proposed_title']}'")
        else:
            print("Specify --white-sapphire, --sku <SKU>, --handle <handle> or --all to preview. Use --help for options.")

    elif args.command == "copy-preview":
        rows = build_review_rows(status_filter="matched")
        if args.limit and args.limit > 0:
            rows = rows[:args.limit]
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        seen_desc = Counter()
        seen_short = Counter()
        with out_path.open("w", newline="", encoding="utf-8-sig") as handle:
            writer = csv.DictWriter(handle, fieldnames=["handle", "sku", "title", "match_status", "product_type", "tags", "seo_title", "seo_description", "short_description", "description_html"])
            writer.writeheader()
            for r in rows:
                gen = r["generated"]
                seen_desc[gen["description_html"]] += 1
                seen_short[gen["short_description"]] += 1
                writer.writerow({
                    "handle": r["handle"], "sku": r["sku"], "title": r["title"], "match_status": r["match_status"],
                    "product_type": gen["product_type"], "tags": gen["tags"],
                    "seo_title": gen["seo_title"], "seo_description": gen["seo_description"],
                    "short_description": gen["short_description"], "description_html": gen["description_html"],
                })
        dup_desc = sum(1 for n in seen_desc.values() if n > 1)
        dup_short = sum(1 for n in seen_short.values() if n > 1)
        print(f"Generated copy for:   {len(rows):,} products")
        print(f"Unique descriptions:  {len(seen_desc):,}  (colliding: {len(seen_desc) and (len(rows) - len(seen_desc)):,})")
        print(f"Unique short descs:   {len(seen_short):,}")
        print(f"CSV:                  {out_path}")
        print("\nSample:")
        for r in rows[:3]:
            print("  " + "-" * 70)
            print(f"  {r['title']}")
            print(f"  Type      : {r['generated']['product_type']}")
            print(f"  Tags      : {r['generated']['tags']}")
            print(f"  SEO title : {r['generated']['seo_title']}")
            print(f"  SEO desc  : {r['generated']['seo_description']}")
            print(f"  Short desc: {r['generated']['short_description']}")

    elif args.command == "shopify-analyze":
        print("Reading live Shopify products (read-only)...")
        report = analyze_products(max_products=args.limit)
        count = report["count"]
        print(f"\nProducts analysed:    {count:,}")
        print(f"Description non-empty:{count - report['desc_empty']:,}   empty: {report['desc_empty']:,}   unique: {report['desc_unique']:,}")
        print(f"SEO title   empty:    {report['seo_title_empty']:,}   unique: {report['seo_title_unique']:,}")
        print(f"SEO desc    empty:    {report['seo_desc_empty']:,}   unique: {report['seo_desc_unique']:,}")
        if report["metafield_truncated"]:
            print(f"Products with >25 metafields (truncated): {report['metafield_truncated']:,}")
        print("\nTop repeated descriptions (count | first 90 chars):")
        for text, freq in report["desc_top"]:
            if freq > 1:
                print(f"  {freq:>4}  {text[:90]}")
        print("\nMetafield coverage (namespace.key | products | sample value):")
        for key, freq in report["metafield_counts"].most_common():
            print(f"  {freq:>5}  {key:<55} {report['metafield_samples'].get(key, '')[:70]}")
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with out_path.open("w", newline="", encoding="utf-8-sig") as handle:
            writer = csv.DictWriter(handle, fieldnames=["handle", "title", "product_type", "tags", "sku", "desc_len", "seo_title", "seo_desc", "description"])
            writer.writeheader()
            for p in report["products"]:
                skus = [v.get("sku", "") for v in ((p.get("variants") or {}).get("nodes") or [])]
                writer.writerow({
                    "handle": p.get("handle", ""), "title": p.get("title", ""), "product_type": p.get("productType", ""),
                    "tags": ", ".join(p.get("tags") or []), "sku": ";".join(skus),
                    "desc_len": len(_plain_text(p.get("descriptionHtml"))),
                    "seo_title": (p.get("seo") or {}).get("title") or "", "seo_desc": (p.get("seo") or {}).get("description") or "",
                    "description": _plain_text(p.get("descriptionHtml"))[:500],
                })
        print(f"\nPer-product CSV:      {out_path}")
        print("(No changes were written to Shopify.)")

    elif args.command == "shopify-probe":
        product_id = args.product_id.strip()
        if not product_id and args.handle.strip():
            with connect() as conn:
                row = conn.execute("SELECT product_id FROM shopify_products WHERE handle=?", (args.handle.strip(),)).fetchone()
            product_id = row["product_id"] if row else ""
        if not product_id:
            print("Provide --handle <handle> (after shopify-sync) or --product-id <gid>.")
        else:
            before = get_live_product(product_id) or {}
            print(f"Product:  {product_id}  handle={before.get('handle')}")
            print(f"BEFORE seo:     {json.dumps(before.get('seo'), ensure_ascii=False)}")
            probe_title = args.seo_title.strip() or (before.get("title") or "Kanak SEO probe")[:70]
            print(f"WRITING seo.title: {probe_title!r}  (product title: {(before.get('title') or '')!r})")
            mutation = """
            mutation ProbeSeo($product: ProductUpdateInput!) {
              productUpdate(product: $product) {
                product { id title seo { title description } }
                userErrors { field message }
              }
            }
            """
            payload = graphql(mutation, {"product": {"id": product_id, "seo": {"title": probe_title}}})
            print(f"MUTATION payload: {json.dumps(payload, ensure_ascii=False)}")
            time.sleep(2)
            after = get_live_product(product_id) or {}
            print(f"AFTER seo:      {json.dumps(after.get('seo'), ensure_ascii=False)}")
            got = (after.get("seo") or {}).get("title")
            if got:
                print("RESULT: Distinct SEO title persisted -> write path works.")
            elif probe_title.strip() == (before.get("title") or "").strip():
                print("RESULT: Reads null because the SEO title equals the product title; Shopify treats that as the default (expected, not an error).")
            else:
                print("RESULT: SEO title did NOT persist though it differs from the product title -> investigate the token/scopes or API version.")

    elif args.command == "shopify-apply":
        if not args.confirm:
            print("Error: Safety confirmation required. Provide the '--confirm' flag to approve live execution.")
            sys.exit(1)
        if not SHOPIFY_WRITE_ENABLED:
            print("Notice: SHOPIFY_WRITE_ENABLED is false in configuration. Running in DRY-RUN mode (no Shopify changes).")
            print("Set SHOPIFY_WRITE_ENABLED=true in .env to allow live writes.")
        all_rows = build_review_rows()
        if args.white_sapphire:
            targets = [r for r in all_rows if r.get("is_white_sapphire")]
            print(f"\nProcessing {len(targets)} White Sapphire targets...")
            for r in targets:
                plan = r.get("white_sapphire_plan")
                if not plan or plan.get("status") != "READY_FOR_17_SKU_CORRECTION":
                    print(f"  Skipping SKU {r['sku_norm']}: status is {plan.get('status') if plan else 'NOT_READY'}")
                    continue
                product_id = r["shopify"]["product_id"]
                if not SHOPIFY_WRITE_ENABLED:
                    print(f"  [DRY-RUN] Would update SKU {r['sku_norm']} (Product ID {product_id}): title='{plan['changes']['title']['after']}', type='White Sapphire'")
                else:
                    try:
                        update_product(
                            product_id,
                            title=plan["changes"]["title"]["after"],
                            product_type=plan["changes"]["product_type"]["after"],
                            tags=plan["changes"]["tags"]["after"],
                        )
                        if args.media and r.get("pending_media"):
                            upload_product_media(product_id, r["pending_media"], alt_text=plan["changes"]["title"]["after"])
                        print(f"  [SUCCESS] Applied and verified updates for SKU {r['sku_norm']} ({r['handle']})")
                    except Exception as exc:
                        print(f"  [FAILED] SKU {r['sku_norm']}: {exc}")
        elif args.all_matched:
            ready = [r for r in all_rows if r.get("shopify") and r["match_status"] in {"matched", "white-sapphire-ready"}]
            if args.limit and args.limit > 0:
                ready = ready[:args.limit]
            include_fields = args.fields
            include_description = not args.no_description
            include_seo = not args.no_seo
            include_short = not args.no_short_description
            include_type = not args.no_product_type
            include_tags = not args.no_tags
            include_google = not args.no_google
            include_media = not args.no_media
            mode = "LIVE" if SHOPIFY_WRITE_ENABLED else "DRY-RUN"
            print(f"\n=== Bulk apply [{mode}]: {len(ready):,} matched catalogue items ===")
            print(f"Per item: description={'on' if include_description else 'off'} | seo={'on' if include_seo else 'off'} | "
                  f"type={'on' if include_type else 'off'} | tags={'on' if include_tags else 'off'} | "
                  f"google={'on' if include_google else 'off'} | title={'on' if include_fields else 'off'} | media={'on' if include_media else 'off'}")
            preview_rows = []
            applied = media_attached = blocked_ws = 0
            errors = []
            for index, r in enumerate(ready, 1):
                plan = r.get("white_sapphire_plan")
                is_ws = bool(r.get("is_white_sapphire"))
                if is_ws and (not plan or plan.get("status") != "READY_FOR_17_SKU_CORRECTION"):
                    blocked_ws += 1
                    continue
                product_id = r["shopify"]["product_id"]
                gen = r["generated"]
                if is_ws and plan:
                    title = plan["changes"]["title"]["after"]
                    product_type = plan["changes"]["product_type"]["after"]
                    tags = plan["changes"]["tags"]["after"]
                else:
                    title = r.get("proposed_title", "") if include_fields else None
                    product_type = r.get("proposed_type", "") if include_type else None
                    tags = r.get("proposed_tags", "") if include_tags else None
                pending = list(r.get("pending_media") or [])
                if args.images_only:
                    pending = [m for m in pending if m.get("media_type") != "VIDEO"]
                do_media = include_media and bool(pending) and not r.get("media_issue")
                preview_rows.append({
                    "handle": r["handle"], "sku_norm": r["sku_norm"], "product_id": product_id,
                    "match_status": r["match_status"], "is_white_sapphire": is_ws,
                    "title_after": title or "", "type_after": product_type or "", "tags_after": tags or "",
                    "description": include_description, "seo": include_seo, "short_description": gen.get("short_description", "") if include_short else "",
                    "media_count": len(pending) if do_media else 0,
                })
                if not SHOPIFY_WRITE_ENABLED:
                    continue
                try:
                    update_product(
                        product_id, title=title, product_type=product_type, tags=tags,
                        description_html=gen["description_html"] if include_description else None,
                        seo_title=gen["seo_title"] if include_seo else None,
                        seo_description=gen["seo_description"] if include_seo else None,
                    )
                    if include_short and gen.get("short_description"):
                        set_product_metafield(product_id, "c_f", "short_description", gen["short_description"])
                    if include_google:
                        set_product_metafield(product_id, "mm-google-shopping", "condition", r.get("google_condition") or "new")
                        if r.get("google_category"):
                            set_product_metafield(product_id, "mm-google-shopping", "google_product_category", r["google_category"])
                    if do_media:
                        res = upload_product_media(product_id, pending, alt_text=title or r.get("title", ""))
                        media_attached += res["attached"]
                    applied += 1
                    if applied % 25 == 0:
                        print(f"  ... {applied:,}/{len(ready):,} applied ({media_attached:,} media, {len(errors):,} errors)")
                except Exception as exc:
                    errors.append({"handle": r["handle"], "product_id": product_id,
                                   "category": _classify_error(str(exc)), "error": str(exc)})
                    log("product_apply", f"Bulk update failed for handle {r['handle']}: {exc}", level="ERROR", context={"product_id": product_id})
            preview_path = BASE_DIR / "data" / "exports" / "bulk_apply_preview.csv"
            preview_path.parent.mkdir(parents=True, exist_ok=True)
            fieldnames = list(preview_rows[0].keys()) if preview_rows else ["handle", "sku_norm", "product_id"]
            with preview_path.open("w", newline="", encoding="utf-8-sig") as handle:
                writer = csv.DictWriter(handle, fieldnames=fieldnames)
                writer.writeheader()
                writer.writerows(preview_rows)
            print(f"Planned items:        {len(preview_rows):,}")
            print(f"With media:           {sum(1 for p in preview_rows if p['media_count']):,}")
            if blocked_ws:
                print(f"Skipped (WS not READY): {blocked_ws:,}")
            print(f"Preview CSV:          {preview_path}")
            if not SHOPIFY_WRITE_ENABLED:
                print("\nDry run only (SHOPIFY_WRITE_ENABLED=false). Review the preview CSV, then set SHOPIFY_WRITE_ENABLED=true in .env and re-run with --confirm.")
            else:
                print(f"\nApplied:              {applied:,}")
                print(f"Media attached:       {media_attached:,}")
                print(f"Errors:               {len(errors):,}")
                if errors:
                    for kind, count in Counter(e["category"] for e in errors).most_common():
                        print(f"  {count:>5}  {kind}")
                    err_path = BASE_DIR / "data" / "exports" / "bulk_apply_errors.csv"
                    err_path.parent.mkdir(parents=True, exist_ok=True)
                    with err_path.open("w", newline="", encoding="utf-8-sig") as handle:
                        writer = csv.DictWriter(handle, fieldnames=["handle", "product_id", "category", "error"])
                        writer.writeheader()
                        writer.writerows(errors)
                    print(f"  Error CSV:          {err_path}")
                    for e in errors[:10]:
                        print(f"  [FAILED] {e['handle']}: {e['error']}")
        elif args.sku or args.handle:
            row = _find_row(all_rows, args.sku, args.handle)
            label = args.sku or args.handle
            if not row or not row.get("shopify") or row["match_status"] not in {"matched", "white-sapphire-ready"}:
                print(f"Error: {label} is not ready or has no unique live Shopify product.")
            elif row.get("is_white_sapphire") and (row.get("white_sapphire_plan") or {}).get("status") != "READY_FOR_17_SKU_CORRECTION":
                print(f"Error: {label} is a White Sapphire SKU but its plan is {(row.get('white_sapphire_plan') or {}).get('status')}.")
            elif not SHOPIFY_WRITE_ENABLED:
                print(f"[DRY-RUN] Would update {label} (Product ID {row['shopify']['product_id']})")
            else:
                try:
                    product_id = row["shopify"]["product_id"]
                    gen = row["generated"]
                    update_product(
                        product_id, title=row.get("proposed_title"), product_type=row.get("proposed_type"), tags=row.get("proposed_tags"),
                        description_html=gen["description_html"] if args.description else None,
                        seo_title=gen["seo_title"] if args.seo else None,
                        seo_description=gen["seo_description"] if args.seo else None,
                    )
                    if (args.seo or args.description) and gen.get("short_description"):
                        set_product_metafield(product_id, "c_f", "short_description", gen["short_description"])
                    if args.media and row.get("pending_media") and not row.get("media_issue"):
                        upload_product_media(product_id, row["pending_media"], alt_text=row["title"])
                    print(f"[SUCCESS] Updated and verified {label}")
                except Exception as exc:
                    print(f"[FAILED] {label}: {exc}")
        else:
            print("Specify --white-sapphire, --all-matched, --sku <SKU> or --handle <handle> to apply. Use --help for options.")

    elif args.command == "init-db":
        init_db()
        print("Database initialized successfully.")

    elif args.command == "status":
        current = stats()
        with connect() as conn:
            conflicts = conn.execute("SELECT COUNT(*) FROM (SELECT sku_norm FROM catalog_items WHERE sku_norm<>'' GROUP BY sku_norm HAVING COUNT(*)>1)").fetchone()[0]
            unmapped = conn.execute("SELECT COUNT(*) FROM telegram_media WHERE sku_norm=''").fetchone()[0]
            ambiguous = conn.execute("SELECT COUNT(*) FROM telegram_media WHERE sku_norm='' AND sku_match_count>1").fetchone()[0]
            with_file = conn.execute("SELECT COUNT(*) FROM telegram_media WHERE file_path<>''").fetchone()[0]
        mapped = current["telegram_media"] - unmapped
        print("=== Kanak Enricher status ===")
        print(f"Catalogue products:      {current['catalog_products']:,} ({conflicts:,} normalized SKU conflicts)")
        print(f"Shopify products:        {current['shopify_products']:,}")
        print(f"Telegram media:          {current['telegram_media']:,}")
        print(f"  mapped to a SKU:       {mapped:,}")
        print(f"  unmapped:              {unmapped:,} ({ambiguous:,} of them ambiguous captions)")
        print(f"  file present on disk:  {with_file:,}")
        print(f"Uploaded media rows:     {current['uploaded_media']:,}")
        if unmapped:
            print("\nTo map the unmapped files: run 'telegram-map' then 'telegram-map-apply --expand-groups'.")

    elif args.command == "media-unmapped":
        proposal = Path(args.input).expanduser() if args.input else latest_media_items_csv(BASE_DIR / "data" / "telegram_inspection")
        proposal_index = {}
        with proposal.open("r", encoding="utf-8-sig", newline="") as handle:
            for row in csv.DictReader(handle):
                proposal_index[(str(row.get("source_chat_id", "")), str(row.get("message_id", "")))] = row
        with connect() as conn:
            rows = conn.execute("SELECT chat_key,message_id,filename,caption,sku_match_count FROM telegram_media WHERE sku_norm='' ORDER BY chat_key,message_id").fetchall()
            catalogue_skus = {r[0] for r in conn.execute("SELECT DISTINCT sku_norm FROM catalog_items WHERE sku_norm<>''").fetchall()}
            shopify_skus = set()
            for record in conn.execute("SELECT variants_json FROM shopify_products").fetchall():
                for variant in json.loads(record["variants_json"] or "[]"):
                    norm = normalize_sku(variant.get("sku", ""))
                    if norm:
                        shopify_skus.add(norm)
        out_rows = []
        reasons = {}
        for row in rows:
            proposal_row = proposal_index.get((str(row["chat_key"]), str(row["message_id"])), {})
            proposed = str(proposal_row.get("proposed_sku_norm", "")).strip()
            status = str(proposal_row.get("assignment_status", "")).strip() if proposal_row else ""
            in_shop = proposed in shopify_skus
            in_cat = proposed in catalogue_skus
            if proposed and not in_cat:
                reason = "proposed SKU in Shopify but not in CSV" if in_shop else "proposed SKU not in catalogue or Shopify"
            elif not proposal_row:
                reason = "no proposal row for this message"
            else:
                reason = status or "proposed"
            reasons[reason] = reasons.get(reason, 0) + 1
            out_rows.append({"chat_key": row["chat_key"], "message_id": row["message_id"], "filename": row["filename"],
                             "proposed_sku_norm": proposed, "assignment_status": status,
                             "in_catalogue": in_cat, "in_shopify": in_shop, "reason": reason,
                             "caption": (row["caption"] or "")[:200]})
        print(f"Unmapped Telegram media: {len(out_rows):,}  (proposal: {proposal})")
        for reason, count in sorted(reasons.items(), key=lambda kv: -kv[1]):
            print(f"  {count:>5}  {reason}")
        for row in out_rows[:20]:
            print(f"  msg {row['message_id']:>7}  proposed={row['proposed_sku_norm'] or '-':>6}  {row['reason']}  {row['filename']}")
        if len(out_rows) > 20:
            print(f"  ... and {len(out_rows) - 20:,} more")
        if args.out:
            out_path = Path(args.out)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            with out_path.open("w", newline="", encoding="utf-8-sig") as handle:
                writer = csv.DictWriter(handle, fieldnames=["chat_key", "message_id", "filename", "proposed_sku_norm", "assignment_status", "in_catalogue", "in_shopify", "reason", "caption"])
                writer.writeheader()
                writer.writerows(out_rows)
            print(f"Written to: {out_path}")

    else:
        print(f"Kanak Enricher running locally at http://{args.host}:{args.port}")
        app.run(host=args.host, port=args.port, debug=False, threaded=True)


if __name__ == "__main__":
    main()