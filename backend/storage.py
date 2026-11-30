"""Tables in, tables out — from a local folder or a Supabase Storage bucket, same calls.

    load("sales")        -> DataFrame, empty if it isn't there (any of the 3 formats)
    save("sales", df)    -> writes 02_data/tables/sales.<csv|parquet|xlsx>
    tables()             -> ["sales", ...]

    save_figure("trend", fig) / load_figure("trend") / figures()

The pipeline, the notebooks, and the app all use these same six functions. A
table is a file; you read it by name.

Reads never raise: a missing file, an unset bucket, or bad credentials all come
back empty, so the app shows an empty state instead of a stack trace. Writes do
raise — a silently skipped upload would leave a deployed app showing stale data.
"""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any, Optional

import pandas as pd

from . import config

try:
    from supabase import create_client
except Exception:
    create_client = None


# ── Streamlit niceties, optional ──────────────────────────────────────────────
# These modules are imported from notebooks and plain scripts too, where
# `st.cache_data` warns and there is no `st.secrets` to read.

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


# ── File formats ──────────────────────────────────────────────────────────────
# Reading accepts any of these, whatever a user drops in. Writing uses the one
# FILE_FORMAT names, so a pipeline produces one consistent format.

DATA_SUFFIXES = (".csv", ".parquet", ".xlsx", ".xls")


def data_suffix() -> str:
    """The extension the pipeline writes, e.g. ".csv"."""
    suffix = f".{config.FILE_FORMAT}"
    if suffix not in DATA_SUFFIXES:
        raise ValueError(
            f"FILE_FORMAT={config.FILE_FORMAT!r} is not supported. "
            f"Use one of: {', '.join(s.lstrip('.') for s in DATA_SUFFIXES)}."
        )
    return suffix


def _read_frame(handle, suffix: str, **kwargs) -> pd.DataFrame:
    if suffix == ".parquet":
        return pd.read_parquet(handle, **kwargs)
    if suffix in (".xlsx", ".xls"):
        return pd.read_excel(handle, **kwargs)
    return pd.read_csv(handle, **kwargs)


def _frame_bytes(df: pd.DataFrame, suffix: str) -> bytes:
    buffer = io.BytesIO()
    if suffix == ".parquet":
        df.to_parquet(buffer, index=False)
    elif suffix in (".xlsx", ".xls"):
        df.to_excel(buffer, index=False)
    else:
        buffer.write(df.to_csv(index=False).encode("utf-8"))
    return buffer.getvalue()


def read_file(path: Path, **kwargs) -> pd.DataFrame:
    """Read one local file, format taken from its extension."""
    with path.open("rb") as handle:
        return _read_frame(handle, path.suffix.lower(), **kwargs)


def write_frame(path: Path, df: pd.DataFrame) -> Path:
    """Write a DataFrame to an explicit path, format taken from its extension."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_frame_bytes(df, path.suffix.lower()))
    return path


def _secret(key: str) -> str:
    try:
        import streamlit as st

        value = st.secrets.get(key)
        return value.strip() if isinstance(value, str) else ""
    except Exception:
        return ""


def _connection_secret(key: str) -> str:
    """A field of [connections.supabase] in Streamlit secrets — the layout of
    https://docs.streamlit.io/develop/tutorials/databases/supabase."""
    try:
        import streamlit as st

        value = st.secrets["connections"]["supabase"].get(key)
        return value.strip() if isinstance(value, str) else ""
    except Exception:
        return ""


# ── Where the tables live ─────────────────────────────────────────────────────

def _bucket() -> str:
    return config.SUPABASE_BUCKET or _secret("SUPABASE_BUCKET")


def _prefix() -> str:
    return (config.SUPABASE_PREFIX or _secret("SUPABASE_PREFIX")).strip("/")


def remote() -> bool:
    """True when a bucket is configured, i.e. the app reads from Supabase Storage."""
    return bool(_bucket())


def describe() -> str:
    """Where tables are being read from, for status messages."""
    return _uri("").rstrip("/") if remote() else str(config.TABLES_DIR)


