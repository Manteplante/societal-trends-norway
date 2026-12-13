"""Tables in, tables out — from the local SQLite warehouse or Supabase Postgres, same calls.

    load("befolkning_endringer")             -> DataFrame, empty if it isn't there
    save("befolkning_endringer", df)         -> writes the SQLite warehouse
    tables()                                 -> ["befolkning_endringer", ...]
    sql("select ... from fact_x join dim_region using (region_sk)")  -> DataFrame

    save_figure("trend", fig) / load_figure("trend") / figures()

Pick where reads come from — SQLite (local, the default) or Supabase Postgres:

    DATA_SOURCE=postgres make app             # per process (or export it in ~/.bashrc)
    storage.use("postgres")                   # per notebook / script, from here on
    storage.load("dim_region", source="sqlite")   # per call

The pipeline, the notebooks and the app all use these functions. A table is a
name; where it lives is this module's business (and `db`'s, underneath).

**Reads never raise**: a missing database file, an unreachable Postgres or a
missing table all come back empty, so pages show an empty state instead of a
stack trace. **Writes do raise**, and only ever go to SQLite — the master copy.
Postgres changes through `make push` alone, so the two can be checked against
each other (`make check-database`).
"""

from __future__ import annotations

import io
from pathlib import Path
from typing import Optional

import pandas as pd

from . import config, db, schema

# The hidden key a table gets when `save()` is given none: the row number. It
# keeps the frame's row order, which some pages read their category order from.
ROW = "_row"

_SOURCE: Optional[str] = None  # set by use(); None means config.DATA_SOURCE


# ── Streamlit niceties, optional ──────────────────────────────────────────────
# These modules are imported from notebooks and plain scripts too, where
# `st.cache_data` warns.

def _cache(ttl: int, max_entries: int):
    """`st.cache_data` when a Streamlit runtime is live, otherwise a no-op.

    `max_entries` is the memory guard: caches evict least-recently-used entries
    past that count instead of growing until the TTL expires. Raise it if you
    have many small tables; lower it if you have a few very large ones.
    """
    try:
        import streamlit as st
        import streamlit.runtime

        if streamlit.runtime.exists():
            return st.cache_data(ttl=ttl, max_entries=max_entries)
    except Exception:
        pass
    return lambda func: func


# ── Choosing the source ───────────────────────────────────────────────────────

def use(source: str) -> str:
    """Read from "sqlite" or "postgres" from now on, in this process."""
    global _SOURCE
    _SOURCE = db.resolve(source)
    return _SOURCE


def current() -> str:
    """Where reads go right now: "sqlite" or "postgres"."""
    return db.resolve(_SOURCE)


def describe(source: Optional[str] = None) -> str:
    """Where tables are read from, for status messages. Never includes a credential."""
    source = db.resolve(source or _SOURCE)
    if source == "sqlite":
        try:
            where = config.SQLITE_PATH.relative_to(config.ROOT)
        except ValueError:
            where = config.SQLITE_PATH
        return f"SQLite {where}"
    return f"Supabase Postgres, schema {config.SUPABASE_DB_SCHEMA}"


# ── Reading ───────────────────────────────────────────────────────────────────

@_cache(ttl=600, max_entries=8)
def load(name: str, *, source: Optional[str] = None, columns: Optional[list[str]] = None) -> pd.DataFrame:
    """Read one table by name, in its stored order. Empty if it isn't there.

    `columns=[...]` reads only those columns.
    """
    df = db.read(name, source or _SOURCE, columns=columns)
    return df.drop(columns=[ROW], errors="ignore")


@_cache(ttl=600, max_entries=8)
def sql(query: str, *, source: Optional[str] = None, params: Optional[dict] = None) -> pd.DataFrame:
    """Run a SELECT against the warehouse. Table names are the same in both databases."""
    return db.query(query, source or _SOURCE, params)


def tables(source: Optional[str] = None) -> list[str]:
    """Names of every data table (raw, dims, facts, delivery) — bookkeeping excluded."""
    found = db.tables(source or _SOURCE)
    return [t for t in found if schema.layer(t) not in ("etl", "figure")]


@_cache(ttl=600, max_entries=8)
def load_figure(name: str, *, source: Optional[str] = None) -> Optional[bytes]:
    """A saved PNG by name, for `st.image`. None if it isn't there."""
    df = db.read("figures", source or _SOURCE)
    if df.empty:
        return None
    match = df.loc[df["name"] == name, "png"]
    return bytes(match.iloc[0]) if len(match) else None


