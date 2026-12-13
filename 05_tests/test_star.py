"""The star schema's guarantees, against the fake SSB in conftest.py.

- surrogate keys never change once given, and new members are numbered on;
- every fact key exists in its dimension; every dimension has its -1 member;
- a region that leaves KLASS keeps its key, marked not current, and drops out
  of the page tables;
- a renamed region gets a new version: facts point at the version of their
  period, pages show today's name for every year, and the keys hold still
  between runs;
- the star answers plain SQL joins the same way the page tables do.
"""

from __future__ import annotations

import pandas as pd

from backend import storage, transform
from backend.model import dims, facts

DIMENSION_OF = {
    "region_sk": "dim_region", "sex_sk": "dim_sex", "age_sk": "dim_age",
    "family_type_sk": "dim_family_type", "measure_sk": "dim_measure", "period_sk": "dim_period",
}


def build(pipeline):
    run, fake = pipeline
    run.run()
    transform.run()
    return fake


def keys(dim: str) -> dict:
    """{natural key joined by "|": surrogate key}, e.g. dim_region "3101|2015-01-01"."""
    df = storage.load(dim)
    natural = dims.DIMENSIONS[dim][1]
    return dict(zip(df[natural].astype(str).agg("|".join, axis=1), df[df.columns[0]]))


def versions(code: str) -> pd.DataFrame:
    region = storage.load("dim_region")
    return region[region["region_code"].astype(str) == code].sort_values("valid_from").reset_index(drop=True)


def rerun(pipeline):
    run, _ = pipeline
    run.run()
    transform.run()


def test_every_dimension_and_fact_is_built(pipeline):
    build(pipeline)
    tables = set(storage.tables())
    assert set(dims.DIMENSIONS) <= tables
    assert {f.name for f in facts.FACTS} <= tables


def test_every_dimension_has_its_unknown_member(pipeline):
    build(pipeline)
    for dim in dims.DIMENSIONS:
        df = storage.load(dim)
        assert dims.UNKNOWN in set(df[df.columns[0]]), dim


def test_every_fact_key_exists_in_its_dimension(pipeline):
    build(pipeline)
    for fact in facts.FACTS:
        df = storage.load(fact.name)
        assert not df.empty, fact.name
        for sk in fact.keys:
            known = set(storage.load(DIMENSION_OF[sk])[sk])
            orphans = set(df[sk]) - known
            assert not orphans, f"{fact.name}.{sk}: {sorted(orphans)[:5]} not in {DIMENSION_OF[sk]}"


def test_facts_hold_only_known_regions(pipeline):
    """KOSTRA groups and codes KLASS never had stay in raw_*, not in the facts."""
    build(pipeline)
    region = storage.load("dim_region").set_index("region_sk")
    for fact in facts.FACTS:
        if "region_sk" in fact.keys:
            codes = set(region.loc[storage.load(fact.name)["region_sk"].unique(), "region_code"])
            assert codes <= {"0", "03", "31", "0301", "3101"}, fact.name


def test_surrogate_keys_never_change(pipeline):
    fake = build(pipeline)
    before = {dim: keys(dim) for dim in dims.DIMENSIONS}

    # A new kommune and a new period appear; everything else is rebuilt.
    fake.kommuner = pd.concat([fake.kommuner, pd.DataFrame({"code": ["0302"], "name": ["Nykommune"]})])
    fake.tables["05810"]["Tid"]["2027"] = "2027"
    rerun(pipeline)

    for dim, old in before.items():
        new = keys(dim)
        assert {k: new[k] for k in old} == old, f"{dim}: a surrogate key changed"
    assert versions("0302")["region_sk"].tolist() == [max(before["dim_region"].values()) + 1], \
        "new members are numbered on"
    assert "2027" in keys("dim_period")


def test_a_region_leaving_klass_keeps_its_key(pipeline):
    fake = build(pipeline)
    halden = versions("3101")
    assert len(halden) == 1 and bool(halden.loc[0, "is_current"])

    fake.kommuner = fake.kommuner[fake.kommuner["code"] != "3101"]
    rerun(pipeline)

    after = versions("3101")
    assert after["region_sk"].tolist() == halden["region_sk"].tolist()
    assert not bool(after.loc[0, "is_current"])
    assert pd.notna(after.loc[0, "valid_to"]), "its version is closed"
    assert "Halden" not in set(storage.load("befolkning_endringer")["region"]), "pages show today's regions only"


def test_a_renamed_region_gets_a_new_version(pipeline):
    """Facts point at the name of their period; pages show today's for all years."""
    run, fake = pipeline
    fake.renames = [("2025-01-01", "3101", "Halden - Nytt")]
    build(pipeline)

    halden = versions("3101")
    assert halden["region_name"].tolist() == ["Halden", "Halden - Nytt"]
    assert halden["valid_from"].astype(str).tolist() == ["2015-01-01", "2025-01-01"]
    assert halden["valid_to"].astype(str).tolist()[0] == "2025-01-01"
    assert halden["is_current"].astype(bool).tolist() == [False, True]

    named = storage.sql("""
        select p.year, r.region_name
        from fact_population_change f
        join dim_region r on r.region_sk = f.region_sk
        join dim_period p on p.period_sk = f.period_sk
        where r.region_code = '3101'
        group by p.year, r.region_name order by p.year
    """)
    assert dict(zip(named["year"], named["region_name"])) == {2024: "Halden", 2025: "Halden - Nytt", 2026: "Halden - Nytt"}

    page = storage.load("befolkning_endringer")
    assert set(page.loc[page["region_code"] == "3101", "region"]) == {"Halden - Nytt"}
    assert set(page.loc[page["region_code"] == "3101", "year"]) == {2024, 2025, 2026}

    before = keys("dim_region")
    rerun(pipeline)
    assert keys("dim_region") == before, "a rerun gives no region new keys"


def test_a_rename_seen_only_today_starts_next_year(pipeline):
    """Today's snapshot counts as next 1 January, so its key holds between runs."""
    run, fake = pipeline
    build(pipeline)
    today = pd.Timestamp.today()
    fake.renames = [(today.strftime("%Y-%m-%d"), "0301", "Oslo - Ny")]
    rerun(pipeline)

    oslo = versions("0301")
    assert oslo["region_name"].tolist() == ["Oslo", "Oslo - Ny"]
    assert str(oslo.loc[1, "valid_from"]) == f"{today.year + 1}-01-01"
    before = keys("dim_region")
    rerun(pipeline)
    assert keys("dim_region") == before


def test_kostra_codes_map_onto_dim_region():
    codes = pd.Series(["EAK", "EKA03", "0301", "EKG13"])
    assert list(facts.region_code(codes, kostra=True)) == ["0", "03", "0301", "EKG13"], "a KOSTRA group stays unmatched"
    assert list(facts.region_code(pd.Series(["0", "03"]), kostra=False)) == ["0", "03"]


def test_the_star_answers_sql_joins(pipeline):
    """What a notebook does with the star: join facts to dimensions in SQL."""
    build(pipeline)
    joined = storage.sql("""
        select r.region_name, p.year, f.value
        from fact_population_change f
        join dim_region r on r.region_sk = f.region_sk
        join dim_period p on p.period_sk = f.period_sk
        join dim_measure m on m.measure_sk = f.measure_sk
        where m.measure_code = 'Folkemengde' and r.is_current and p.year >= 2024
        order by r.region_code, p.year
    """)
    page = storage.load("befolkning_endringer").dropna(subset=["befolkning_1_januar"])
    assert len(joined) == len(page)
    assert sorted(joined["value"].astype(float)) == sorted(page["befolkning_1_januar"].astype(float))
