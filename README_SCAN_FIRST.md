# Telegram diagnostic scanner — run this first

This is a **read-only diagnostic scanner** for discovering how your real Telegram product group is structured. It inspects messages and media metadata so the later matcher can be built around observed patterns instead of assumptions. This build also checks whether the group was migrated from a basic group to a supergroup and attempts to inspect both histories.

It does **not** call Shopify, change Telegram, upload files, change product records, or automatically decide which product owns each media file.

## What it records

- Telegram message ID and timestamp, in chronological order
- The full message text/caption (so product-label styles can be inspected)
- Telethon message/media class and a high-level type: photo, document image, document video, audio, voice message, video note, sticker, animation, other document, webpage preview, text-only, etc.
- Original filename where Telegram exposes it, extension, MIME type and reported file size
- Width, height, available video/audio duration, photo size-variant count, audio title/performer (when exposed)
- Document attribute classes and selected details (for example, video/audio/filename attributes)
- Telegram `grouped_id`, plus album/group size so photos sent as an album can be distinguished
- Basic-group-to-supergroup migration metadata and, where Telegram exposes the legacy entity, a separate scan of the old group history
- Source chat ID/title on every message row, because message IDs can overlap across the legacy group and the current supergroup
- Numeric tokens such as `2312`, `2443`, or `672`
- A **heuristic** flag for short messages containing both letters and a numeric token
- `candidate_blocks.csv`, which shows what messages/media follow each potential product-label caption until the next potential label. This is only a diagnostic view, **not a confirmed media assignment**.

## 1. Install and prepare

### On Linux / macOS:
1. Run `./setup_linux.sh` (or `./setup.sh`).
2. In `.env`, fill in `TELEGRAM_API_ID` and `TELEGRAM_API_HASH`. Obtain them from <https://my.telegram.org/apps>.
3. Sign in to Telegram in your terminal:
   ```bash
   ./run_linux.sh telegram-login
   ```

### On Windows:
1. Run `setup_windows.bat` once.
2. In `.env`, fill in `TELEGRAM_API_ID` and `TELEGRAM_API_HASH`.
3. Sign in to Telegram in your Command Prompt:
   ```bat
   .venv\Scripts\python.exe main.py telegram-login
   ```

Keep `api_hash`, your login code, Telegram password and `data/telegram/*.session` private. Do not paste them into chat or include them in report files. The authenticated session stays locally on your machine.

## If a scan reports only one message (diagnose the target first)

If a previous report showed just one `service` message even though the group contains many posts, this build checks migration metadata and attempts to scan the original basic-group history as well as the current supergroup. The target diagnostic also lists the signed-in Telegram API account and shows legacy chat metadata when available.

**On Linux:**
```bash
./diagnose_telegram_linux.sh
# or test explicit group:
./run_linux.sh telegram-diagnose --group "kanak products"
```

**On Windows:**
```bat
diagnose_telegram_windows.bat
# or test explicit group:
.venv\Scripts\python.exe main.py telegram-diagnose --group "kanak products"
```

The command writes a JSON diagnostic under `data/telegram_diagnostic/`. Compare the selected ID, entity class/type, last message ID, and recent message previews. If the selected entry's last message ID is `1` and it shows one service message, you may have selected an empty/new/incorrect peer. If the dialog says the last message ID is much larger but both recent-history calls return one message, share the diagnostic JSON after reviewing its previews for private information. It reads metadata only, downloads no media, and never calls Shopify.

## Migration-aware history

When a basic Telegram group has been upgraded to a supergroup, the API exposes migration metadata on the current supergroup. Telegram's API guidance says clients may need to load history from both the original basic group and the new supergroup; this scanner checks for that metadata and attempts both sources. If Telegram Desktop shows old posts but the inspector still sees only the new service message, inspect `summary.json` for `migration`, `history_sources`, and any `source_errors`. The desktop app can also retain local history, so inaccessible API history is not assumed to be recoverable automatically.

The message and candidate-block CSVs include `source_chat_id` because message IDs from two separate chat histories are not globally unique.

## 2. Run a diagnostic scan

**On Linux:**
```bash
./inspect_telegram_linux.sh
# Or with options:
./run_linux.sh telegram-inspect --limit 500
```

**On Windows:**
```bat
inspect_telegram_windows.bat
# Or in Command Prompt:
.venv\Scripts\python.exe main.py telegram-inspect --limit 500
```

