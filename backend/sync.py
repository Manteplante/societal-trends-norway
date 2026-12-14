"""Copy the warehouse between SQLite (master) and Supabase Postgres (replica).

    make push             SQLite -> Postgres, changed rows only
    make check-database   are the two the same? exits 1 on any difference
    make pull             Postgres -> SQLite, to rebuild the master on a new machine

**What gets copied.** Every table in SQLite's registry (`etl_tables`) plus the
fixed bookkeeping tables (`etl_*`, `figures`). Dimensions go before the facts
that point at them and the registry goes last (`schema.PUSH_ORDER`), so a
reader of the replica never sees a fact whose key is not there yet.

**Hashes travel, they are not recomputed.** Each row's `_row_hash` was computed
once, when SQLite was written. Push copies it verbatim (`db.write(...,
keep_hash=True)`), so only rows whose hash differs are sent, and
`check-database` compares `(key, _row_hash)` on both sides. A float or a
timestamp that round-trips differently through Postgres cannot fake a
difference. The flip side: a value edited by hand in Postgres, with its hash
left alone, is not detected. Nothing should write to Postgres except push.

**Never prints the URL.** Failures become `db.WarehouseError` with a generic
message (the table, the error's class), and `main()` prints only that.
`TRACE=1` re-raises with the driver's own message, which can quote the
database user or host: read it, don't paste it.
"""

from __future__ import annotations

import hashlib
import os
import sys
from dataclasses import dataclass
from typing import Optional

import pandas as pd

from . import config, db, schema

LOCAL, REMOTE = "sqlite", "postgres"
NOT_SET = "SUPABASE_DB_URL is not set — export it in ~/.bashrc, open a new terminal, then run `make doctor`."


# ── What to copy ──────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Spec:
    name: str
    key: list[str]
    order_by: list[str]


def _rank(name: str) -> tuple:
    # The registry last: once it lands, every table it names is complete.
    return (1 if name == "etl_tables" else 0, schema.PUSH_ORDER[schema.layer(name)], name)


def specs(source: str) -> list[Spec]:
    """Every table to copy out of `source`, in push order, with its key."""
    present = set(db.tables(source, strict=True))
    found: dict[str, Spec] = {}
    if "etl_tables" in present:
        for row in db.registry(source, strict=True).itertuples(index=False):
            if row.name in present:
                found[row.name] = Spec(row.name, _split(row.key_columns), _split(row.order_by))
    for name, table in schema.FIXED.items():
        if name in present and name not in found:
            found[name] = Spec(name, [c.name for c in table.primary_key.columns], [])
    return sorted(found.values(), key=lambda s: _rank(s.name))


def _split(value) -> list[str]:
    return [c for c in str(value or "").split(",") if c]


# ── push / pull ───────────────────────────────────────────────────────────────

def copy(source: str, target: str) -> dict[str, dict[str, int]]:
    """Make every table in `target` equal to `source`. Returns counts per table."""
    results = {}
    for spec in specs(source):
        try:
            df = db.read(spec.name, source, strict=True, keep_hash=True)
            counts = db.write(
                spec.name, df, spec.key, mode="replace", order_by=spec.order_by,
                source=target, keep_hash=True,
            )
        except db.WarehouseError:
            raise
        except Exception as exc:
            # The class name only: the driver's message may quote the user name.
            raise db.WarehouseError(f"copying {spec.name} failed ({type(exc).__name__})") from exc
        results[spec.name] = counts
        print(_counts_line(spec.name, counts), flush=True)
    return results


def push() -> dict[str, dict[str, int]]:
    """SQLite -> Postgres. Tables only in Postgres are reported, never dropped."""
    _require_remote()
    if not db.configured(LOCAL):
        raise db.WarehouseError(f"no SQLite warehouse at {config.SQLITE_PATH} — run `make pipeline` first")
    print(f"[push] {_label(LOCAL)} -> {_label(REMOTE)}\n")
    results = copy(LOCAL, REMOTE)
    extra = sorted(set(db.tables(REMOTE, strict=True)) - set(db.tables(LOCAL, strict=True)))
    _summary("push", results, extra, "only in Postgres (left alone — drop them by hand if unwanted)")
    return results


def pull(force: Optional[bool] = None) -> dict[str, dict[str, int]]:
    """Postgres -> SQLite. Refuses to touch a SQLite that has data, unless FORCE=1."""
    _require_remote()
    force = _env_flag("FORCE") if force is None else force
    if db.tables(LOCAL) and not force:
        raise db.WarehouseError(
            f"SQLite at {config.SQLITE_PATH} already has tables. It is the master copy, so pull "
            "will not overwrite it. Run `make pull FORCE=1` to replace it from Postgres anyway."
        )
    print(f"[pull] {_label(REMOTE)} -> {_label(LOCAL)}\n")
    results = copy(REMOTE, LOCAL)
    extra = sorted(set(db.tables(LOCAL, strict=True)) - set(db.tables(REMOTE, strict=True)))
    _summary("pull", results, extra, "only in SQLite (left alone)")
    return results


