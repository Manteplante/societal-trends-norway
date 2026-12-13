"""The page tables, built from the star: facts joined to their dimensions.

Each builder returns exactly the table its page has always read — same name,
same columns, same row order — so no page changes. Column names and values
here are the pages' (Norwegian); the star underneath is English.

Rows are ordered by the dimensions' `sort_order`, which is SSB's own order:
several pages take their category order from row order (`drop_duplicates()`).

The why of each step (overlapping age bands, the 2024 reform, suppressed
cells) is in 03_notebooks/01_ssb_ingest_tables.ipynb.
"""

from __future__ import annotations

import pandas as pd

from .facts import KOSTRA_COUNTY_PREFIX, KOSTRA_NATIONAL

# The first year every region in the dashboard is today's unit (the 2024 reform).
FIRST_YEAR = 2024

REGION_COLUMNS = ["region_code", "region", "region_level", "fylke", "year"]
REGION_LEVEL_LABEL = {"national": "Landet", "county": "Fylke", "municipality": "Kommune"}


class Star(dict):
    """{table name: frame} for the dims and facts a build has in hand."""

    def observations(self, fact: str) -> pd.DataFrame:
        """A fact with every one of its dimensions joined on."""
        df = self[fact]
        joins = {
            "region_sk": "dim_region", "sex_sk": "dim_sex", "age_sk": "dim_age",
            "family_type_sk": "dim_family_type", "measure_sk": "dim_measure", "period_sk": "dim_period",
        }
        for sk, dim in joins.items():
            if sk not in df.columns:
                continue
            # Each dimension has its own sort_order: name it after the dimension.
            other = self[dim].rename(columns={"sort_order": f"{dim.removeprefix('dim_')}_sort"})
            clash = (set(other.columns) & set(df.columns)) - {sk}
            if clash:
                raise ValueError(f"{fact}: joining {dim} would overwrite {sorted(clash)}")
            if dim == "dim_region":
                other = _as_today(other)
            df = df.merge(other, on=sk, how="left")
        return df


TODAY = ["region_name", "region_level", "county_code", "county_name"]


def _as_today(region: pd.DataFrame) -> pd.DataFrame:
    """dim_region with each version labelled as its region is today.

    Facts point at the version valid in their period; a page shows one name
    per region across all years. So the version's own name moves to
    `region_name_then`, the region's current name/level/county replace it, and
    `is_current` says whether the region exists today at all (a version of a
    region still in KLASS is "current" here even if it was renamed since).
    """
    region = region.astype({"region_code": str})
    today = region[region["is_current"].astype(bool)].drop_duplicates("region_code").set_index("region_code")[TODAY]
    out = region.rename(columns={"region_name": "region_name_then"})
    code = out["region_code"].astype(str)
    for col in TODAY:
        then = out["region_name_then"] if col == "region_name" else out[col]
        out[col] = code.map(today[col]).where(code.isin(today.index), then)
    out["is_current"] = code.isin(today.index)
    return out


def _kostra(level: pd.Series, code: pd.Series) -> pd.Series:
    """dim_region's code back in KOSTRA's form, as the KOSTRA pages always had it."""
    return code.mask(level == "national", KOSTRA_NATIONAL).mask(level == "county", KOSTRA_COUNTY_PREFIX + code)


def _regional(star: Star, fact: str, *, kostra: bool = False, since: int | None = FIRST_YEAR) -> pd.DataFrame:
    """A regional fact as region columns + year + measure_code + value, today's regions only."""
    obs = star.observations(fact)
    obs = obs[obs["is_current"].astype(bool)]
    if since is not None:
        obs = obs[obs["year"] >= since]
    code = obs["region_code"].astype(str)
    return pd.DataFrame({
        "region_code": _kostra(obs["region_level"], code) if kostra else code,
        "region": obs["region_name"],
        "region_level": obs["region_level"].map(REGION_LEVEL_LABEL),
        "fylke": obs["county_name"],
        "year": obs["year"],
        "measure_code": obs["measure_code"],
        "measure_label": obs["measure_label"],
        "period_code": obs["period_code"],
        "period_label": obs["period_label"],
        "value": obs["value"],
    }).reset_index(drop=True)


def _wide(df: pd.DataFrame, names: dict) -> pd.DataFrame:
    """One column per measure, renamed by `names` (columns in measure-code order).

    Pivots on code and year only and joins the region columns back afterwards:
    pivot_table drops index keys that are NaN, and Landet's `fylke` is.
    """
    values = df.pivot_table(index=["region_code", "year"], columns="measure_code", values="value")
    values = values.rename(columns=names).reset_index()
    values.columns.name = None
    return df[REGION_COLUMNS].drop_duplicates().merge(values, on=["region_code", "year"])


