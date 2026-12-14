"""The warehouse: SQLite (master) and Supabase Postgres (replica), one API.

    write("raw_ssb_05810", df, key=[...])                 -> {"inserted": n, "updated": n, ...}
    write("dim_region", df, key=[...], mode="replace")    -> also deletes keys not in df
    read("befolkning_endringer", source="postgres")       -> DataFrame, empty on any failure
    query("select ... join ...", source="sqlite")         -> DataFrame
    tables(source)                                        -> ["befolkning_endringer", ...]

The only module that speaks SQL. `storage` (what pages and notebooks call) and
`sync` (push / pull / check) are built on it.

**Reads soft-fail, writes hard-fail** — the same rule as before the warehouse:
a missing database file or an unreachable Postgres reads as an empty frame, so
pages show their empty state; a failed write raises.

**Both dialects, one code path.** SQLite (>= 3.24) and Postgres both speak
`INSERT ... ON CONFLICT (key) DO UPDATE` and row-value `IN`, so upserts and
deletes are written once. On Postgres every session's `search_path` is set to
`SUPABASE_DB_SCHEMA`, which keeps table names unqualified everywhere — in this
module, in `storage.sql()` and in hand-written notebook SQL alike.

**The connection URL holds the password.** Nothing here formats, logs or
re-raises it: SQLAlchemy masks it in `repr`, and connection failures are
re-raised with a generic message (the original stays chained for a traceback).
"""

from __future__ import annotations

import hashlib
import math
import re
import time
from contextlib import contextmanager
from datetime import date, datetime, timezone
from typing import Iterator, Optional

import pandas as pd
from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Float,
    LargeBinary,
    MetaData,
    Table,
    event,
    inspect,
    select,
    text,
    tuple_,
)
from sqlalchemy.engine import Engine

from . import config, schema

SOURCES = ("sqlite", "postgres")
CHUNK = 2_000  # rows per INSERT batch; keeps SQLite under its bound-variable limit


class WarehouseError(RuntimeError):
    """A write, or a strict read, failed. The message never includes the URL."""


# ── Names in SQL ──────────────────────────────────────────────────────────────
# Values always travel as bound parameters. Names — schema, table, column — can't
# be parameters in SQL, so the few statements that need one put it inside "..."
# with an f-string. Every such name passes through ident() first: ASCII letters,
# digits and _, starting with a letter or _, at most 63 characters (Postgres
# silently truncates longer ones, which could make two names collide). A name
# that can't hold a quote, a semicolon or a space can't change the statement.

_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,62}\Z")


def ident(name) -> str:
    """`name` unchanged if it is safe inside "..." in SQL; raises otherwise."""
    if not isinstance(name, str) or not _NAME.match(name):
        raise WarehouseError(
            f"unsafe SQL name {name!r}: use ASCII letters, digits and _, "
            "starting with a letter or _, at most 63 characters"
        )
    return name


# ── Engines ───────────────────────────────────────────────────────────────────

# Keyed by what the engine points at, not just "sqlite"/"postgres": a test or a
# notebook that changes SQLITE_PATH (or the URL) gets a fresh engine, never the
# old file's.
_ENGINES: dict[tuple, Engine] = {}


def resolve(source: Optional[str]) -> str:
    source = (source or config.DATA_SOURCE or "sqlite").lower()
    if source not in SOURCES:
        raise ValueError(f"source={source!r} — use one of {SOURCES}")
    return source


def postgres_url() -> str:
    """SUPABASE_DB_URL, or the deployed app's [connections.postgresql] url."""
    if config.SUPABASE_DB_URL:
        return config.SUPABASE_DB_URL
    try:
        import streamlit as st

        value = st.secrets["connections"]["postgresql"].get("url")
        return value.strip() if isinstance(value, str) else ""
    except Exception:
        return ""


def configured(source: Optional[str] = None) -> bool:
    """Whether `source` can be connected to at all, without trying."""
    source = resolve(source)
    if source == "sqlite":
        return config.SQLITE_PATH.is_file()
    return bool(postgres_url())