# ── check ─────────────────────────────────────────────────────────────────────

def digest(source: str, name: str, key: list[str]) -> Optional[tuple[int, str]]:
    """(row count, sha1 of the sorted `(key…, _row_hash)` pairs), or None if missing."""
    try:
        with db.engine(source).connect() as conn:
            table = db._reflect(conn, name)
            if table is None:
                return None
            stored = db._stored_hashes(conn, table, key)
    except db.WarehouseError:
        raise
    except Exception as exc:
        if db._is_connection_error(exc):
            raise db.WarehouseError(f"could not connect to {source}. Run `make doctor`.") from exc
        raise db.WarehouseError(f"reading {name} from {source} failed ({type(exc).__name__})") from exc
    stored, _ = db._align_keys(stored, stored.head(0), key)
    lines = sorted("\x1f".join(map(str, row)) for row in stored.itertuples(index=False, name=None))
    return len(lines), hashlib.sha1("\n".join(lines).encode()).hexdigest()


def check() -> pd.DataFrame:
    """One row per table: rows on each side and OK / DIFF / MISSING."""
    _require_remote()
    local = {s.name: s for s in specs(LOCAL)} if db.configured(LOCAL) else {}
    remote = {s.name: s for s in specs(REMOTE)}
    rows = []
    for name in sorted(set(local) | set(remote), key=_rank):
        spec = local.get(name) or remote[name]
        here = digest(LOCAL, name, spec.key) if name in local else None
        there = digest(REMOTE, name, spec.key) if name in remote else None
        if here is None or there is None:
            status = "MISSING in " + ("SQLite" if here is None else "Postgres")
        else:
            status = "OK" if here == there else "DIFF"
        rows.append({
            "table": name,
            "sqlite_rows": here[0] if here else None,
            "postgres_rows": there[0] if there else None,
            "status": status,
        })
    return pd.DataFrame(rows, columns=["table", "sqlite_rows", "postgres_rows", "status"]).astype(
        {"sqlite_rows": "Int64", "postgres_rows": "Int64"}
    )


# ── Output ────────────────────────────────────────────────────────────────────

def _label(source: str) -> str:
    # Never the URL: which database, and for Postgres only the schema name.
    if source == LOCAL:
        return f"SQLite {config.SQLITE_PATH.name}"
    return f"Postgres schema {config.SUPABASE_DB_SCHEMA}"


def _counts_line(name: str, c: dict[str, int]) -> str:
    return (f"  {name:<36} +{c['inserted']:>7,} new  {c['updated']:>7,} changed  "
            f"{c['deleted']:>7,} removed  {c['unchanged']:>8,} unchanged")


def _summary(verb: str, results: dict, extra: list[str], extra_note: str) -> None:
    written = sum(c["inserted"] + c["updated"] + c["deleted"] for c in results.values())
    print(f"\n[{verb}] {len(results)} tables, {written:,} rows written")
    if extra:
        print(f"[{verb}] {extra_note}: {', '.join(extra)}")


def _require_remote() -> None:
    if not db.configured(REMOTE):
        raise db.WarehouseError(NOT_SET)


def _env_flag(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in {"1", "true", "yes", "on"}


def main(argv: Optional[list[str]] = None) -> int:
    """`python -m backend.sync push|pull|check`. Exit 1 on failure or drift."""
    argv = sys.argv[1:] if argv is None else argv
    command = argv[0] if argv else ""
    if command not in ("push", "pull", "check"):
        print("usage: python -m backend.sync push|pull|check", file=sys.stderr)
        return 2
    try:
        if command == "push":
            push()
        elif command == "pull":
            pull()
        else:
            report = check()
            print(f"[check] {_label(LOCAL)} vs {_label(REMOTE)}\n")
            print(report.to_string(index=False) if not report.empty else "  no tables on either side")
            bad = report[report["status"] != "OK"]
            print(f"\n[check] {len(report) - len(bad)} OK, {len(bad)} not")
            return 1 if len(bad) else 0
    except db.WarehouseError as exc:
        if _env_flag("TRACE"):
            raise  # the full chain, driver messages included: for your terminal, not for pasting
        # Our own messages: written never to contain the URL. Not the chained
        # driver exception, which was handed the credential and could quote it.
        print(f"[{command}] failed: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"[{command}] failed: {type(exc).__name__}. Run `make doctor`.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
