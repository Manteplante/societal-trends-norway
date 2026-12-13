"""raw_* -> the star schema (dim_*, fact_*) -> the tables pages read.

    make transform

No network: everything it needs, `make ingestion` already loaded into raw_*.
Three steps, each written to the SQLite warehouse:

1. **dimensions** (`backend/model/dims.py`) — regions from KLASS, periods,
   sex, age, measures and family types from SSB's value lists. Surrogate keys
   are kept across runs; dimension rows are never deleted.
2. **facts** (`backend/model/facts.py`) — one per SSB table, keyed by those
   surrogate keys.
3. **delivery** (`backend/model/delivery.py`) — the page tables, rebuilt from
   facts joined to dimensions, with the names and columns pages read.

Every step rebuilds from the layer below and writes only rows that changed
(`db.write`), so a run that brought no new SSB data writes nothing.
"""

from __future__ import annotations

from typing import Callable, Optional

import pandas as pd

from . import db, storage
from .model import delivery, dims, facts
from .model.delivery import Star


class MissingTable(KeyError):
    """A table a builder needs has not been loaded or built yet."""


class Tables(dict):
    """{table name: frame}, raising MissingTable for a table not there."""

    def __missing__(self, name: str):
        raise MissingTable(name)


class StarTables(Tables, Star):
    pass


def read_raw() -> Tables:
    """Every raw_* table in the SQLite warehouse."""
    return Tables({name: storage.load(name, source="sqlite") for name in storage.tables("sqlite") if name.startswith("raw_")})


def _attempt(what: str, build: Callable[[], pd.DataFrame]) -> Optional[pd.DataFrame]:
    """A table, or None when something it needs is not there yet."""
    try:
        return build()
    except MissingTable as missing:
        print(f"[transform] {what}: skipped — {missing.args[0]} not there yet (make ingestion)")
        return None


def _drop_if_rekeyed(name: str, natural: list[str]) -> None:
    """Drop a stored dimension whose natural key changed shape.

    Its surrogate keys meant something else (dim_region before region history
    was keyed by code alone), so reusing them would be wrong. The facts are
    rebuilt in full on every run, so nothing else holds the old keys.
    """
    stored = db.read(name, "sqlite")
    if not stored.empty and not set(natural) <= set(stored.columns):
        print(f"[transform] {name}: natural key is now {natural}; rebuilding it with new surrogate keys")
        db.drop(name)


def build_dimensions(raw: Tables) -> dict[str, pd.DataFrame]:
    built = {}
    for name, (builder, natural) in dims.DIMENSIONS.items():
        _drop_if_rekeyed(name, natural)
        df = _attempt(name, lambda: builder(raw))
        if df is not None:
            sk = df.columns[0]
            counts = db.write(name, df, [sk], order_by=[sk])  # upsert: never delete a dimension row
            print(f"[transform] {name}: {len(df):,} rows (+{counts['inserted']} new, {counts['updated']} changed)")
            built[name] = df
    return built


def build_facts(raw: Tables, dimensions: dict[str, pd.DataFrame]) -> dict[str, pd.DataFrame]:
    built = {}
    for fact in facts.FACTS:
        df = _attempt(fact.name, lambda: facts.build(fact, raw, Tables(dimensions)))
        if df is not None:
            counts = db.write(fact.name, df, fact.keys, mode="replace", order_by=fact.keys)
            print(
                f"[transform] {fact.name}: {len(df):,} rows (+{counts['inserted']} new, "
                f"{counts['updated']} changed, {counts['deleted']} removed)"
            )
            built[fact.name] = df
    return built


def build_tables(star: Star) -> dict[str, Optional[pd.DataFrame]]:
    """{page table name: frame}. Each key is a table a page can load —
    `05_tests/test_table_names.py` reads these keys to check the pages."""
    return {
        "omsorg_bistandsbehov": _attempt("omsorg_bistandsbehov", lambda: delivery.omsorg_bistandsbehov(star)),
        "befolkning_aldersgrupper": _attempt("befolkning_aldersgrupper", lambda: delivery.befolkning_aldersgrupper(star)),
        "dode_per_maaned": _attempt("dode_per_maaned", lambda: delivery.dode_per_maaned(star)),
        "forventet_gjenstaende_levetid": _attempt("forventet_gjenstaende_levetid", lambda: delivery.forventet_gjenstaende_levetid(star)),
        "sykehjemsbeboere": _attempt("sykehjemsbeboere", lambda: delivery.sykehjemsbeboere(star)),
        "lavinntekt_eu60": _attempt("lavinntekt_eu60", lambda: delivery.lavinntekt_eu60(star)),
        "sosialhjelp_mottakere": _attempt("sosialhjelp_mottakere", lambda: delivery.sosialhjelp_mottakere(star)),
        "befolkning_endringer": _attempt("befolkning_endringer", lambda: delivery.befolkning_endringer(star)),
        "familier_familietype": _attempt("familier_familietype", lambda: delivery.familier_familietype(star)),
    }


def build_star(raw: Tables) -> StarTables:
    """Dimensions and facts, written to the warehouse and returned."""
    dimensions = build_dimensions(raw)
    return StarTables({**dimensions, **build_facts(raw, dimensions)})


def run() -> None:
    raw = read_raw()
    if not raw:
        print(f"[transform] No raw_* tables in {storage.describe('sqlite')} — run `make ingestion` first.")
        return

    print(f"[transform] {len(raw)} raw table(s) in {storage.describe('sqlite')}")
    with db.run_log("build", "star+delivery") as log:
        star = build_star(raw)
        pages = {name: df for name, df in build_tables(star).items() if df is not None}
        for name, df in pages.items():
            storage.save(name, df)
        log["detail"] = f"{sum(n.startswith('dim_') for n in star)} dims, {sum(n.startswith('fact_') for n in star)} facts, {len(pages)} page tables"


if __name__ == "__main__":
    run()
