"""Run CommDeck Applications panel from the source checkout."""

from __future__ import annotations

import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SOURCE_ROOT = PROJECT_ROOT / "src"
sys.path.insert(0, str(SOURCE_ROOT))

from commdeck.applications import main  # noqa: E402


if __name__ == "__main__":
    raise SystemExit(main())
