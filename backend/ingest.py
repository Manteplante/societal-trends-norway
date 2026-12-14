"""What an ingestion source hands back, and how far each source has got.

A source's `fetch()` (01_ingestion/*.py) yields `Raw` items. `01_ingestion/run.py`
writes each one into the SQLite warehouse as a `raw_*` table and, when it
carries a watermark, records how far that source has been loaded:

    yield Raw("raw_ssb_05810", df, key=["Kjonn_code", "Alder_code", "Tid_code"],
              watermark=Watermark("ssb_05810", table_id="05810", last_period="2026"))

`mode="upsert"` (the default) is what makes loading incremental: a run adds new
periods and updates revised ones, and never deletes what an earlier run
loaded. `mode="replace"` is for snapshots, like the KLASS region lists.

The run options come from the environment, set by make:

    make ingestion FULL=1        # ignore watermarks: refetch everything
    make ingestion ONLY=05810    # only sources whose name or table id matches
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

import pandas as pd

from . import db


@dataclass(frozen=True)
class Watermark:
    """How far `source` has been loaded: the latest SSB period it holds."""

    source: str
    table_id: str
    last_period: str


@dataclass
class Raw:
    """One raw table to write. `key` is its primary key."""

    name: str
    df: pd.DataFrame
    key: list[str]
    mode: str = "upsert"
    watermark: Optional[Watermark] = None
    note: str = field(default="")

    def __post_init__(self) -> None:
        if not self.name.startswith("raw_"):
            raise ValueError(f"raw table names start with raw_: {self.name!r}")


# ── Run options ───────────────────────────────────────────────────────────────

def full_refresh() -> bool:
    """FULL=1: ignore watermarks and refetch every period."""
    return os.getenv("FULL", "").strip().lower() in {"1", "true", "yes"}


def only() -> list[str]:
    """ONLY=05810,familier: run only matching sources (empty = all)."""
    return [part.strip() for part in os.getenv("ONLY", "").split(",") if part.strip()]


def selected(*names: str) -> bool:
    """Whether a source, known by any of `names`, is in this run."""
    wanted = only()
    return not wanted or any(w in n for w in wanted for n in names)


# ── Watermarks ────────────────────────────────────────────────────────────────

def watermark(source: str) -> Optional[str]:
    """The last period loaded for `source`, or None (never loaded, or FULL=1)."""
    if full_refresh():
        return None
    marks = db.read("etl_watermark", "sqlite")
    if marks.empty:
        return None
    hit = marks.loc[marks["source"] == source, "last_period"]
    return str(hit.iloc[0]) if len(hit) else None


def save_watermark(mark: Watermark, rows: int) -> None:
    """Record a load. Written after the raw rows, so a crash in between only
    means the next run refetches — never that it skips."""
    db.write(
        "etl_watermark",
        pd.DataFrame([{
            "source": mark.source,
            "table_id": mark.table_id,
            "last_period": mark.last_period,
            "rows": int(rows),
            "loaded_at": datetime.now(timezone.utc).replace(tzinfo=None),
        }]),
        ["source"],
    )


def periods_to_fetch(all_periods: list[str], last: Optional[str], window: int, since: Optional[str] = None) -> list[str]:
    """Which periods to ask SSB for.

    `all_periods` is the table's time codes in SSB order (oldest first). With
    no watermark, everything from `since` on. Otherwise every period after the
    watermark, plus the `window` most recent ones up to it — SSB revises recent
    figures, and the upsert overwrites them in place.
    """
    periods = [p for p in all_periods if since is None or p >= since]
    if last is None or last not in periods:
        return periods
    cut = periods.index(last)
    return periods[max(0, cut - window + 1):]


def write(item: Raw) -> dict[str, int]:
    """Write one Raw item, then its watermark. Raises on failure."""
    counts = db.write(item.name, item.df, item.key, mode=item.mode)
    if item.watermark is not None:
        save_watermark(item.watermark, rows=len(item.df))
    return counts


def status() -> pd.DataFrame:
    """Watermarks joined with each raw table's row count — `make db-status`."""
    marks = db.read("etl_watermark", "sqlite")
    if marks.empty:
        return marks
    marks = marks.copy()
    marks["raw_rows"] = [
        _count(f"raw_{source}") for source in marks["source"]
    ]
    return marks[["source", "table_id", "last_period", "raw_rows", "loaded_at"]]


def _count(table: str) -> Optional[int]:
    found = db.query(f'select count(*) as n from "{db.ident(table)}"', "sqlite")
    return int(found.iloc[0, 0]) if not found.empty else None

