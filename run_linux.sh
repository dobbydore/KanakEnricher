#!/usr/bin/env bash
set -e

cd "$(dirname "$0")"

if [ ! -f ".venv/bin/python" ]; then
    echo "Virtual environment not found. Run ./setup_linux.sh first."
    exit 1
fi

if [ ! -f ".env" ]; then
    cp .env.example .env
    echo "Created .env. Please configure it with your credentials and re-run."
    exit 1
fi

# Run serve by default if no arguments are passed, or forward all arguments
if [ $# -eq 0 ]; then
    exec .venv/bin/python main.py serve
else
    exec .venv/bin/python main.py "$@"
fi
