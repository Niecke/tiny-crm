#!/usr/bin/env python3
"""Sync every connected account with Google Contacts, then read Gmail for those
who turned it on. Meant to run from a CronJob.

Usage:
    python scripts/google_sync.py

The same as `python -m app.cli google-sync`, under the name the other CronJob
scripts have. Reads DATABASE_URL and the GOOGLE_* settings from the
environment (or backend/.env). Exits non-zero when any account's sync failed,
so a broken sync is a failed Job rather than contacts quietly drifting apart.
"""

from __future__ import annotations

import sys
from pathlib import Path

# Run directly (`python scripts/google_sync.py`) and Python puts this script's
# directory on sys.path, not the backend root -- so `app` wouldn't import.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.cli import cli  # noqa: E402
from app.logging_config import configure_logging  # noqa: E402

if __name__ == "__main__":
    configure_logging()
    cli(["google-sync"])