def _national(star: Star, fact: str, age: str, period: str = "year") -> pd.DataFrame:
    """A sex x age fact in SSB's long shape: label and code per variable, SSB order."""
    obs = star.observations(fact)
    obs = obs.sort_values(
        ["sex_sort", "age_sort", "measure_sort", "period_code"], kind="mergesort"
    )
    return pd.DataFrame({
        "Kjonn": obs["sex_label"], "Kjonn_code": obs["sex_code"],
        age: obs["age_label"], f"{age}_code": obs["age_code"],
        "ContentsCode": obs["measure_label"], "ContentsCode_code": obs["measure_code"],
        "Tid": obs["period_label"], "Tid_code": obs["period_code"],
        period: obs["period_start"] if period == "date" else obs["year"],
        "value": obs["value"],
    }).reset_index(drop=True)


# ── One builder per page table ────────────────────────────────────────────────

CARE_NEED_BANDS = {
    "KOShjelptkjerne00000": "0-66 år",
    "KOShjelptkjerne60001": "67-79 år",
    "KOShjelptkjerne60000": "67 år og over",
    "KOShjelptkjerne80000": "80 år og over",
}


def omsorg_bistandsbehov(star: Star) -> pd.DataFrame:
    """12292, every published year — the reform gap is part of this page's story."""
    df = _regional(star, "fact_home_care_needs", kostra=True, since=None)
    df["aldersgruppe"] = df["measure_code"].map(CARE_NEED_BANDS)
    rank = {label: i for i, label in enumerate(CARE_NEED_BANDS.values())}
    df = df.sort_values(
        ["aldersgruppe", "region_code", "year"],
        key=lambda col: col.map(rank) if col.name == "aldersgruppe" else col,
        kind="mergesort",
    )
    return pd.DataFrame({
        "KOKkommuneregion0000": df["region"], "KOKkommuneregion0000_code": df["region_code"],
        "ContentsCode": df["measure_label"], "ContentsCode_code": df["measure_code"],
        "Tid": df["period_label"], "Tid_code": df["period_code"],
        "year": df["year"], "value": df["value"],
        "aldersgruppe": df["aldersgruppe"], "region_level": df["region_level"], "fylke": df["fylke"],
    }).reset_index(drop=True)


def befolkning_aldersgrupper(star: Star) -> pd.DataFrame:
    return _national(star, "fact_population_by_age", "Alder")


def dode_per_maaned(star: Star) -> pd.DataFrame:
    return _national(star, "fact_deaths_by_month", "Alder", period="date")


def forventet_gjenstaende_levetid(star: Star) -> pd.DataFrame:
    return _national(star, "fact_life_expectancy", "AlderX")


def sykehjemsbeboere(star: Star) -> pd.DataFrame:
    df = _regional(star, "fact_nursing_home_residents", kostra=True)
    return df[REGION_COLUMNS + ["value"]].sort_values(["region_code", "year"], kind="mergesort").reset_index(drop=True)


def lavinntekt_eu60(star: Star) -> pd.DataFrame:
    """SSB publishes no count under the threshold, so it is derived as
    personer x andel — approximate, the share being rounded to one decimal."""
    df = _wide(_regional(star, "fact_low_income"), {"Personer": "personer", "EUskala60": "andel_eu60"})
    df = df.dropna(subset=["andel_eu60"])
    df["antall_eu60"] = (df["personer"] * df["andel_eu60"] / 100).round().astype("Int64")
    return df.sort_values(["region_code", "year"], kind="mergesort").reset_index(drop=True)


GROUPS = {"KOSsosantkliente0000": "alle", "KOSantfamBU180000": "forsorger_barn"}
GROUP_LABELS = {
    "forsorger_barn": "Mottakere som forsørger barn under 18 år",
    "ovrige": "Øvrige mottakere",
}


def sosialhjelp_mottakere(star: Star) -> pd.DataFrame:
    """Two parts that add up to the total: forsørger barn, and øvrige (alle
    minus forsørger barn). Rows in stack order, which the page reads."""
    df = _wide(_regional(star, "fact_social_assistance", kostra=True), GROUPS)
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


def befolkning_endringer(star: Star) -> pd.DataFrame:
    df = _wide(_regional(star, "fact_population_change"), CHANGES)
    columns = REGION_COLUMNS + [c for c in CHANGES.values() if c in df.columns]
    return df[columns].sort_values(["region_code", "year"], kind="mergesort").reset_index(drop=True)


def familier_familietype(star: Star) -> pd.DataFrame:
    """`andel` is each type's share of the region's families that year."""
    obs = star.observations("fact_families")
    obs = obs[obs["is_current"].astype(bool) & (obs["year"] >= FIRST_YEAR)]
    df = pd.DataFrame({
        "region_code": obs["region_code"].astype(str),
        "region": obs["region_name"],
        "region_level": obs["region_level"].map(REGION_LEVEL_LABEL),
        "fylke": obs["county_name"],
        "year": obs["year"],
        "familietype_code": obs["family_type_code"],
        "familietype": obs["family_type_label"],
        "familier": obs["value"],
    })
    df["andel"] = 100 * df["familier"] / df.groupby(["region_code", "year"])["familier"].transform("sum")
    return df.sort_values(["familietype_code", "region_code", "year"], kind="mergesort").reset_index(drop=True)
