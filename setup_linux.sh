#!/usr/bin/env bash
set -e

# Change directory to the repository root
cd "$(dirname "$0")"

echo "======================================================="
echo "   Kanak Products Enricher: Linux Setup"
echo "======================================================="

# 1. Verify Python 3 installation
if ! command -v python3 >/dev/null 2>&1; then
    echo "Error: Python 3 was not found."
    echo "Install Python 3.10+ using your distribution package manager:"
    echo "  Ubuntu/Debian:  sudo apt update && sudo apt install -y python3 python3-venv python3-pip"
    echo "  Fedora/RHEL:    sudo dnf install -y python3 python3-pip"
    echo "  Arch Linux:     sudo pacman -S python python-pip"
    echo "  macOS (Homebrew): brew install python@3.11"
    exit 1
fi

# 2. Check Python version (>= 3.10)
python3 -c '
import sys
if sys.version_info < (3, 10):
    print(f"Error: Python 3.10 or newer is required (found {sys.version.split()[0]}).")
    sys.exit(1)
'

# 3. Clean up Windows/foreign virtual environments if copied over
if [ -d ".venv" ] && [ ! -f ".venv/bin/python" ]; then
    echo "Notice: Existing .venv was created on Windows or another OS (missing .venv/bin/python)."
    echo "Removing and recreating fresh Linux virtual environment..."
    rm -rf .venv
fi

if [ ! -d ".venv" ]; then
    echo "Creating virtual environment in .venv..."
    if ! python3 -m venv .venv 2>/dev/null; then
        echo "Error: Could not create the virtual environment."
        echo "On Ubuntu/Debian systems, install the python3-venv package:"
        echo "  sudo apt update && sudo apt install -y python3-venv python3-pip"
        exit 1
    fi
fi

# 4. Clean up any stale Windows bytecode
find . -maxdepth 3 -type d -name "__pycache__" -exec rm -rf {} + 2>/dev/null || true

# 5. Install dependencies
echo "Upgrading pip and installing dependencies from requirements.txt..."
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements.txt
chmod +x *.sh 2>/dev/null || true

# 5. Initialize environment file if missing
if [ ! -f ".env" ]; then
    cp .env.example .env
    echo ""
    echo "Created .env from .env.example."
fi

# 6. Initialize SQLite DB
echo "Initializing SQLite database schema..."
.venv/bin/python main.py init-db

echo ""
echo "======================================================="
echo " Setup complete!"
echo "======================================================="
echo "Next steps:"
echo " 1. Configure .env with your credentials:"
echo "      nano .env"
echo " 2. (Optional) Run diagnostic inspection of Telegram:"
echo "      ./inspect_telegram_linux.sh"
echo " 3. Launch the local web interface:"
echo "      ./run_linux.sh"
echo "======================================================="
