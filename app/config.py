"""Application configuration."""
from __future__ import annotations

import os
from pathlib import Path

# SQLite database location. In the container it lives on the mounted volume.
DATA_DIR = Path(os.getenv("DATA_DIR", "/workspace/data"))
DB_PATH = Path(os.getenv("CRPS_DB_PATH", DATA_DIR / "crps.db"))

# Verification tolerance: draft interval must cover the reachable interval.
# A small absolute+relative slack absorbs binary float noise only.
ABS_TOL = float(os.getenv("CRPS_ABS_TOL", "1e-12"))
REL_TOL = float(os.getenv("CRPS_REL_TOL", "1e-12"))


def ensure_dirs() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
