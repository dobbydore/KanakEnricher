# Kanak Products Enricher

A local-first, cross-platform (Linux & Windows) application designed for loose gemstones product data enrichment. It reconciles photos and videos from Telegram history with an existing Shopify product catalogue export (`Kanak Products - Products.csv`), prepares verified customer-facing titles and attributes, and executes guarded Shopify Admin GraphQL updates.

---

## 1. Key Principles & Safety Invariants

1. **Strict Exclusion of Unmatched Candidates (`SKIPPED_NOT_IN_CATALOGUE`)**:
   - Any candidate product or SKU identified in Telegram that is **not found** in the catalogue CSV is marked `SKIPPED_NOT_IN_CATALOGUE`.
   - These items are **strictly excluded** from the active enrichment queue (`product_media_groups.csv`), will **never be uploaded to Shopify**, and **never create products or variants**.
   - They are recorded in `skipped_not_in_catalogue.csv` for audit and inspection only.
2. **Guarded Shopify Updates**:
   - Write mode defaults to disabled: `SHOPIFY_WRITE_ENABLED=false`.
   - Updates require explicit product-level approval and confirmation.
   - Every live mutation takes an automatic pre-write backup in `data/backups/backup_<product_id>_<timestamp>.json` and performs post-write read-back verification.
3. **Protected Fields**:
   - **Never mutated**: Product handles (prevents URL breakage), variant SKUs, variant prices, inventory, variants structure, vendor, or publication status.
   - **Allowed updates**: Title, Product Type, Tags, Description HTML, SEO Title/Description, and product media attachment.
4. **White Sapphire 17-SKU Closed Correction Set**:
   - Dedicated workflow for the 17 White Sapphire SKUs:
     `218, 201, 164, 170, 224, 188, 461, 208, 168, 277, 175, 254, 363, 237, 260, 217, 200`
   - Provenance: Telegram seller correction message ID `73731` (2025-09-18T10:09:09+00:00).
   - Category correction: Product Type set to `White Sapphire`.
   - Customer-facing title normalized to `Sri Lanka White Sapphire - XX.XX Carat` using verified carat values.
   - Tag cleanup: removes conflicting `pukhraj` / `w-pukhraj` tokens; adds `white-sapphire, white-pukhraj`; preserves `gemstone, srilanka`.
   - SKU `363` special case: preserves correct existing White Pukhraj attributes while ensuring tag and type consistency without unnecessary title alterations.
   - Verified 3-media bundle (2 photos + 1 video) attached per SKU when mapped.

---

## 2. Requirements & Setup

