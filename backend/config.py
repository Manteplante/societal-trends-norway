"""Configuration — the only module that reads the environment.

Copy `.env.example` to `.env` to override anything here. Every value has a
working default, so an empty `.env` (or no `.env` at all) is a valid setup.
"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]  # the repo root, not backend/
load_dotenv(ROOT / ".env")


def _text(name: str, default: str = "") -> str:
    return (os.getenv(name) or "").strip() or default


def _flag(name: str) -> bool:
    return _text(name).lower() in {"1", "true", "yes", "on"}


def _dir(name: str, default: str) -> Path:
    raw = Path(_text(name, default)).expanduser()
    return raw if raw.is_absolute() else (ROOT / raw).resolve()


APP_NAME = _text("APP_NAME", "Testing ssb wrapper and streamlit deployment")
APP_ICON = _text("APP_ICON", "📦")

RAW_DIR = _dir("RAW_DIR", "02_data/raw")          # what ingestion writes
TABLES_DIR = _dir("TABLES_DIR", "02_data/tables")  # what the app reads

# What the pipeline *writes*: csv, parquet, or xlsx. Reading always accepts all
# three, whatever you drop in — this only picks the output format.
#   csv      readable anywhere, biggest files
#   parquet  smallest and fastest, keeps dtypes  (recommended once data grows)
#   xlsx     only when a human needs to open it in Excel
FILE_FORMAT = _text("FILE_FORMAT", "csv").strip(".").lower()

# ── The warehouse ─────────────────────────────────────────────────────────────
# SQLite is the master copy; Supabase Postgres is a replica fed by `make push`.
# Export these in ~/.bashrc — exported variables win over .env (load_dotenv
# never overrides), and .env.example only documents them.

# Where reads go: "sqlite" (local) or "postgres" (Supabase). Writes always go to
# SQLite. Override per process (`DATA_SOURCE=postgres make app`) or per call
# (`storage.use("postgres")`, `storage.load(name, source="postgres")`).
DATA_SOURCE = _text("DATA_SOURCE", "sqlite").lower()
SQLITE_PATH = _dir("SQLITE_PATH", "02_data/warehouse.sqlite")

# Supabase → Connect → Session pooler URI (IPv4; the direct host is IPv6-only).
# Holds the database password: never print it, never commit it.
SUPABASE_DB_URL = _text("SUPABASE_DB_URL")
# Not `public`: Supabase exposes `public` through its Data API.
SUPABASE_DB_SCHEMA = _text("SUPABASE_DB_SCHEMA", "samfunn")

# Supabase Storage — optional. Leave SUPABASE_BUCKET empty to stay entirely local.
# URL and key may instead come from [connections.supabase] in Streamlit secrets.
SUPABASE_URL = _text("SUPABASE_URL")
SUPABASE_KEY = _text("SUPABASE_KEY")  # publishable for the app, secret for uploads
SUPABASE_BUCKET = _text("SUPABASE_BUCKET")
SUPABASE_PREFIX = _text("SUPABASE_PREFIX").strip("/")
SUPABASE_UPLOAD = _flag("SUPABASE_UPLOAD")  # upload tables after writing them locally
