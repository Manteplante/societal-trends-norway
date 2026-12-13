"""raw_* tables -> the delivery tables pages read.

    make transform

Reads the raw layer `make ingestion` loaded (SSB tables, SSB's value order,
today's KLASS regions), shapes one delivery table per page, and writes each to
the SQLite warehouse. No network: everything it needs is already in raw_*.

Delivery tables are rebuilt from raw on every run — cheap at this size, and
always consistent with what raw holds. Unchanged rows are not rewritten (see
`db.write`), so a run that brought no new SSB data writes nothing here either.

The shaping is what 03_notebooks/01_ssb_ingest_tables.ipynb used to do inline;
its markdown explains the why of each step (overlapping age bands, the 2024
region reform, suppressed cells).
"""

from __future__ import annotations

from typing import Callable, Optional

import pandas as pd

from . import db, storage

# The first year every region in the dashboard is today's unit (the 2024 reform).
FIRST_YEAR = 2024

REGION_COLUMNS = ["region_code", "region", "region_level", "fylke", "year"]


class MissingRaw(KeyError):
    """A raw table a builder needs has not been loaded yet."""


class Raw(dict):
    """{raw table name: frame}, raising MissingRaw for a table not loaded."""

    def __missing__(self, name: str):
        raise MissingRaw(name)


def read_raw() -> Raw:
    """Every raw_* table in the SQLite warehouse."""
    return Raw({name: storage.load(name, source="sqlite") for name in storage.tables("sqlite") if name.startswith("raw_")})


# ── SSB order and KLASS regions ───────────────────────────────────────────────

def ssb_sorted(df: pd.DataFrame, raw: Raw, table_id: str) -> pd.DataFrame:
    """Rows in SSB's published order: by each variable's value order, in the
    table's variable order. Pages read category order from row order
    (`drop_duplicates()`), so this is what keeps "Alle" first and "7-15 år"
    before "67-79 år"."""
    values = raw["raw_ssb_values"]
    values = values[values["table_id"] == table_id]
    keys = []
    out = df.copy()
    for variable in values.sort_values("variable_position")["variable"].drop_duplicates():
        column = f"{variable}_code"
        if column not in out.columns:
            continue
        order = values[values["variable"] == variable].set_index("code")["sort_order"]
        out[f"__{variable}"] = out[column].astype(str).map(order)
        keys.append(f"__{variable}")
    if keys:
        out = out.sort_values(keys, kind="mergesort", na_position="last")
    return out.drop(columns=keys).reset_index(drop=True)


class Regions:
    """Today's regions from the raw_klass_* snapshots."""

    def __init__(self, raw: Raw):
        fylker = raw["raw_klass_fylke"]
        kommuner = raw["raw_klass_kommune"]
        corr = raw["raw_klass_kommune_fylke"]
        self.county_names = dict(zip(fylker["code"], fylker["name"]))
        self.municipality_names = dict(zip(kommuner["code"], kommuner["name"]))
        self.municipality_to_county = dict(zip(corr["sourceCode"], corr["targetCode"]))
        self.municipality_to_county_name = dict(zip(corr["sourceCode"], corr["targetName"]))

    def current(self, df: pd.DataFrame, column: str, *, national_code: str, county_prefix: str = "") -> pd.DataFrame:
        """Landet, today's fylker and today's kommuner, from FIRST_YEAR; everything else dropped.

        Adds `region_code`, `region`, `region_level` and `fylke` — a kommune's
        county, so the pages can narrow 357 kommuner to one fylke.
        """
        code = df[f"{column}_code"].astype(str)
        county_code = code.str.removeprefix(county_prefix)
        is_national = code == national_code
        is_county = code.str.startswith(county_prefix) & county_code.isin(self.county_names) & ~is_national
        is_municipality = code.isin(self.municipality_names)

        out = df.assign(region_code=code, region=pd.NA, region_level=pd.NA, fylke=pd.NA).astype(
            {"region": object, "region_level": object, "fylke": object}
        )
        out.loc[is_national, ["region", "region_level"]] = ["Landet", "Landet"]
        out.loc[is_county, "region_level"] = "Fylke"
        out.loc[is_county, "region"] = county_code[is_county].map(self.county_names)
        out.loc[is_county, "fylke"] = county_code[is_county].map(self.county_names)
        out.loc[is_municipality, "region_level"] = "Kommune"
        out.loc[is_municipality, "region"] = code[is_municipality].map(self.municipality_names)
        out.loc[is_municipality, "fylke"] = code[is_municipality].map(self.municipality_to_county).map(self.county_names)
        return out[out["region_level"].notna() & (out["year"] >= FIRST_YEAR)]


