"""Incremental SSB ingestion and the page tables, against the fake SSB in conftest.py."""

from __future__ import annotations

from backend import ingest, storage, transform


def periods_requested(fake, table_id):
    return [p for t, ps in fake.requests if t == table_id for p in ps]


def test_first_run_loads_everything_then_only_the_window(pipeline):
    run, fake = pipeline
    run.run()
    assert periods_requested(fake, "05810") == ["2022", "2023", "2024", "2025", "2026"]
    assert periods_requested(fake, "06913") == ["2024", "2025", "2026"]  # since FIRST_YEAR
    rows = len(storage.load("raw_ssb_befolkning_aldersgrupper"))

    fake.requests.clear()
    run.run()
    assert periods_requested(fake, "05810") == ["2025", "2026"], "annual window is 2"
    assert periods_requested(fake, "14657") == ["2025M04", "2025M05", "2025M06"], "monthly window is 3"
    assert len(storage.load("raw_ssb_befolkning_aldersgrupper")) == rows, "upsert must not duplicate"


def test_a_new_period_and_a_revision_both_land(pipeline):
    run, fake = pipeline
    run.run()
    raw = storage.load("raw_ssb_befolkning_aldersgrupper")
    before = raw.loc[raw["Tid_code"] == "2026", "value"].sum()

    fake.tables["05810"]["Tid"]["2027"] = "2027"
    fake.bump = 0.5
    fake.requests.clear()
    run.run()

    assert periods_requested(fake, "05810") == ["2025", "2026", "2027"]
    raw = storage.load("raw_ssb_befolkning_aldersgrupper")
    assert "2027" in set(raw["Tid_code"])
    assert raw.loc[raw["Tid_code"] == "2026", "value"].sum() > before, "revised values overwrite"
    marks = ingest.status().set_index("source")
    assert marks.loc["ssb_befolkning_aldersgrupper", "last_period"] == "2027"


def test_full_refresh_ignores_watermarks(pipeline, monkeypatch):
    run, fake = pipeline
    run.run()
    fake.requests.clear()
    monkeypatch.setenv("FULL", "1")
    run.run()
    assert periods_requested(fake, "05810") == ["2022", "2023", "2024", "2025", "2026"]


def test_only_limits_the_sources(pipeline, monkeypatch):
    run, fake = pipeline
    monkeypatch.setenv("ONLY", "06913")
    run.run()
    assert {t for t, _ in fake.requests} == {"06913"}


def test_periods_to_fetch():
    periods = ["2020", "2021", "2022", "2023"]
    assert ingest.periods_to_fetch(periods, None, 2) == periods
    assert ingest.periods_to_fetch(periods, None, 2, since="2022") == ["2022", "2023"]
    assert ingest.periods_to_fetch(periods, "2021", 2) == ["2020", "2021", "2022", "2023"]
    assert ingest.periods_to_fetch(periods, "2023", 2) == ["2022", "2023"]
    assert ingest.periods_to_fetch(periods, "2023", 1) == ["2023"]
    assert ingest.periods_to_fetch(periods, "1999", 2) == periods, "unknown watermark -> everything"


# ── The delivery build ────────────────────────────────────────────────────────

# The exact headers of the tables the SSB notebook built (02_data/tables/*.csv
# before the warehouse), in order. Pages read these columns.
DELIVERY_COLUMNS = {
    "befolkning_endringer": "region_code,region,region_level,fylke,year,befolkning_1_januar,levendefodte,dode,fodselsoverskudd,innflyttinger,utflyttinger,folketilvekst",
    "familier_familietype": "region_code,region,region_level,fylke,year,familietype_code,familietype,familier,andel",
    "lavinntekt_eu60": "region_code,region,region_level,fylke,year,andel_eu60,personer,antall_eu60",
    "sosialhjelp_mottakere": "region_code,region,region_level,fylke,year,gruppe_code,value,gruppe",
    "sykehjemsbeboere": "region_code,region,region_level,fylke,year,value",
    "omsorg_bistandsbehov": "KOKkommuneregion0000,KOKkommuneregion0000_code,ContentsCode,ContentsCode_code,Tid,Tid_code,year,value,aldersgruppe,region_level,fylke",
    "befolkning_aldersgrupper": "Kjonn,Kjonn_code,Alder,Alder_code,ContentsCode,ContentsCode_code,Tid,Tid_code,year,value",
    "dode_per_maaned": "Kjonn,Kjonn_code,Alder,Alder_code,ContentsCode,ContentsCode_code,Tid,Tid_code,date,value",
    "forventet_gjenstaende_levetid": "Kjonn,Kjonn_code,AlderX,AlderX_code,ContentsCode,ContentsCode_code,Tid,Tid_code,year,value",
}


def test_transform_builds_every_delivery_table(pipeline):
    run, _ = pipeline
    run.run()
    transform.run()
    built = set(transform.build_tables(transform.StarTables()))  # just the keys: an empty star builds nothing
    assert built == set(DELIVERY_COLUMNS) and built <= set(storage.tables())
    for name, columns in DELIVERY_COLUMNS.items():
        assert list(storage.load(name).columns) == columns.split(","), name


def test_regions_are_todays_and_from_2024(pipeline):
    run, _ = pipeline
    run.run()
    transform.run()
    sykehjem = storage.load("sykehjemsbeboere")
    assert set(sykehjem["region"]) == {"Landet", "Oslo", "Østfold", "Halden"}, "KOSTRA groups and old codes dropped"
    assert sykehjem["year"].min() == 2024
    halden = sykehjem[sykehjem["region"] == "Halden"]
    assert set(halden["fylke"]) == {"Østfold"} and set(halden["region_level"]) == {"Kommune"}


def test_rows_keep_ssb_order(pipeline):
    """Pages take category order from row order — "Alle" first, then SSB's bands."""
    run, _ = pipeline
    run.run()
    transform.run()
    alder = list(storage.load("befolkning_aldersgrupper")["Alder"].drop_duplicates())
    assert alder == ["Alle", "0-6 år", "7-15 år", "67-79 år"]
    bands = list(storage.load("dode_per_maaned")["Alder"].drop_duplicates())
    assert bands == ["0-9 år", "10-19 år", "90 år eller eldre"]
    grupper = list(storage.load("sosialhjelp_mottakere")["gruppe"].drop_duplicates())
    assert grupper == ["Mottakere som forsørger barn under 18 år", "Øvrige mottakere"]


def test_a_rerun_with_nothing_new_rewrites_nothing(pipeline, capsys):
    run, _ = pipeline
    run.run()
    transform.run()
    capsys.readouterr()
    run.run()
    transform.run()
    out = capsys.readouterr().out
    assert "+0 new, 0 changed, 0 removed" in out
    assert all("(+0 new, 0 changed, 0 removed)" in line for line in out.splitlines() if line.startswith("[storage]"))
