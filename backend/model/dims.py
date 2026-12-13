"""Dimensions — who, where, when and what a fact is about.

| table            | natural key                | built from                                   |
|------------------|----------------------------|----------------------------------------------|
| dim_region       | region_code, valid_from    | raw_klass_region (KLASS, yearly + today)     |
| dim_period       | period_code                | Tid codes in raw_ssb_values                  |
| dim_sex          | sex_code                   | Kjonn in raw_ssb_values                      |
| dim_age          | age_scheme, age_code       | Alder / AlderX in raw_ssb_values             |
| dim_measure      | table_id, measure_code     | ContentsCode in raw_ssb_values               |
| dim_family_type  | family_type_code           | FamilieType in raw_ssb_values                |

**Surrogate keys** (`*_sk`) are integers, assigned the first time a natural key
is seen and never changed afterwards: a rebuild looks up the keys already in
the warehouse and only numbers what is new. Facts join on these keys, and
`make push` copies them verbatim, so SQLite and Postgres agree on every key.

Every dimension also has a `-1` member, "Ukjent", for a fact whose code has no
match — the fact still loads, and the gap is visible rather than dropped.

**dim_region keeps history** (a type 2 dimension). A region gets a new row — a
new version, with its own key — whenever its name changes, and `valid_from` /
`valid_to` say when each version applied (`valid_to` empty = still valid).
Facts point at the version valid in their period, so a 2022 figure for Rana
sits on "Rana" and a 2024 one on "Rana - Raane". `region_code` is the durable
key that ties a region's versions together; pages join through it to today's
version, so they show one current name for every year.

Labels and sort orders are SSB's own (or KLASS's, for regions), so the page
tables built from the star keep SSB's category order. Data values that pages
show stay Norwegian; names of tables and columns are English.
"""

from __future__ import annotations

import pandas as pd

from .. import db

UNKNOWN = -1
UNKNOWN_LABEL = "Ukjent"
REGION_LEVELS = ("national", "county", "municipality")
NATIONAL_CODE = "0"
NATIONAL_NAME = "Landet"


def _keyed(name: str, df: pd.DataFrame, natural: list[str], sk: str) -> pd.DataFrame:
    """`df` with its surrogate key: existing keys reused, new ones numbered on."""
    df = df.drop_duplicates(natural).reset_index(drop=True)
    existing = db.read(name, "sqlite", columns=[sk] + natural)
    if not existing.empty:
        existing = existing[existing[sk] != UNKNOWN]
        for col in natural:
            existing[col] = existing[col].astype(str)
    start = int(existing[sk].max()) + 1 if not existing.empty else 1

    for col in natural:
        df[col] = df[col].astype(str)
    df = df.merge(existing, on=natural, how="left") if not existing.empty else df.assign(**{sk: pd.NA})
    new = df[sk].isna().to_numpy()
    df.loc[new, sk] = range(start, start + int(new.sum()))
    df[sk] = df[sk].astype("Int64")
    return df[[sk] + [c for c in df.columns if c != sk]]


def _with_unknown(df: pd.DataFrame, sk: str, **values) -> pd.DataFrame:
    row = {col: None for col in df.columns} | {sk: UNKNOWN} | values
    return pd.concat([pd.DataFrame([row]).astype(df.dtypes.to_dict(), errors="ignore"), df], ignore_index=True)


def _ssb_values(raw, variable: str) -> pd.DataFrame:
    values = raw["raw_ssb_values"]
    return values[values["variable"] == variable].sort_values(["table_id", "sort_order"], kind="mergesort")


# ── The dimensions ────────────────────────────────────────────────────────────

NATIONAL_SINCE = "1900-01-01"


def _version_date(snapshot: str, valid_on: str) -> str:
    """When a snapshot's names took effect, on a 1 January boundary.

    The yearly snapshots are 1 January already. Today's ("current") counts as
    next 1 January: a version first seen there would otherwise start on the
    run's date and get a new key every day. So versions change at year
    boundaries — a mid-year rename shows from the next year on.
    """
    if snapshot == "current":
        return f"{int(str(valid_on)[:4]) + 1}-01-01"
    return str(valid_on)


