"""Katalog historii panelu. Leży poza repozytorium."""

from __future__ import annotations

import os
from pathlib import Path


def katalog_historia() -> Path:
    """Domyślnie ~/maly-solana-panel/historia. PANEL_HISTORIA nadpisuje katalog."""
    surowe = os.environ.get("PANEL_HISTORIA")
    if surowe is None or not surowe.strip():
        return Path.home() / "maly-solana-panel" / "historia"
    return Path(surowe.strip()).expanduser()