### Prerequisites
- **Linux** (Ubuntu 20.04+, Debian 11+, Fedora, Arch, CentOS/RHEL 9+) or **Windows 10/11** or **macOS**.
- **Python 3.10+** (Python 3.11 or newer recommended).
- Telegram API credentials (`TELEGRAM_API_ID`, `TELEGRAM_API_HASH`) from [my.telegram.org/apps](https://my.telegram.org/apps).
- Shopify Custom App Admin API token (`SHOPIFY_STORE`, `SHOPIFY_ADMIN_TOKEN`, version `2026-07`).

---

### Setup on Linux / macOS

1. **Install Python package dependencies** (if not already installed):
   - **Ubuntu/Debian**:
     ```bash
     sudo apt update && sudo apt install -y python3 python3-venv python3-pip
     ```
   - **Fedora/RHEL**:
     ```bash
     sudo dnf install -y python3 python3-pip
     ```
   - **Arch Linux**:
     ```bash
     sudo pacman -S python python-pip
     ```

2. **Run the automated setup script**:
   ```bash
   chmod +x setup_linux.sh run_linux.sh inspect_telegram_linux.sh diagnose_telegram_linux.sh
   ./setup_linux.sh
   ```
   *(Or simply run `./setup.sh`)*

3. **Configure your credentials**:
   Edit `.env` using your preferred editor:
   ```bash
   nano .env
   ```
   Fill in your private credentials:
   ```dotenv
   SHOPIFY_STORE=your-store.myshopify.com
   SHOPIFY_ADMIN_TOKEN=shpat_your_token_here
   SHOPIFY_API_VERSION=2026-07

   TELEGRAM_API_ID=1234567
   TELEGRAM_API_HASH=your_api_hash_here
   TELEGRAM_GROUP=kanak products

   SHOPIFY_WRITE_ENABLED=false
   ```

4. **Authenticate Telegram (one-time terminal prompt)**:
   ```bash
   ./run_linux.sh telegram-login
   ```

5. **Start the local review web application**:
   ```bash
   ./run_linux.sh
   ```
   *(Binds to `http://127.0.0.1:5055` by default)*

---

### Setup on Windows

1. Double-click **`setup_windows.bat`** (or run in Command Prompt).
2. Edit `.env` with your private credentials.
3. Sign in to Telegram: `.venv\Scripts\python.exe main.py telegram-login`.
4. Run **`run_windows.bat`** to start the web review server.

---

### Docker Deployment (Optional)

You can also run Kanak Enricher inside Docker without manual virtual environment management:

```bash
# Build and run with docker compose
docker compose up -d

# Or with plain docker build
docker build -t kanak-enricher .
docker run -d -p 5055:5055 --env-file .env -v $(pwd)/data:/app/data --name kanak-enricher kanak-enricher
```

---

### Systemd Service (Linux Server / VPS)

To run the application continuously in the background on a Linux VPS or server:

```bash
# 1. Copy the systemd template
sudo cp kanak-enricher.service.example /etc/systemd/system/kanak-enricher.service

# 2. Edit paths and user
sudo nano /etc/systemd/system/kanak-enricher.service

# 3. Reload systemd, enable and start service
sudo systemctl daemon-reload
sudo systemctl enable --now kanak-enricher

# 4. Check status and logs
sudo systemctl status kanak-enricher
journalctl -u kanak-enricher -f
```

---

## 3. CLI Commands

The application provides dedicated CLI commands accessible on Linux (`./run_linux.sh <command>`) and Windows (`.venv\Scripts\python.exe main.py <command>`):

| Command | Description | Safety Status |
|---|---|---|
| `serve` | Launch local review web interface (default) | Read-only UI |
| `telegram-login` | Interactive Telegram terminal authentication | Local auth only |
| `telegram-dialogs` | List accessible dialogs with title, entity ID, and type | Read-only |
| `telegram-diagnose` | Diagnose target group access, migration, and history state | Read-only |
| `telegram-inspect` | Inspect messages/media metadata with honesty reporting | Read-only |
| `telegram-download-sample` | Download a controlled sample of media binaries (0–100) | Read-only |
| `telegram-map` | Generate deterministic SKU-to-media grouping proposal | Read-only |
| `catalogue-audit` | Audit catalogue CSV headers, placeholder images, and SKUs | Read-only |
| `shopify-sync` | Read-only GraphQL sync of products and variants | Read-only |
| `review-export` | Export matched review rows and audit queues to CSV/JSON | Read-only |
| `shopify-preview` | Preview exact field before/after values before mutation | Read-only |
| `shopify-apply` | Guarded apply workflow with verification and backups | Guarded Write |

### Example CLI Usages (Linux & macOS)

- **Audit catalogue CSV**:
  ```bash
  ./run_linux.sh catalogue-audit --catalog "Kanak Products - Products.csv"
  ```
- **Inspect Telegram history metadata (default 500 messages)**:
  ```bash
  ./inspect_telegram_linux.sh
  # or custom limit:
  ./run_linux.sh telegram-inspect --limit 1000
  ```
- **Diagnose Telegram connection and group**:
  ```bash
  ./diagnose_telegram_linux.sh
  ```
- **Generate deterministic media mapping proposal**:
  ```bash
  ./run_linux.sh telegram-map --catalog "Kanak Products - Products.csv"
  ```
- **Preview 17 White Sapphire corrections**:
  ```bash
  ./run_linux.sh shopify-preview --white-sapphire
  ```
- **Apply White Sapphire updates (requires live sync & approval)**:
  ```bash
  ./run_linux.sh shopify-apply --white-sapphire --confirm --fields --media
  ```

---

## 4. Local Review Web Interface

Run `./run_linux.sh` (Linux/macOS) or `run_windows.bat` (Windows) to open the local web interface at `http://127.0.0.1:5055`.

- **Overview (`/`)**: Real-time stats for catalogue items, synced Shopify products, mapped media, duplicate SKU counts, and recent operation logs.
- **Review Catalogue (`/review`)**: Paginated table of all catalogue products with filter by match status (`all`, `matched`, `unmatched`, `conflicts`).
- **17 White Sapphire Corrections (`/white-sapphire`)**: Dedicated audit and review dashboard for the 17 White Sapphire SKUs, displaying current title/type/tags vs proposed replacements, provenance message details, and guarded batch apply.
- **Skipped Not in Catalogue (`/skipped`)**: Audit view showing all Telegram candidates not found in the CSV, clearly labeled as `INELIGIBLE_FOR_APPLY`.
- **Catalogue SKU Conflicts (`/conflicts`)**: Review queue for SKUs that appear multiple times in the CSV, preventing accidental ambiguity.
- **Product Detail (`/product/<handle>`)**: Side-by-side comparison of CSV data, live Shopify state, attached Telegram photos and MP4 videos, factual description drafts, and guarded individual apply.

---

## 5. Automated Test Suite

A complete test suite is provided using `pytest` covering all safety invariants, parsing rules, edge cases, and mocked APIs:

- `tests/test_catalog.py`: SKU normalization, description HTML escaping, factual attribute drafting.
- `tests/test_catalog_audit_and_filtering.py`: Dynamic catalogue audit metrics, 2-digit SKU extraction (`RED CORAL, 02`), leading zeroes, apostrophes, duplicate SKU blocking, and strict `SKIPPED_NOT_IN_CATALOGUE` exclusion.
- `tests/test_telegram_inspect.py`: Message classification (photo vs document image vs video), album grouping, captioned/captionless members, service message handling, missing metadata fallback.
- `tests/test_telegram_map.py`: Standalone labels, document filenames (`1698...JPG`), caption-filename agreement and conflicts, correction note parsing, and proposal generation.
- `tests/test_white_sapphire.py`: Closed 17-SKU allowlist, title maps, tag cleanup, SKU 363 special case, and status blocking when live Shopify data is unverified.
- `tests/test_shopify_safeguards.py`: GraphQL pagination, variant ID vs product ID separation, forbidden field mutation blocks (`price`, `inventory`, `sku`, etc.), rate-limit backoff, video processing status polling, and idempotency.
- `tests/test_security_and_privacy.py`: Write-disabled defaults, absence of product creation mutations, directory traversal protection on media endpoints, and credential leak prevention in reports and ZIP archives.

### Running Tests
On Linux:
```bash
.venv/bin/pytest tests -v
```
On Windows:
```bat
.venv\Scripts\pytest tests -v
```
**Outcome**: 40 passed in under 3 seconds.

---

## 6. Security & Privacy Guarantees

- **No Secrets in Deliverables**: Telegram sessions, `.env`, SQLite databases with live data, and private media files are strictly excluded from version control and archives.
- **Safe Media Serving**: The `/media-file` endpoint validates canonical paths and rejects any directory traversal attempts outside `data/media/`.
- **Read-Only Inspection**: Telegram inspection and catalogue mapping tools never make network calls to Shopify.
- **No Global Blanket Mutations**: Mutations require explicit product-level confirmation and verified live product IDs.