def _versions(snapshots: pd.DataFrame) -> pd.DataFrame:
    """Runs of an unchanged name per (level, code) across the snapshots.

    A version starts at the first snapshot showing that name and ends
    (`valid_to`, exclusive) at the first one where the name differs or the code
    is gone. One still in today's snapshot has no end, and is current.
    """
    snapshots = snapshots.assign(on=[_version_date(s, v) for s, v in zip(snapshots["snapshot"], snapshots["valid_on"])])
    dates = sorted(snapshots["on"].unique())
    rows = []
    for (level, code), group in snapshots.groupby(["level", "code"], sort=True):
        name_on = dict(zip(group["on"], group["name"]))
        start, name = None, None
        for on in dates:
            current = name_on.get(on)
            if current != name:
                if name is not None:
                    rows.append((level, code, name, start, on))
                start, name = (on, current) if current is not None else (None, None)
        if name is not None:
            rows.append((level, code, name, start, None))
    versions = pd.DataFrame(rows, columns=["region_level", "region_code", "region_name", "valid_from", "valid_to"])
    versions["is_current"] = versions["valid_to"].isna()
    return versions


def _county_at(counties: pd.DataFrame, code: str, on: str):
    """The county's name on a date, from its versions (None if it had none then)."""
    match = counties[(counties["region_code"] == code) & (counties["valid_from"] <= on)
                     & (counties["valid_to"].isna() | (counties["valid_to"] > on))]
    return match["region_name"].iloc[0] if len(match) else None


def dim_region(raw) -> pd.DataFrame:
    """Landet, fylker and kommuner, one row per version (see the module docstring).

    A kommune's fylke is the first two digits of its code — KLASS's own rule —
    with the fylke's name as it was when the kommune version began. One
    spelling per version for every table, from KLASS rather than SSB's labels.
    """
    snapshots = raw["raw_klass_region"].astype({"code": str, "valid_on": str})
    versions = _versions(snapshots)

    counties = versions[versions["region_level"] == "county"]
    versions["county_code"] = versions["region_code"].where(
        versions["region_level"] == "county", versions["region_code"].str.slice(0, 2)
    )
    versions["county_name"] = [
        name if level == "county" else _county_at(counties, county, start)
        for level, name, county, start in zip(
            versions["region_level"], versions["region_name"], versions["county_code"], versions["valid_from"]
        )
    ]
    national = pd.DataFrame([{
        "region_code": NATIONAL_CODE, "region_name": NATIONAL_NAME, "region_level": "national",
        "county_code": None, "county_name": None, "valid_from": NATIONAL_SINCE, "valid_to": None, "is_current": True,
    }])
    order = {level: i for i, level in enumerate(REGION_LEVELS)}
    dim = (
        pd.concat([national, versions], ignore_index=True)
        .sort_values(["region_level", "region_code", "valid_from"], key=lambda c: c.map(order) if c.name == "region_level" else c)
    )[["region_code", "valid_from", "valid_to", "is_current", "region_name", "region_level", "county_code", "county_name"]]

    # Versions known from earlier builds but no longer derived (a snapshot
    # history that was cut short): kept, closed, so facts that use them join.
    known = db.read("dim_region", "sqlite")
    if not known.empty and "valid_from" in known.columns:
        known = known[known["region_sk"] != UNKNOWN].drop(columns=["region_sk"])
        key = known["region_code"].astype(str) + "|" + known["valid_from"].astype(str)
        built = set(dim["region_code"] + "|" + dim["valid_from"])
        gone = known[~key.isin(built)].assign(is_current=False)
        dim = pd.concat([dim, gone[dim.columns]], ignore_index=True)

    dim = _keyed("dim_region", dim, ["region_code", "valid_from"], "region_sk")
    dim["is_current"] = dim["is_current"].astype(bool)
    return _with_unknown(dim, "region_sk", region_code="?", valid_from=NATIONAL_SINCE,
                         region_name=UNKNOWN_LABEL, is_current=False)


