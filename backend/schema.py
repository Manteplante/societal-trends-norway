"""Table definitions for the warehouse — identical in SQLite and Postgres.

Two kinds of table:

- **Fixed** bookkeeping tables, declared here: `etl_tables` (the registry: every
  data table's layer, primary key and read order), `etl_watermark` (how far each
  source has been loaded) and `etl_runs` (one row per pipeline stage run).
- **Data** tables — `raw_*`, `dim_*`, `fact_*` and the delivery tables pages
  read — whose columns come from the DataFrame written to them. `from_frame()`
  turns a frame plus its key into a `Table`.

Every data table carries a primary key and a `_row_hash` column. The hash is
computed once, when SQLite is written, and copied verbatim by `make push`; sync
and `make check-database` compare hashes, never recompute them, so a value that
round-trips differently through Postgres (a float, a timestamp) cannot fake a
difference.

Names are unqualified. On Postgres the engine maps them into
`SUPABASE_DB_SCHEMA` (see `db.engine`), so the same `Table` works in both.
"""

from __future__ import annotations

import pandas as pd
from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    Date,
    DateTime,
    Float,
    Integer,
    LargeBinary,
    MetaData,
    Table,
    Text,
)

ROW_HASH = "_row_hash"

# Layers, by name prefix. Anything without a prefix is a delivery table — the
# names pages already load (`befolkning_endringer`, ...), kept unprefixed so no
# page changes.
LAYERS = (("raw_", "raw"), ("dim_", "dim"), ("fact_", "fact"), ("etl_", "etl"))

# Push order: dimensions before the facts that point at them, delivery last, so
# a reader of the replica never sees a fact whose key is not there yet.
PUSH_ORDER = {"etl": 0, "dim": 1, "fact": 2, "raw": 3, "delivery": 4, "figure": 5}


def layer(name: str) -> str:
    if name == "figures":
        return "figure"
    for prefix, label in LAYERS:
        if name.startswith(prefix):
            return label
    return "delivery"


metadata = MetaData()

etl_tables = Table(
    "etl_tables",
    metadata,
    Column("name", Text, primary_key=True),
    Column("layer", Text, nullable=False),
    Column("key_columns", Text, nullable=False),  # comma-separated
    Column("order_by", Text, nullable=False, default=""),  # comma-separated
    Column(ROW_HASH, Text, nullable=False),
)

etl_watermark = Table(
    "etl_watermark",
    metadata,
    Column("source", Text, primary_key=True),
    Column("table_id", Text, nullable=False),
    Column("last_period", Text, nullable=False),  # SSB Tid code: "2025", "2025M10"
    Column("rows", BigInteger, nullable=False),
    Column("loaded_at", DateTime, nullable=False),
    Column(ROW_HASH, Text, nullable=False),
)

etl_runs = Table(
    "etl_runs",
    metadata,
    Column("run_id", Integer, primary_key=True),
    Column("stage", Text, nullable=False),  # ingest | build | push
    Column("target", Text, nullable=False),  # a source, a table, or "all"
    Column("started_at", DateTime, nullable=False),
    Column("finished_at", DateTime),
    Column("status", Text, nullable=False),  # running | ok | failed
    Column("detail", Text, nullable=False, default=""),
    Column(ROW_HASH, Text, nullable=False),
)

figures = Table(
    "figures",
    metadata,
    Column("name", Text, primary_key=True),
    Column("png", LargeBinary, nullable=False),
    Column(ROW_HASH, Text, nullable=False),
)

FIXED = {t.name: t for t in (etl_tables, etl_watermark, etl_runs, figures)}


def column_type(series: pd.Series):
    """The SQL type for a pandas column — the same answer for both databases."""
    dtype = series.dtype
    if pd.api.types.is_bool_dtype(dtype):
        return Boolean()
    if pd.api.types.is_integer_dtype(dtype):
        return BigInteger()
    if pd.api.types.is_float_dtype(dtype):
        return Float()
    if pd.api.types.is_datetime64_any_dtype(dtype):
        return DateTime()
    if dtype == object and len(series.dropna()):
        sample = series.dropna().iloc[0]
        if isinstance(sample, bytes):
            return LargeBinary()
        if isinstance(sample, pd.Timestamp):
            return DateTime()
        if hasattr(sample, "isoformat") and not isinstance(sample, str):
            return Date()
    return Text()


def from_frame(name: str, df: pd.DataFrame, key: list[str], md: MetaData | None = None) -> Table:
    """A `Table` shaped like `df`, keyed on `key`, plus the `_row_hash` column."""
    missing = [k for k in key if k not in df.columns]
    if missing:
        raise ValueError(f"{name}: key column(s) {missing} not in the frame")
    if not key:
        raise ValueError(f"{name}: every table needs a primary key")

    columns = [
        Column(str(col), column_type(df[col]), primary_key=col in key, nullable=col not in key)
        for col in df.columns
        if col != ROW_HASH
    ]
    columns.append(Column(ROW_HASH, Text, nullable=False))
    return Table(name, md if md is not None else MetaData(), *columns)