If `TELEGRAM_GROUP` is already configured in `.env`, the scanner first tries to resolve that group. Otherwise, it lists group/channel dialogs available to your logged-in account and asks you to select the exact `kanak products` group by number.

The default scans up to 500 messages from each available history source (current supergroup and migrated legacy group, if detected) and downloads **no media binaries**. If you want to visually inspect a limited sample too, run:

```bash
# Linux:
./run_linux.sh telegram-inspect --limit 500 --download-sample 10

# Windows:
.venv\Scripts\python.exe main.py telegram-inspect --limit 500 --download-sample 10
```

This downloads up to 10 media files from the scanned message window into a local `media_samples` directory. Files can be large, so leave this option at zero initially. The scanner caps it at 100.

To change the message count, use `--limit 1000`. Setting `--limit 0` requests all available history and requires typing `ALL` at an interactive confirmation prompt. Start with a limited scan.

You can explicitly choose a group with `--group "Exact group title"` or a username/link, for example:

```bash
# Linux:
./run_linux.sh telegram-inspect --group "kanak products" --limit 500

# Windows:
.venv\Scripts\python.exe main.py telegram-inspect --group "kanak products" --limit 500
```


## 3. Output files

Reports are written to `data\telegram_inspection\telegram_inspection_YYYYMMDD_HHMMSS\`:

- `report.md` — summary and provisional caption/media sequence table
- `summary.json` — counts by type, MIME type and extension; album/group statistics, history-source details and migration metadata
- `messages.csv` — one row per message, with caption, media metadata, numeric tokens, grouped ID and message class
- `candidate_blocks.csv` — provisional groups of messages that occur between potential product labels
- `telegram_inspection_report.zip` — a small archive containing the four report files; it **does not** include media binaries or Telegram credentials
- `media_samples\` — only created when `--download-sample` is greater than zero; stays outside the report ZIP

Captions and filenames can contain private business information. Inspect the reports before sharing them. Do not send your `.env`, `.session` files, login codes or API hashes.

## 4. What to send back for scanner refinement

First review `report.md`. For the most useful next step, share the report ZIP after checking it for private information. It will show which media types Telegram actually exposes, how album IDs are represented, whether product titles and SKUs are captions or standalone text messages, how filenames are formatted, and how media messages appear between label messages.

If the report contains a caption or filename you consider sensitive, omit it or share only `summary.json` and selected redacted rows instead.

## After a successful inspection: build a media-mapping proposal

Once `telegram-inspect` has produced `messages.csv`, run:

```bat
.venv\Scripts\python.exe main.py telegram-map
```

This reads the latest local inspection `messages.csv` and writes a `media_mapping_proposal` folder next to that inspection. It creates:

- `media_items.csv`: one row per media message with SKU evidence and a reason.
- `product_media_groups.csv`: images/videos grouped by normalized numeric SKU and cross-checked against the bundled product CSV.
- `summary.json` and `report.md`: counts and review notes.
- `telegram_media_mapping_proposal.zip`: the reports packaged together.

To map a specific inspection or supply another catalogue export:

```bat
.venv\Scripts\python.exe main.py telegram-map --input "data\telegram_inspection\telegram_inspection_YYYYMMDD_HHMMSS\messages.csv" --catalog "data\source\Kanak Products - Products.csv"
```

The map stage is still read-only. It accepts SKU values with 1–12 digits, including short values such as `02`, treats an end-anchored caption like `RED CORAL, 02` as a product label, compares labels to filename prefixes such as `02.JPG`, `1698...JPG`, and `1698..MP4`, and flags caption/filename or catalogue SKU conflicts. It does not upload files or change Shopify.

Review these status types carefully:

- `high_caption_filename_agreement`: caption SKU and filename SKU agree.
- `high_sequence_filename_agreement`: filename SKU agrees with the preceding standalone product label.
- `high_caption_direct_media`: a native photo has its product label in the same message but no filename SKU.
- `medium_filename_only_candidate`: filename has a SKU-like prefix but no matching product label was seen in its message block.
- `review_*`: the evidence conflicts and should not be auto-applied.

A unique catalogue match means exactly one product handle in the supplied CSV uses the normalized SKU. It does not prove the same product is present in the live Shopify store; the live read-only Shopify sync remains a separate verification step.

Long correction notes that list multiple SKUs and correct a gemstone category are exported separately as `correction_overrides.csv`. Affected product media groups are marked `review_correction_override`; the override is surfaced as a review clue, not automatically written to the store.