def one_column_per_content(df: pd.DataFrame, names: dict) -> pd.DataFrame:
    """One column per ContentsCode, renamed by `names`.

    Pivots on code and year only and joins the region columns back afterwards:
    pivot_table drops index keys that are NaN, and Landet's `fylke` is.
    """
    values = df.pivot_table(index=["region_code", "year"], columns="ContentsCode_code", values="value")
    values = values.rename(columns=names).reset_index()
    values.columns.name = None
    return df[REGION_COLUMNS].drop_duplicates().merge(values, on=["region_code", "year"])


# ── One builder per delivery table ────────────────────────────────────────────

CARE_NEED_BANDS = {
    "KOShjelptkjerne00000": "0-66 år",
    "KOShjelptkjerne60001": "67-79 år",
    "KOShjelptkjerne60000": "67 år og over",
    "KOShjelptkjerne80000": "80 år og over",
}


def omsorg_bistandsbehov(raw: Raw) -> pd.DataFrame:
    """12292, every published year. Regions are classified but not cut at 2024:
    this page shows the whole series, and the reform gap is part of the story."""
    regions = Regions(raw)
    df = ssb_sorted(raw["raw_ssb_omsorg_bistandsbehov"], raw, "12292")
    df["aldersgruppe"] = df["ContentsCode_code"].map(CARE_NEED_BANDS)

    county_names = {f"EKA{code}": name for code, name in regions.county_names.items()}
    code = df["KOKkommuneregion0000_code"].astype(str)
    df["region_level"] = pd.Series(pd.NA, index=df.index, dtype=object)
    df.loc[code == "EAK", "region_level"] = "Landet"
    df.loc[code.isin(county_names), "region_level"] = "Fylke"
    df.loc[code.isin(regions.municipality_names), "region_level"] = "Kommune"
    df["fylke"] = code.map(county_names).fillna(code.map(regions.municipality_to_county_name))

    rank = {label: i for i, label in enumerate(CARE_NEED_BANDS.values())}
    return (
        df[df["region_level"].notna()]
        .dropna(subset=["value"])
        .sort_values(
            ["aldersgruppe", "KOKkommuneregion0000_code", "year"],
            key=lambda col: col.map(rank) if col.name == "aldersgruppe" else col,
            kind="mergesort",
        )
        .reset_index(drop=True)
    )


def befolkning_aldersgrupper(raw: Raw) -> pd.DataFrame:
    return ssb_sorted(raw["raw_ssb_befolkning_aldersgrupper"], raw, "05810")


def dode_per_maaned(raw: Raw) -> pd.DataFrame:
    return ssb_sorted(raw["raw_ssb_dode_per_maaned"], raw, "14657")


def forventet_gjenstaende_levetid(raw: Raw) -> pd.DataFrame:
    return ssb_sorted(raw["raw_ssb_forventet_levetid"], raw, "07902")


def sykehjemsbeboere(raw: Raw) -> pd.DataFrame:
    df = ssb_sorted(raw["raw_ssb_sykehjemsbeboere"], raw, "12292")
    df = Regions(raw).current(df, "KOKkommuneregion0000", national_code="EAK", county_prefix="EKA")
    return (
        df.dropna(subset=["value"])[REGION_COLUMNS + ["value"]]
        .sort_values(["region_code", "year"], kind="mergesort")
        .reset_index(drop=True)
    )


def lavinntekt_eu60(raw: Raw) -> pd.DataFrame:
    """06947. SSB publishes no count under the threshold, so it is derived as
    personer x andel — approximate, the share being rounded to one decimal."""
    df = ssb_sorted(raw["raw_ssb_lavinntekt"], raw, "06947")
    df = Regions(raw).current(df, "Region", national_code="0")
    df = one_column_per_content(df, {"Personer": "personer", "EUskala60": "andel_eu60"})
    df = df.dropna(subset=["andel_eu60"])
    df["antall_eu60"] = (df["personer"] * df["andel_eu60"] / 100).round().astype("Int64")
    return df.sort_values(["region_code", "year"], kind="mergesort").reset_index(drop=True)


GROUPS = {"KOSsosantkliente0000": "alle", "KOSantfamBU180000": "forsorger_barn"}
GROUP_LABELS = {
    "forsorger_barn": "Mottakere som forsørger barn under 18 år",
    "ovrige": "Øvrige mottakere",
}