def _path(filename: str) -> str:
    """An object's path inside the bucket: the prefix, then the filename."""
    return "/".join(p for p in (_prefix(), filename.strip("/")) if p)


def _uri(filename: str) -> str:
    return f"supabase://{_bucket()}/{_path(filename)}"


def _credentials() -> tuple[str, str, str]:
    """(url, key, where the key came from): env/.env first, then secrets."""
    url = config.SUPABASE_URL or _connection_secret("SUPABASE_URL")
    if config.SUPABASE_KEY:
        return url, config.SUPABASE_KEY, "env/.env"
    key = _connection_secret("SUPABASE_KEY")
    return url, key, "[connections.supabase] in Streamlit secrets" if key else "none"


_STORE: Optional[Any] = None
_STORE_RESOLVED = False

# Where the key came from, and why the client could not be built — recorded
# for `diagnose()`. Only ever holds descriptions, never a credential value.
_CRED_SOURCE = "not resolved yet"
_AUTH_ERROR = ""

LIST_PAGE = 1000  # Supabase lists 100 objects by default; page explicitly
CONTENT_TYPES = {
    ".csv": "text/csv",
    ".parquet": "application/vnd.apache.parquet",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".xls": "application/vnd.ms-excel",
    ".png": "image/png",
}


def _store() -> Optional[Any]:
    """The bucket's file API, or None if unavailable. Built once, then reused."""
    global _STORE, _STORE_RESOLVED, _CRED_SOURCE, _AUTH_ERROR
    if _STORE_RESOLVED:
        return _STORE

    _STORE_RESOLVED = True
    if create_client is None:
        _CRED_SOURCE, _AUTH_ERROR = "none", "the supabase package is not installed"
        return None
    if not remote():
        _CRED_SOURCE, _AUTH_ERROR = "none", "no bucket configured — staying local"
        return None

    url, key, _CRED_SOURCE = _credentials()
    if not url or not key:
        _AUTH_ERROR = "SUPABASE_URL or SUPABASE_KEY is missing"
        print("[storage] Supabase URL or key missing; reads return empty. Run `make doctor`.")
        return None

    try:
        _STORE = create_client(url, key).storage.from_(_bucket())
        _AUTH_ERROR = ""
    except Exception:
        # The library's message is deliberately NOT passed through: it was
        # handed the credential and could quote it back. `make doctor` says
        # what to check instead.
        _AUTH_ERROR = "could not create the Supabase client"
        print("[storage] Supabase client could not be created; reads return empty. Run `make doctor`.")
        _STORE = None
    return _STORE


def _list_names(store) -> list[str]:
    """Every object name under the prefix, paging past Supabase's list limit."""
    names: list[str] = []
    offset = 0
    while True:
        page = store.list(_prefix() or None, {"limit": LIST_PAGE, "offset": offset})
        # Folders come back with id None; only real objects are tables.
        names += [item["name"] for item in page if item.get("id") and item.get("name")]
        if len(page) < LIST_PAGE:
            return names
        offset += LIST_PAGE


def ready() -> bool:
    """True when a bucket is configured *and* listing it actually works."""
    store = _store()
    if store is None:
        return False
    try:
        store.list(_prefix() or None, {"limit": 1})
        return True
    except Exception:
        return False


# ── Diagnostics ───────────────────────────────────────────────────────────────
# Deliberately generic about credentials. Nothing here reads, formats or echoes
# a credential value — not the key, not the project URL — and no message from
# the Supabase library is passed through. That way there is no leak to reason
# about: the output says what to check, and is safe to paste into an issue or
# a CI log.

def _credential_sources() -> list[str]:
    """Where the URL and key are set — presence only, never content."""
    def where(name: str) -> str:
        if getattr(config, name):
            return "set in env/.env"
        if _connection_secret(name):
            return "set in [connections.supabase] (Streamlit secrets)"
        return "NOT SET"

    return [
        f"      SUPABASE_URL:          {where('SUPABASE_URL')}",
        f"      SUPABASE_KEY:          {where('SUPABASE_KEY')}",
        "      env/.env wins over Streamlit secrets, field by field.",
    ]


