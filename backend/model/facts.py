"""Facts — one table per SSB table, at SSB's grain, keyed by surrogate keys.

A fact row is one published number: the dimension keys that say what it is
about, and `value`. Its primary key is those keys together, so a revised SSB
figure updates its row in place.

| table                         | SSB   | dimensions                           |
|-------------------------------|-------|--------------------------------------|
| fact_home_care_needs          | 12292 | region, measure, period              |
| fact_population_by_age        | 05810 | sex, age, measure, period            |
| fact_deaths_by_month          | 14657 | sex, age, measure, period            |
| fact_life_expectancy          | 07902 | sex, age, measure, period            |
| fact_nursing_home_residents   | 12292 | region, measure, period              |
| fact_low_income               | 06947 | region, measure, period              |
| fact_social_assistance        | 13995 | region, measure, period              |
| fact_population_change        | 06913 | region, measure, period              |
| fact_families                 | 06083 | region, family type, measure, period |

Two rules, both documented here because a reader of the star would not guess:

- **Only published numbers.** SSB returns empty cells (suppressed, or not yet
  published); a fact holds no row for those. raw_* keeps them.
- **Only regions in dim_region, on the version of their period.** A row points
  at the region version valid when its period began (a 2022 figure for Rana
  at "Rana", a 2024 one at "Rana - Raane"). A period before the region's
  first known version takes that first version. Codes KLASS never had since
  dim_region's history starts — KOSTRA groups, kommuner abolished earlier —
  stay in raw_* and are not facts. Every other dimension maps an unmatched
  code to the -1 member instead.
"""

from __future__ import annotations

import bisect
from dataclasses import dataclass
from typing import Optional

import pandas as pd

from .dims import UNKNOWN

# SSB's KOSTRA tables write Landet as EAK and a fylke as EKA + its code.
KOSTRA_NATIONAL, KOSTRA_COUNTY_PREFIX = "EAK", "EKA"


@dataclass(frozen=True)
class Fact:
    name: str
    raw: str
    table_id: str
    region: Optional[str] = None  # SSB variable holding the region
    kostra: bool = False  # region codes in KOSTRA's EAK / EKA.. form
    sex: Optional[str] = None
    age: Optional[str] = None
    family_type: Optional[str] = None

    @property
    def keys(self) -> list[str]:
        named = [("region_sk", self.region), ("sex_sk", self.sex), ("age_sk", self.age),
                 ("family_type_sk", self.family_type)]
        return [sk for sk, variable in named if variable] + ["measure_sk", "period_sk"]


FACTS = [
    Fact("fact_home_care_needs", "raw_ssb_omsorg_bistandsbehov", "12292", region="KOKkommuneregion0000", kostra=True),
    Fact("fact_population_by_age", "raw_ssb_befolkning_aldersgrupper", "05810", sex="Kjonn", age="Alder"),
    Fact("fact_deaths_by_month", "raw_ssb_dode_per_maaned", "14657", sex="Kjonn", age="Alder"),
    Fact("fact_life_expectancy", "raw_ssb_forventet_levetid", "07902", sex="Kjonn", age="AlderX"),
    Fact("fact_nursing_home_residents", "raw_ssb_sykehjemsbeboere", "12292", region="KOKkommuneregion0000", kostra=True),
    Fact("fact_low_income", "raw_ssb_lavinntekt", "06947", region="Region"),
    Fact("fact_social_assistance", "raw_ssb_sosialhjelp", "13995", region="KOKkommuneregion0000", kostra=True),
    Fact("fact_population_change", "raw_ssb_befolkning_endringer", "06913", region="Region"),
    Fact("fact_families", "raw_ssb_familier", "06083", region="Region", family_type="FamilieType"),
]


def region_code(codes: pd.Series, *, kostra: bool) -> pd.Series:
    """SSB's region code -> dim_region's: EAK -> 0, EKA03 -> 03, 0301 -> 0301."""
    codes = codes.astype(str)
    if not kostra:
        return codes
    return codes.mask(codes == KOSTRA_NATIONAL, "0").str.removeprefix(KOSTRA_COUNTY_PREFIX)


def region_version(codes: pd.Series, starts: pd.Series, dim: pd.DataFrame) -> pd.Series:
    """The region_sk of each code's version valid on its period start.

    The latest version starting on or before that date (it may have ended
    since — a code still reported after KLASS retired it keeps its last name),
    else the code's earliest version; -1 for a code dim_region lacks.
    """
    versions = dim.loc[dim["region_sk"] != UNKNOWN, ["region_code", "valid_from", "region_sk"]].astype(
        {"region_code": str, "valid_from": str})
    versions = versions.sort_values(["region_code", "valid_from"])
    by_code = {code: (group["valid_from"].tolist(), group["region_sk"].tolist())
               for code, group in versions.groupby("region_code", sort=False)}

    out = []
    for code, start in zip(codes.astype(str).tolist(), pd.Series(starts).astype(str).str[:10].tolist()):
        found = by_code.get(code)
        if found is None:
            out.append(UNKNOWN)
            continue
        froms, sks = found
        position = bisect.bisect_right(froms, start) - 1
        out.append(sks[max(position, 0)])
    return pd.Series(out, dtype="Int64")


def _lookup(df: pd.DataFrame, codes: pd.Series, dim: pd.DataFrame, on: list[str], sk: str) -> pd.Series:
    """The surrogate key for each row's natural key; -1 where the dimension has none."""
    left = pd.DataFrame({col: values.astype(str).to_numpy() for col, values in zip(on, codes)})
    right = dim[on + [sk]].astype({col: str for col in on})
    found = left.merge(right, on=on, how="left")[sk]
    return pd.Series(found.to_numpy(), index=df.index).fillna(UNKNOWN).astype("Int64")


def build(fact: Fact, raw, dims: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """One fact table from its raw table and the dimensions."""
    df = raw[fact.raw]
    df = df[df["value"].notna()].reset_index(drop=True)
    out = pd.DataFrame(index=df.index)

    if fact.region:
        starts = dims["dim_period"].set_index(dims["dim_period"]["period_code"].astype(str))["period_start"]
        out["region_sk"] = region_version(
            region_code(df[f"{fact.region}_code"], kostra=fact.kostra),
            df["Tid_code"].astype(str).map(starts),
            dims["dim_region"],
        ).set_axis(df.index)
    if fact.sex:
        out["sex_sk"] = _lookup(df, [df[f"{fact.sex}_code"]], dims["dim_sex"], ["sex_code"], "sex_sk")
    if fact.age:
        scheme = pd.Series(f"{fact.table_id}:{fact.age}", index=df.index)
        out["age_sk"] = _lookup(df, [scheme, df[f"{fact.age}_code"]], dims["dim_age"], ["age_scheme", "age_code"], "age_sk")
    if fact.family_type:
        out["family_type_sk"] = _lookup(df, [df[f"{fact.family_type}_code"]], dims["dim_family_type"],
                                        ["family_type_code"], "family_type_sk")
    table = pd.Series(fact.table_id, index=df.index)
    out["measure_sk"] = _lookup(df, [table, df["ContentsCode_code"]], dims["dim_measure"],
                                ["table_id", "measure_code"], "measure_sk")
    out["period_sk"] = _lookup(df, [df["Tid_code"]], dims["dim_period"], ["period_code"], "period_sk")
    out["value"] = df["value"]

    if fact.region:  # today's regions only — see the module docstring
        out = out[out["region_sk"] != UNKNOWN]
    return out[fact.keys + ["value"]].reset_index(drop=True)