def figures(source: Optional[str] = None) -> list[str]:
    """Names of every saved figure."""
    df = db.read("figures", source or _SOURCE, columns=["name"])
    return sorted(df["name"]) if not df.empty else []


# ── Writing (SQLite only; raises on failure) ──────────────────────────────────

def _sqlite_only(source: Optional[str]) -> None:
    if db.resolve(source or "sqlite") != "sqlite":
        raise ValueError(
            "Writes go to SQLite only — it is the master copy. "
            "Postgres changes through `make push`."
        )


def save(
    name: str,
    df: pd.DataFrame,
    *,
    key: Optional[list[str]] = None,
    order_by: Optional[list[str]] = None,
    mode: str = "replace",
    source: Optional[str] = None,
) -> dict[str, int]:
    """Write a table to the SQLite warehouse. Raises on any failure.

    `key` is the table's primary key. Without one, the row number becomes the
    key (`_row`, hidden on read) and the table keeps the frame's row order.

    mode="replace" (default) makes the table exactly `df`: rows no longer in it
    are deleted. mode="upsert" only adds and updates — for incremental loads.
    Either way, unchanged rows are not rewritten.
    """
    _sqlite_only(source)
    frame = df.reset_index(drop=True)
    if not key:
        frame = frame.drop(columns=[ROW], errors="ignore")
        frame.insert(0, ROW, range(len(frame)))
        key, order_by = [ROW], order_by or [ROW]

    counts = db.write(name, frame, key, mode=mode, order_by=order_by)
    print(
        f"[storage] {name}: {len(frame):,} rows "
        f"(+{counts['inserted']:,} new, {counts['updated']:,} changed, "
        f"{counts['deleted']:,} removed)"
    )
    return counts


def save_figure(name: str, fig, dpi: int = 150) -> None:
    """Write a Matplotlib figure as PNG into the warehouse's `figures` table."""
    buffer = io.BytesIO()
    fig.savefig(buffer, format="png", dpi=dpi, bbox_inches="tight")
    db.write("figures", pd.DataFrame([{"name": name, "png": buffer.getvalue()}]), ["name"])
    print(f"[storage] figure {name}")


def import_files(folder: Optional[Path] = None) -> list[str]:
    """Load every table file in `folder` (default 02_data/tables/) into SQLite.

    One table per file, named after it; PNGs become figures. No SSB fetch — for
    moving existing files into the warehouse. `*_code` columns are read as text,
    so SSB codes keep their leading zeros ("0301", not 301).
    """
    folder = folder or config.TABLES_DIR
    imported = []
    if not folder.is_dir():
        print(f"[storage] {folder} does not exist — nothing to import")
        return imported

    for path in sorted(folder.iterdir()):
        suffix = path.suffix.lower()
        if suffix == ".png":
            db.write("figures", pd.DataFrame([{"name": path.stem, "png": path.read_bytes()}]), ["name"])
            print(f"[storage] figure {path.stem}")
        elif suffix in DATA_SUFFIXES:
            df = read_file(path, codes_as_text=True)
            save(path.stem, df)
        else:
            continue
        imported.append(path.name)
    print(f"[storage] {len(imported)} file(s) imported into {describe('sqlite')}")
    return imported


# ── Raw files ─────────────────────────────────────────────────────────────────
# Ingestion still writes 02_data/raw/ as files, which transform.py reads back.
# FILE_FORMAT picks what it writes; reading accepts all three.

DATA_SUFFIXES = (".csv", ".parquet", ".xlsx", ".xls")


def data_suffix() -> str:
    """The extension ingestion writes, e.g. ".csv"."""
    suffix = f".{config.FILE_FORMAT}"
    if suffix not in DATA_SUFFIXES:
        raise ValueError(
            f"FILE_FORMAT={config.FILE_FORMAT!r} is not supported. "
            f"Use one of: {', '.join(s.lstrip('.') for s in DATA_SUFFIXES)}."
        )
    return suffix


def _code_columns(handle, suffix: str) -> dict:
    """{column: str} for every `*_code` column, read from the header only."""
    if suffix == ".parquet":
        return {}  # parquet keeps the type it was written with
    header = pd.read_excel(handle, nrows=0) if suffix in (".xlsx", ".xls") else pd.read_csv(handle, nrows=0)
    handle.seek(0)
    return {c: str for c in header.columns if str(c).endswith("_code")}


