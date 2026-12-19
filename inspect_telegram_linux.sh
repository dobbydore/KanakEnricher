#!/usr/bin/env bash
set -e

cd "$(dirname "$0")"

echo "=== Kanak Enricher: Telegram diagnostic inspection ==="
echo "This only reads Telegram messages and reports media metadata. It does NOT access Shopify."

if [ ! -f ".venv/bin/python" ]; then
    echo "Python environment not found. Run ./setup_linux.sh first."
    exit 1
fi

if [ ! -f ".env" ]; then
    echo ".env not found. Run ./setup_linux.sh first, then add Telegram API credentials."
    exit 1
fi

echo ""
echo "Default scan: latest 500 messages; no media binaries downloaded."
echo "To download a small local sample, run:"
echo "  ./run_linux.sh telegram-inspect --limit 500 --download-sample 10"
echo ""

exec .venv/bin/python main.py telegram-inspect --limit 500 "$@"