def dim_period(raw) -> pd.DataFrame:
    """Every SSB period any table uses: annual "2024" or monthly "2024M01"."""
    values = _ssb_values(raw, "Tid").drop_duplicates("code")
    code = values["code"].astype(str)
    monthly = code.str.contains("M")
    year = code.str.slice(0, 4).astype(int)
    month = code.str.slice(5, 7).where(monthly).astype("Int64")
    start = pd.to_datetime(year.astype(str) + "-" + month.fillna(1).astype(int).astype(str).str.zfill(2) + "-01")
    dim = pd.DataFrame({
        "period_code": code,
        "period_label": values["label"].astype(str),
        "granularity": monthly.map({True: "month", False: "year"}),
        "year": year.astype("Int64"),
        "month": month,
        "period_start": start,
    }).sort_values("period_code", kind="mergesort")
    dim = _keyed("dim_period", dim, ["period_code"], "period_sk")
    return _with_unknown(dim, "period_sk", period_code="?", period_label=UNKNOWN_LABEL)


def dim_sex(raw) -> pd.DataFrame:
    """SSB's Kjonn: 0 Begge kjønn (the total), 1 Menn, 2 Kvinner. Codes 1 and 2
    are KLASS classification 2's."""
    values = _ssb_values(raw, "Kjonn").drop_duplicates("code")
    dim = pd.DataFrame({"sex_code": values["code"], "sex_label": values["label"], "sort_order": values["sort_order"]})
    dim = _keyed("dim_sex", dim, ["sex_code"], "sex_sk")
    return _with_unknown(dim, "sex_sk", sex_code="?", sex_label=UNKNOWN_LABEL, sort_order=999)


def dim_age(raw) -> pd.DataFrame:
    """Age groups. Tables slice age differently — bands in 05810, an SSB
    aggregation in 14657, single years in 07902 — so a group is identified by
    its scheme (table:variable) and code."""
    values = pd.concat([_ssb_values(raw, "Alder"), _ssb_values(raw, "AlderX")])
    dim = pd.DataFrame({
        "age_scheme": values["table_id"] + ":" + values["variable"],
        "age_code": values["code"],
        "age_label": values["label"],
        "sort_order": values["sort_order"],
    })
    dim = _keyed("dim_age", dim, ["age_scheme", "age_code"], "age_sk")
    return _with_unknown(dim, "age_sk", age_scheme="?", age_code="?", age_label=UNKNOWN_LABEL, sort_order=999)


def dim_measure(raw) -> pd.DataFrame:
    """What was counted: SSB's ContentsCode, per table (codes are table-specific)."""
    values = _ssb_values(raw, "ContentsCode")
    dim = pd.DataFrame({
        "table_id": values["table_id"],
        "measure_code": values["code"],
        "measure_label": values["label"],
        "sort_order": values["sort_order"],
    })
    dim = _keyed("dim_measure", dim, ["table_id", "measure_code"], "measure_sk")
    return _with_unknown(dim, "measure_sk", table_id="?", measure_code="?", measure_label=UNKNOWN_LABEL, sort_order=999)


def dim_family_type(raw) -> pd.DataFrame:
    values = _ssb_values(raw, "FamilieType").drop_duplicates("code")
    dim = pd.DataFrame({
        "family_type_code": values["code"],
        "family_type_label": values["label"],
        "sort_order": values["sort_order"],
    })
    dim = _keyed("dim_family_type", dim, ["family_type_code"], "family_type_sk")
    return _with_unknown(dim, "family_type_sk", family_type_code="?", family_type_label=UNKNOWN_LABEL, sort_order=999)


# Name -> (builder, natural key). The order is the build order.
DIMENSIONS = {
    "dim_region": (dim_region, ["region_code", "valid_from"]),
    "dim_period": (dim_period, ["period_code"]),
    "dim_sex": (dim_sex, ["sex_code"]),
    "dim_age": (dim_age, ["age_scheme", "age_code"]),
    "dim_measure": (dim_measure, ["table_id", "measure_code"]),
    "dim_family_type": (dim_family_type, ["family_type_code"]),
}