def diagnose() -> list[str]:
    """Human-readable config check. Reports settings and presence, never values."""
    lines: list[str] = ["Configuration", ""]

    try:
        lines.append(f"  ✓ FILE_FORMAT={config.FILE_FORMAT} (writes {data_suffix()})")
    except ValueError as exc:
        lines.append(f"  ✗ {exc}")

    for label, folder in (("RAW_DIR", config.RAW_DIR), ("TABLES_DIR", config.TABLES_DIR)):
        mark = "✓" if folder.is_dir() else "✗"
        note = "" if folder.is_dir() else "  (missing — created on first write)"
        lines.append(f"  {mark} {label}={folder}{note}")

    lines += ["", "Supabase Storage", ""]

    if not remote():
        lines += ["  — SUPABASE_BUCKET is empty, so everything stays local.",
                  f"    The app reads {config.TABLES_DIR}."]
        if config.SUPABASE_UPLOAD:
            lines.append("  ✗ SUPABASE_UPLOAD=true with no bucket — the pipeline will raise on write.")
        return lines

    source = "env/.env" if config.SUPABASE_BUCKET else "Streamlit secrets"
    lines += [f"  ✓ bucket: {_bucket()}   (from {source})",
              f"    prefix:  {_prefix() or '(none — objects at bucket root)'}",
              f"    upload:  SUPABASE_UPLOAD={config.SUPABASE_UPLOAD}"]

    lines += ["", "  Credentials:"] + _credential_sources()

    if ready():
        lines += ["", "  ✓ connection working.",
                  f"    tables visible remotely: {', '.join(tables()) or 'none'}"]
        return lines

    lines += ["", f"  ✗ could not list the bucket ({_AUTH_ERROR or 'the request failed'}).", "",
              "    Things to check, commonest first:",
              "      • SUPABASE_URL is the project URL (https://<project>.supabase.co),",
              "        not the dashboard address",
              "      • SUPABASE_KEY is a key of this project: the publishable key for the",
              "        app, the secret key for uploads",
              "      • with the publishable key, a SELECT policy on storage.objects lets",
              "        it read this bucket (see README, Supabase Storage)",
              "      • the bucket name and prefix are spelled correctly",
              "      • in a deployed app, URL and key are saved under [connections.supabase]",
              "",
              "    Reads soft-fail, so the dashboard looks empty rather than erroring."]
    return lines


# ── Reading ───────────────────────────────────────────────────────────────────

@_cache(ttl=600, max_entries=8)
def load(name: str, **read_kwargs) -> pd.DataFrame:
    """Read one table by name, in whatever format it was saved.

    Extra keyword arguments go to the underlying pandas reader, so
    `load("records", columns=[...])` (parquet) or `usecols=[...]` (csv) avoids
    materialising columns you do not need.
    """
    filename = _find(name, DATA_SUFFIXES)
    if not filename:
        return pd.DataFrame()

    suffix = Path(filename).suffix.lower()
    return _read(filename, lambda h: _read_frame(h, suffix, **read_kwargs), pd.DataFrame())


@_cache(ttl=600, max_entries=8)
def load_figure(name: str) -> Optional[bytes]:
    """Read a saved PNG by name, for `st.image`. None if it isn't there."""
    filename = _find(name, (".png",))
    if not filename:
        return None
    return _read(filename, lambda h: h.read(), None)


def _find(name: str, suffixes: tuple[str, ...]) -> str:
    """Resolve a bare name to a real filename, whatever extension it carries.

    The configured FILE_FORMAT is tried first, so switching formats picks up the
    freshly written file rather than an older one left behind in another format.
    """
    available = set(_entries())
    preferred = data_suffix() if data_suffix() in suffixes else None
    ordered = ([preferred] if preferred else []) + [s for s in suffixes if s != preferred]

    for suffix in ordered:
        candidate = f"{name}{suffix}"
        if candidate in available:
            return candidate
    return ""


