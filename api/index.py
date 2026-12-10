"""Vercel serverless entrypoint exposing the FastAPI app."""

from __future__ import annotations

import sys
from pathlib import Path

# Ensure project root is on sys.path when Vercel executes api/index.py
ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app import app  # noqa: E402, F401