def sosialhjelp_mottakere(raw: Raw) -> pd.DataFrame:
    """13995 as two parts that add up to the total: forsørger barn, and øvrige.
    The first is a subset of all mottakere, so stacking the two raw figures
    would count it twice. Rows are in stack order, which the page reads."""
    df = ssb_sorted(raw["raw_ssb_sosialhjelp"], raw, "13995")
    df = Regions(raw).current(df, "KOKkommuneregion0000", national_code="EAK", county_prefix="EKA")
    df = one_column_per_content(df, GROUPS)
    df["ovrige"] = df["alle"] - df["forsorger_barn"]

    rank = {group: i for i, group in enumerate(GROUP_LABELS)}
    return (
        df.melt(id_vars=REGION_COLUMNS, value_vars=list(GROUP_LABELS), var_name="gruppe_code")
        .dropna(subset=["value"])
        .assign(gruppe=lambda d: d["gruppe_code"].map(GROUP_LABELS))
        .sort_values(
            ["gruppe_code", "region_code", "year"],
            key=lambda col: col.map(rank) if col.name == "gruppe_code" else col,
            kind="mergesort",
        )
        .reset_index(drop=True)
    )


CHANGES = {
    "Folkemengde": "befolkning_1_januar",
    "Levende": "levendefodte",
    "Dode": "dode",
    "Fodselsoverskudd": "fodselsoverskudd",
    "Innflyttinger": "innflyttinger",
    "Utflyttinger": "utflyttinger",
    "Folketilvekst": "folketilvekst",
}


def befolkning_endringer(raw: Raw) -> pd.DataFrame:
    df = ssb_sorted(raw["raw_ssb_befolkning_endringer"], raw, "06913")
    df = Regions(raw).current(df, "Region", national_code="0")
    df = one_column_per_content(df, CHANGES)
    columns = REGION_COLUMNS + [c for c in CHANGES.values() if c in df.columns]
    return df[columns].sort_values(["region_code", "year"], kind="mergesort").reset_index(drop=True)


def familier_familietype(raw: Raw) -> pd.DataFrame:
    """06083. `andel` is each type's share of the region's families that year.
    Rows are in SSB's familietype order, which the page reads."""
    df = ssb_sorted(raw["raw_ssb_familier"], raw, "06083")
    df = Regions(raw).current(df, "Region", national_code="0").dropna(subset=["value"])
    df = df.rename(columns={"FamilieType": "familietype", "FamilieType_code": "familietype_code", "value": "familier"})
    df["andel"] = 100 * df["familier"] / df.groupby(["region_code", "year"])["familier"].transform("sum")
    return (
        df[REGION_COLUMNS + ["familietype_code", "familietype", "familier", "andel"]]
        .sort_values(["familietype_code", "region_code", "year"], kind="mergesort")
        .reset_index(drop=True)
    )


# ── The table list ────────────────────────────────────────────────────────────

def _build(builder: Callable[[Raw], pd.DataFrame], raw: Raw) -> Optional[pd.DataFrame]:
    """A builder's table, or None when a raw table it needs is not loaded yet."""
    try:
        return builder(raw)
    except MissingRaw as missing:
        print(f"[transform] {builder.__name__}: skipped — {missing.args[0]} not loaded (make ingestion)")
        return None


def build_tables(raw: Raw) -> dict[str, Optional[pd.DataFrame]]:
    """{delivery table name: frame}. Each key is a table a page can load —
    `05_tests/test_table_names.py` reads these keys to check the pages."""
    return {
        "omsorg_bistandsbehov": _build(omsorg_bistandsbehov, raw),
        "befolkning_aldersgrupper": _build(befolkning_aldersgrupper, raw),
        "dode_per_maaned": _build(dode_per_maaned, raw),
        "forventet_gjenstaende_levetid": _build(forventet_gjenstaende_levetid, raw),
        "sykehjemsbeboere": _build(sykehjemsbeboere, raw),
        "lavinntekt_eu60": _build(lavinntekt_eu60, raw),
        "sosialhjelp_mottakere": _build(sosialhjelp_mottakere, raw),
        "befolkning_endringer": _build(befolkning_endringer, raw),
        "familier_familietype": _build(familier_familietype, raw),
    }


def run() -> None:
    raw = read_raw()
    if not raw:
        print(f"[transform] No raw_* tables in {storage.describe('sqlite')} — run `make ingestion` first.")
        return

    print(f"[transform] {len(raw)} raw table(s) in {storage.describe('sqlite')}")
    with db.run_log("build", "delivery") as log:
        built = {name: df for name, df in build_tables(raw).items() if df is not None}
        for name, df in built.items():
            storage.save(name, df)
        log["detail"] = f"{len(built)} table(s)"


if __name__ == "__main__":
    run()
