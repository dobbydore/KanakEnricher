import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest


@pytest.fixture(autouse=True)
def _fast_shopify_verify(monkeypatch):
    """Keep post-write verification tests fast: no retry sleeps."""
    from kanak import shopify
    monkeypatch.setattr(shopify, "VERIFY_ATTEMPTS", 1)
    monkeypatch.setattr(shopify, "VERIFY_DELAY_SECONDS", 0.0)