def _read(filename: str, parse, default):
    try:
        if remote():
            store = _store()
            if store is None:
                return default
            return parse(io.BytesIO(store.download(_path(filename))))

        path = config.TABLES_DIR / filename
        if not path.exists():
            return default
        with path.open("rb") as handle:
            return parse(handle)
    except Exception:
        return default


def tables() -> list[str]:
    """Names of every available table, without the extension."""
    return _stems(DATA_SUFFIXES)


def figures() -> list[str]:
    """Names of every available figure, without the extension."""
    return _stems((".png",))


def _stems(suffixes: tuple[str, ...]) -> list[str]:
    return sorted(
        {Path(name).stem for name in _entries() if Path(name).suffix.lower() in suffixes}
    )


@_cache(ttl=60, max_entries=1)
def _entries() -> list[str]:
    """Every filename where the tables live, local folder or bucket."""
    try:
        if remote():
            store = _store()
            if store is None:
                return []
            found = _list_names(store)
        else:
            if not config.TABLES_DIR.is_dir():
                return []
            found = [str(path) for path in config.TABLES_DIR.iterdir()]
    except Exception:
        return []

    return sorted(Path(str(item)).name for item in found)


# ── Writing ───────────────────────────────────────────────────────────────────

def save(name: str, df: pd.DataFrame) -> Path:
    """Write a table locally in FILE_FORMAT, and upload it when SUPABASE_UPLOAD is on."""
    suffix = data_suffix()
    path = _write(f"{name}{suffix}", _frame_bytes(df, suffix))
    print(f"[storage] {path.name}: {len(df):,} rows")
    return path


def save_figure(name: str, fig, dpi: int = 150) -> Path:
    """Write a Matplotlib figure as PNG, and upload it when SUPABASE_UPLOAD is on."""
    buffer = io.BytesIO()
    fig.savefig(buffer, format="png", dpi=dpi, bbox_inches="tight")
    path = _write(f"{name}.png", buffer.getvalue())
    print(f"[storage] {path.name}")
    return path


def _write(filename: str, payload: bytes) -> Path:
    config.TABLES_DIR.mkdir(parents=True, exist_ok=True)
    path = config.TABLES_DIR / filename
    path.write_bytes(payload)

    if config.SUPABASE_UPLOAD:
        if not _bucket():
            raise RuntimeError("SUPABASE_UPLOAD is on but SUPABASE_BUCKET is empty.")
        _upload(filename, payload)

    return path


def upload_all() -> list[str]:
    """Push every table and figure in TABLES_DIR to the bucket (`make upload`).

    For moving existing local tables into a bucket without re-running the
    pipeline. A write like any other: raises when there is no bucket or an
    upload fails.
    """
    if not _bucket():
        raise RuntimeError("SUPABASE_BUCKET is empty — nothing to upload to.")
    if not config.TABLES_DIR.is_dir():
        return []

    suffixes = DATA_SUFFIXES + (".png",)
    uploaded = []
    for path in sorted(config.TABLES_DIR.iterdir()):
        if path.is_file() and path.suffix.lower() in suffixes:
            _upload(path.name, path.read_bytes())
            uploaded.append(path.name)
    print(f"[storage] {len(uploaded)} file(s) uploaded to {describe()}")
    return uploaded


def _upload(filename: str, payload: bytes) -> None:
    """Put one file in the bucket, replacing what is there. Raises on any failure."""
    store = _store()
    if store is None:
        raise RuntimeError(
            f"Supabase Storage is unreachable for {filename} ({_AUTH_ERROR}). Run `make doctor`."
        )
    content_type = CONTENT_TYPES.get(Path(filename).suffix.lower(), "application/octet-stream")
    try:
        store.upload(
            _path(filename),
            payload,
            {"upsert": "true", "content-type": content_type, "cache-control": "60"},
        )
    except Exception as exc:
        # Chained, not swallowed: a write must fail loudly, and the server's
        # reason (e.g. a row-level security refusal) is in the traceback.
        raise RuntimeError(
            f"Upload of {filename} to {describe()} failed. A publishable key cannot "
            "upload; the pipeline needs the secret key. Run `make doctor`."
        ) from exc
    print(f"[storage] uploaded {_uri(filename)}")