def read_file(path: Path, *, codes_as_text: bool = False, **kwargs) -> pd.DataFrame:
    """Read one local file, format taken from its extension."""
    suffix = path.suffix.lower()
    with path.open("rb") as handle:
        if codes_as_text:
            kwargs.setdefault("dtype", _code_columns(handle, suffix))
        if suffix == ".parquet":
            return pd.read_parquet(handle, **kwargs)
        if suffix in (".xlsx", ".xls"):
            return pd.read_excel(handle, **kwargs)
        return pd.read_csv(handle, **kwargs)


def write_frame(path: Path, df: pd.DataFrame) -> Path:
    """Write a DataFrame to an explicit path, format taken from its extension."""
    path.parent.mkdir(parents=True, exist_ok=True)
    suffix = path.suffix.lower()
    if suffix == ".parquet":
        df.to_parquet(path, index=False)
    elif suffix in (".xlsx", ".xls"):
        df.to_excel(path, index=False)
    else:
        df.to_csv(path, index=False)
    return path


# ── Diagnostics ───────────────────────────────────────────────────────────────
# Deliberately generic about credentials. SUPABASE_DB_URL holds the database
# password, so nothing here reads out, formats or echoes it — not the URL, not
# the host (it carries the project ref), not the user — and no message from the
# driver is passed through. The output says what to check, and is safe to paste
# into an issue or a CI log.

def _url_shape(url: str) -> list[str]:
    """What kind of connection string it is — never any part of its content."""
    notes = []
    if not url.startswith(("postgresql://", "postgres://", "postgresql+psycopg://")):
        notes.append("  ✗ it does not start with postgresql:// — copy the URI form from Supabase → Connect")
    if "pooler.supabase.com:6543" in url:
        notes.append("  ✗ it is the TRANSACTION pooler (port 6543). Use the SESSION pooler (port 5432):")
        notes.append("    the warehouse sets search_path per session, which transaction mode drops.")
    elif "pooler.supabase.com" in url:
        notes.append("  ✓ it is a Supabase session pooler URI (IPv4) — the recommended one")
    elif ".supabase.co" in url:
        notes.append("  ! it is the DIRECT connection, which is IPv6-only. If it does not connect,")
        notes.append("    use the session pooler URI instead (Supabase → Connect → Session pooler).")
    if "[YOUR-PASSWORD]" in url:
        notes.append("  ✗ it still contains the [YOUR-PASSWORD] placeholder")
    return notes


def diagnose() -> list[str]:
    """Human-readable configuration check. Reports settings and presence, never values."""
    lines = ["Configuration", ""]
    lines.append(f"  ✓ DATA_SOURCE={config.DATA_SOURCE} — the app reads {describe(config.DATA_SOURCE) if config.DATA_SOURCE in db.SOURCES else '?'}")
    if config.DATA_SOURCE not in db.SOURCES:
        lines.append(f"  ✗ DATA_SOURCE must be one of {db.SOURCES}")

    lines += ["", "SQLite (local, the master copy)", ""]
    if config.SQLITE_PATH.is_file():
        found = tables("sqlite")
        lines.append(f"  ✓ {describe('sqlite')} — {len(found)} table(s)")
    else:
        lines.append(f"  — {describe('sqlite')} does not exist yet.")
        lines.append("    make db-import (from 02_data/tables/) or make pipeline creates it.")

    lines += ["", "Supabase Postgres (the replica)", ""]
    url = db.postgres_url()
    if not url:
        lines += ["  — SUPABASE_DB_URL is not set, so everything stays local.",
                  "    To use Supabase: export SUPABASE_DB_URL=... in ~/.bashrc, then open a new shell."]
        return lines

    origin = "environment" if config.SUPABASE_DB_URL else "[connections.postgresql] in Streamlit secrets"
    lines.append(f"  ✓ SUPABASE_DB_URL is set (from the {origin})")
    lines.append(f"    schema: {config.SUPABASE_DB_SCHEMA}")
    lines += _url_shape(url)

    if db.ping("postgres"):
        lines += ["", "  ✓ connection working.",
                  f"    tables visible remotely: {len(tables('postgres'))}"]
        return lines

    lines += ["", "  ✗ could not connect.", "",
              "    Things to check, commonest first:",
              "      • the password in the URL is the database password (Project Settings →",
              "        Database), not an API key — and special characters are URL-encoded",
              "      • the project is not paused (free projects pause when idle)",
              "      • the session pooler URI, not the direct host, on an IPv4-only network",
              "      • in a deployed app, the URL is saved as url under [connections.postgresql]",
              "",
              "    Reads soft-fail, so the dashboard looks empty rather than erroring."]
    return lines