def _driver_url(url: str) -> str:
    """postgres:// and postgresql:// as Supabase prints them -> the psycopg 3 driver."""
    for prefix in ("postgresql+psycopg://", "postgresql://", "postgres://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix):]
    return url


def engine(source: Optional[str] = None) -> Engine:
    """A cached engine. Creating one does not connect, so it never fails on reach."""
    from sqlalchemy import create_engine

    source = resolve(source)
    cache_key = _target(source)
    if cache_key in _ENGINES:
        return _ENGINES[cache_key]

    if source == "sqlite":
        eng = create_engine(f"sqlite:///{config.SQLITE_PATH}")

        @event.listens_for(eng, "connect")
        def _sqlite_pragmas(dbapi_conn, _record):
            cur = dbapi_conn.cursor()
            # WAL: the app can read while the pipeline writes.
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA busy_timeout=5000")
            cur.close()
    else:
        url = postgres_url()
        if not url:
            raise WarehouseError(
                "SUPABASE_DB_URL is not set — export it in ~/.bashrc (see .env.example). "
                "Run `make doctor`."
            )
        if url.startswith("sqlite:"):
            # A second SQLite file standing in for Supabase: the sync tests use
            # one, so CI exercises push / pull / check with no Postgres server.
            eng = create_engine(url)
            _ENGINES[cache_key] = eng
            return eng
        eng = create_engine(
            _driver_url(url),
            pool_pre_ping=True,
            connect_args={"connect_timeout": 5, "application_name": "samfunnspuls"},
        )
        schema_name = ident(config.SUPABASE_DB_SCHEMA)

        @event.listens_for(eng, "connect")
        def _search_path(dbapi_conn, _record):
            cur = dbapi_conn.cursor()
            cur.execute(f'SET search_path TO "{schema_name}"')
            cur.close()
            dbapi_conn.commit()

    _ENGINES[cache_key] = eng
    return eng


def reset_engines() -> None:
    """Drop cached engines and forget outages — tests and config changes call this."""
    for eng in _ENGINES.values():
        eng.dispose()
    _ENGINES.clear()
    _DOWN_UNTIL.clear()


# ── Outage memory (soft reads only) ───────────────────────────────────────────
# An unreachable Postgres costs a full connect timeout per attempt, and a page
# reads several times per run. After one connection failure, soft reads skip
# Postgres for DOWN_FOR seconds and return empty at once. Writes and strict
# reads always try, and raise.

DOWN_FOR = 60.0
_DOWN_UNTIL: dict[tuple, float] = {}


def _target(source: str) -> tuple:
    return (source, str(config.SQLITE_PATH) if source == "sqlite" else (postgres_url(), config.SUPABASE_DB_SCHEMA))


def _is_down(source: str) -> bool:
    return time.monotonic() < _DOWN_UNTIL.get(_target(source), 0.0)


def _note_failure(source: str, exc: Exception) -> None:
    if source == "postgres" and _is_connection_error(exc):
        _DOWN_UNTIL[_target(source)] = time.monotonic() + DOWN_FOR


def _skip(source: str, strict: bool) -> bool:
    """True when a soft read should return empty without trying."""
    if not configured(source):
        if strict:
            raise WarehouseError(f"{source} is not configured")
        return True
    return not strict and _is_down(source)


@contextmanager
def _begin(source: str) -> Iterator:
    """A write transaction. Creates the SQLite file / Postgres schema if needed."""
    if source == "sqlite":
        config.SQLITE_PATH.parent.mkdir(parents=True, exist_ok=True)
    try:
        eng = engine(source)
        with eng.begin() as conn:
            if conn.dialect.name == "postgresql":
                schema_name = ident(config.SUPABASE_DB_SCHEMA)
                conn.execute(text(f'CREATE SCHEMA IF NOT EXISTS "{schema_name}"'))
                conn.execute(text(f'SET search_path TO "{schema_name}"'))
            yield conn
    except WarehouseError:
        raise
    except Exception as exc:
        if _is_connection_error(exc):
            raise WarehouseError(f"could not connect to {source}. Run `make doctor`.") from exc
        raise


def _is_connection_error(exc: Exception) -> bool:
    from sqlalchemy.exc import InterfaceError, OperationalError

    return isinstance(exc, (OperationalError, InterfaceError))


# ── Row hashing ───────────────────────────────────────────────────────────────

def _canonical(value) -> str:
    if value is None or value is pd.NA or value is pd.NaT:
        return "\x00"
    if isinstance(value, float):
        if math.isnan(value):
            return "\x00"
        return repr(float(value))
    if isinstance(value, (bytes, bytearray, memoryview)):
        return hashlib.sha1(bytes(value)).hexdigest()
    if isinstance(value, (datetime, date, pd.Timestamp)):
        return value.isoformat()
    if hasattr(value, "item"):  # numpy scalar
        return _canonical(value.item())
    return str(value)


def row_hashes(df: pd.DataFrame) -> pd.Series:
    """One sha1 per row over every column except `_row_hash`, in sorted column order.

    Sorted so a reordered frame hashes the same. Integers and integral floats
    differ ("5" vs "5.0") on purpose — a dtype change is a change worth pushing.
    """
    columns = sorted(c for c in df.columns if c != schema.ROW_HASH)
    return pd.Series(
        [
            hashlib.sha1("\x1f".join(_canonical(v) for v in row).encode()).hexdigest()
            for row in _rows(df[columns])
        ],
        index=df.index,
        dtype=object,
    )


def _plain(value):
    """One value as the drivers want it: None for missing, no numpy/pandas scalars."""
    if value is None or value is pd.NA or value is pd.NaT:
        return None
    if isinstance(value, float) and math.isnan(value):
        return None
    if isinstance(value, pd.Timestamp):
        return value.to_pydatetime()
    if hasattr(value, "item") and not isinstance(value, (bytes, str)):
        return _plain(value.item())
    return value


def _rows(df: pd.DataFrame) -> list[tuple]:
    """Rows as tuples of plain values. Built in Python, not via pandas, which
    would re-infer a column of ints and None back into floats and NaN."""
    columns = [df[c].tolist() for c in df.columns]
    return [tuple(_plain(v) for v in row) for row in zip(*columns)] if columns else []


# ── Writing (hard-fail) ───────────────────────────────────────────────────────

def _reflect(conn, name: str) -> Optional[Table]:
    if not inspect(conn).has_table(name):
        return None
    return Table(name, MetaData(), autoload_with=conn)


def _ensure_table(conn, name: str, df: pd.DataFrame, key: list[str]) -> Table:
    """The table, created from `df` if missing, with any new columns added."""
    if name in schema.FIXED:
        table = schema.FIXED[name]
        table.create(conn, checkfirst=True)
        return table

    existing = _reflect(conn, name)
    if existing is None:
        table = schema.from_frame(name, df, key)
        table.create(conn)
        return table

    have_key = [c.name for c in existing.primary_key.columns]
    if sorted(have_key) != sorted(key):
        raise WarehouseError(
            f"{name}: stored key {have_key} differs from {key}. "
            "Run with FULL=1 to rebuild the table."
        )

    # Light schema evolution: a source that gains a column gets it added. Never
    # dropped or retyped — that is what a FULL=1 rebuild is for.
    added = False
    for col in df.columns:
        if col != schema.ROW_HASH and col not in existing.columns:
            sql_type = schema.column_type(df[col]).compile(dialect=conn.dialect)
            conn.execute(text(f'ALTER TABLE "{ident(name)}" ADD COLUMN "{ident(col)}" {sql_type}'))
            added = True
    return _reflect(conn, name) if added else existing


def _insert(conn):
    if conn.dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    else:
        from sqlalchemy.dialects.sqlite import insert
    return insert


def _register(conn, name: str, key: list[str], order_by: list[str]) -> None:
    if name in schema.FIXED and name != "figures":
        return
    schema.etl_tables.create(conn, checkfirst=True)
    entry = pd.DataFrame(
        [{"name": name, "layer": schema.layer(name), "key_columns": ",".join(key), "order_by": ",".join(order_by)}]
    )
    _upsert_rows(conn, schema.etl_tables, entry, ["name"])


def _upsert_rows(conn, table: Table, df: pd.DataFrame, key: list[str]) -> int:
    """INSERT ... ON CONFLICT (key) DO UPDATE, in chunks. Returns rows sent."""
    if df.empty:
        return 0
    df = df.copy()
    if schema.ROW_HASH not in df.columns:
        df[schema.ROW_HASH] = row_hashes(df)
    columns = [c for c in df.columns if c in table.columns]
    insert = _insert(conn)
    stmt = insert(table)
    updates = {c: stmt.excluded[c] for c in columns if c not in key}
    stmt = stmt.on_conflict_do_update(index_elements=key, set_=updates) if updates else stmt.on_conflict_do_nothing()

    rows = [dict(zip(columns, row)) for row in _rows(df[columns])]
    for start in range(0, len(rows), CHUNK):
        conn.execute(stmt, rows[start : start + CHUNK])
    return len(rows)


def _delete_keys(conn, table: Table, keys: pd.DataFrame) -> int:
    if keys.empty:
        return 0
    cols = [table.c[k] for k in keys.columns]
    values = _rows(keys)
    for start in range(0, len(values), 500):
        part = values[start : start + 500]
        if len(cols) == 1:
            conn.execute(table.delete().where(cols[0].in_([v[0] for v in part])))
        else:
            conn.execute(table.delete().where(tuple_(*cols).in_(part)))
    return len(values)


def _stored_hashes(conn, table: Table, key: list[str]) -> pd.DataFrame:
    cols = [table.c[k] for k in key] + [table.c[schema.ROW_HASH]]
    result = conn.execute(select(*cols))
    return pd.DataFrame(result.fetchall(), columns=key + [schema.ROW_HASH])


def _align_keys(left: pd.DataFrame, right: pd.DataFrame, key: list[str]) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Key columns as comparable strings on both sides (Int64 vs int, etc.)."""
    left, right = left.copy(), right.copy()
    for k in key:
        left[k] = [_canonical(_plain(v)) for v in left[k].tolist()]
        right[k] = [_canonical(_plain(v)) for v in right[k].tolist()]
    return left, right


def write(
    name: str,
    df: pd.DataFrame,
    key: list[str],
    *,
    mode: str = "upsert",
    order_by: Optional[list[str]] = None,
    source: str = "sqlite",
    keep_hash: bool = False,
) -> dict[str, int]:
    """Upsert `df` into `name` on `key`; with mode="replace", also delete keys not in `df`.

    Only new and changed rows are sent — unchanged ones are detected by
    `_row_hash` and skipped — so a re-run that brings nothing new writes
    nothing. Returns {"inserted", "updated", "deleted", "unchanged"}.
    Raises on any failure; nothing is half-written (one transaction).

    keep_hash=True trusts the `_row_hash` column `df` already carries instead of
    recomputing it — for `sync`, which copies a table between the databases and
    must keep the hashes SQLite computed (see `schema`).
    """
    if mode not in ("upsert", "replace"):
        raise ValueError(f"mode={mode!r} — use 'upsert' or 'replace'")
    key = list(key)
    ident(name)
    for col in df.columns:
        ident(col)
    if df.duplicated(subset=key).any():
        dupes = df[df.duplicated(subset=key, keep=False)].head(5)
        raise WarehouseError(f"{name}: duplicate keys on {key}, e.g.\n{dupes[key].to_string(index=False)}")

    df = df.reset_index(drop=True)
    given = df[schema.ROW_HASH] if keep_hash and schema.ROW_HASH in df.columns else None
    if given is not None and given.isna().any():
        raise WarehouseError(f"{name}: keep_hash=True but some rows have no {schema.ROW_HASH}")
    df = df.drop(columns=[schema.ROW_HASH], errors="ignore")
    df[schema.ROW_HASH] = given if given is not None else row_hashes(df)

    with _begin(resolve(source)) as conn:
        table = _ensure_table(conn, name, df, key)
        stored = _stored_hashes(conn, table, key)

        incoming, stored_cmp = _align_keys(df[key + [schema.ROW_HASH]], stored, key)
        merged = incoming.merge(stored_cmp, on=key, how="left", suffixes=("", "_stored"), indicator=True)
        is_new = (merged["_merge"] == "left_only").to_numpy()
        is_changed = (~is_new) & (merged[schema.ROW_HASH] != merged[f"{schema.ROW_HASH}_stored"]).to_numpy()

        _upsert_rows(conn, table, df[is_new | is_changed], key)

        deleted = 0
        if mode == "replace" and not stored.empty:
            gone = stored_cmp.merge(incoming[key], on=key, how="left", indicator=True)["_merge"] == "left_only"
            deleted = _delete_keys(conn, table, stored.loc[gone.to_numpy(), key])

        _register(conn, name, key, list(order_by or []))

    return {
        "inserted": int(is_new.sum()),
        "updated": int(is_changed.sum()),
        "deleted": deleted,
        "unchanged": int(len(df) - is_new.sum() - is_changed.sum()),
    }


def drop(name: str, source: str = "sqlite") -> None:
    """Drop a data table and its registry entry (FULL=1 rebuilds)."""
    with _begin(resolve(source)) as conn:
        conn.execute(text(f'DROP TABLE IF EXISTS "{ident(name)}"'))
        if inspect(conn).has_table("etl_tables"):
            conn.execute(schema.etl_tables.delete().where(schema.etl_tables.c.name == name))


@contextmanager
def run_log(stage: str, target: str) -> Iterator[dict]:
    """Record a stage run in etl_runs: `running`, then `ok` or `failed`.

    Yields a dict; put a short summary under "detail" and it is saved.
    """
    started = datetime.now(timezone.utc).replace(tzinfo=None)
    with _begin("sqlite") as conn:
        schema.etl_runs.create(conn, checkfirst=True)
        run_id = conn.execute(select(schema.etl_runs.c.run_id).order_by(schema.etl_runs.c.run_id.desc()).limit(1)).scalar()
        run_id = (run_id or 0) + 1
        _upsert_rows(conn, schema.etl_runs, pd.DataFrame([{
            "run_id": run_id, "stage": stage, "target": target, "started_at": started,
            "finished_at": None, "status": "running", "detail": "",
        }]), ["run_id"])

    info: dict = {"detail": ""}
    status = "failed"
    try:
        yield info
        status = "ok"
    finally:
        with _begin("sqlite") as conn:
            _upsert_rows(conn, schema.etl_runs, pd.DataFrame([{
                "run_id": run_id, "stage": stage, "target": target, "started_at": started,
                "finished_at": datetime.now(timezone.utc).replace(tzinfo=None),
                "status": status, "detail": str(info.get("detail", ""))[:2000],
            }]), ["run_id"])


# ── Reading (soft-fail unless strict) ─────────────────────────────────────────

def _coerce(df: pd.DataFrame, table: Table) -> pd.DataFrame:
    """Same dtypes from both databases: Int64, Float64, datetimes, plain objects."""
    for col in table.columns:
        if col.name not in df.columns:
            continue
        kind = col.type
        if isinstance(kind, (DateTime, Date)):
            df[col.name] = pd.to_datetime(df[col.name], errors="coerce")
        elif isinstance(kind, Boolean):
            df[col.name] = df[col.name].astype("boolean")
        elif isinstance(kind, (BigInteger,)) or type(kind).__name__ in ("INTEGER", "BIGINT", "SMALLINT", "Integer"):
            df[col.name] = pd.to_numeric(df[col.name], errors="coerce").astype("Int64")
        elif isinstance(kind, Float) or type(kind).__name__ in ("FLOAT", "REAL", "DOUBLE_PRECISION", "DOUBLE"):
            df[col.name] = pd.to_numeric(df[col.name], errors="coerce").astype("Float64")
        elif isinstance(kind, LargeBinary) or type(kind).__name__ in ("BLOB", "BYTEA"):
            df[col.name] = df[col.name].map(lambda v: bytes(v) if v is not None else None)
    return df


def read(
    name: str,
    source: Optional[str] = None,
    *,
    columns: Optional[list[str]] = None,
    strict: bool = False,
    keep_hash: bool = False,
) -> pd.DataFrame:
    """A whole table, in its registered order. Empty on any failure unless strict."""
    source = resolve(source)
    try:
        if _skip(source, strict):
            return pd.DataFrame()
        with engine(source).connect() as conn:
            table = _reflect(conn, name)
            if table is None:
                if strict:
                    raise WarehouseError(f"{name} does not exist in {source}")
                return pd.DataFrame()
            cols = [table.c[c] for c in columns] if columns else list(table.columns)
            if not keep_hash:
                cols = [c for c in cols if c.name != schema.ROW_HASH]
            stmt = select(*cols)
            order = _order_by(conn, name)
            order = [table.c[c] for c in order if c in table.columns] or list(table.primary_key.columns)
            stmt = stmt.order_by(*order)
            result = conn.execute(stmt)
            df = pd.DataFrame(result.fetchall(), columns=list(result.keys()))
        return _coerce(df, table)
    except Exception as exc:
        _note_failure(source, exc)
        if strict:
            if isinstance(exc, WarehouseError):
                raise
            raise WarehouseError(f"reading {name} from {source} failed") from exc
        return pd.DataFrame()


def _order_by(conn, name: str) -> list[str]:
    if not inspect(conn).has_table("etl_tables"):
        return []
    row = conn.execute(
        select(schema.etl_tables.c.order_by).where(schema.etl_tables.c.name == name)
    ).scalar()
    return [c for c in (row or "").split(",") if c]


def query(sql: str, source: Optional[str] = None, params: Optional[dict] = None, *, strict: bool = False) -> pd.DataFrame:
    """Run a SELECT. Table names are unqualified in both databases."""
    source = resolve(source)
    try:
        if _skip(source, strict):
            return pd.DataFrame()
        with engine(source).connect() as conn:
            result = conn.execute(text(sql), params or {})
            return pd.DataFrame(result.fetchall(), columns=list(result.keys()))
    except Exception as exc:
        _note_failure(source, exc)
        if strict:
            if isinstance(exc, WarehouseError):
                raise
            raise WarehouseError(f"query on {source} failed") from exc
        return pd.DataFrame()


def tables(source: Optional[str] = None, *, strict: bool = False) -> list[str]:
    """Every table in the warehouse, bookkeeping included, sorted."""
    source = resolve(source)
    try:
        if _skip(source, strict):
            return []
        with engine(source).connect() as conn:
            return sorted(inspect(conn).get_table_names())
    except Exception as exc:
        _note_failure(source, exc)
        if strict:
            raise WarehouseError(f"listing tables in {source} failed") from exc
        return []


def registry(source: Optional[str] = None, *, strict: bool = False) -> pd.DataFrame:
    """etl_tables: name, layer, key_columns, order_by — one row per data table."""
    return read("etl_tables", source, strict=strict)


def ping(source: Optional[str] = None) -> bool:
    """True when a connection actually opens and answers."""
    source = resolve(source)
    try:
        if not configured(source):
            return False
        with engine(source).connect() as conn:
            conn.execute(text("select 1"))
        _DOWN_UNTIL.pop(_target(source), None)
        return True
    except Exception as exc:
        _note_failure(source, exc)
        return False
