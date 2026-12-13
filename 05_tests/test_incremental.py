"""Incremental SSB ingestion and the delivery build, against a fake SSB.

No network. `FakeSSB` mimics the three wrapper calls ingestion makes
(`describe`, `fetch`, `code_list`) and the KLASS lookups, with the real table
ids, variable names and code formats (KOSTRA's `EAK` / `EKA03`, `0` / `0301`,
monthly `2025M01`, an aggregation code list). Each test gets its own SQLite
file.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd
import pytest

from backend import config, db, ingest, storage, transform

ROOT = Path(__file__).resolve().parents[1]

KOSTRA = {"EAK": "Landet", "EKA03": "Oslo", "EKA31": "Østfold", "0301": "Oslo", "3101": "Halden",
          "EKG13": "KOSTRA-gruppe 13", "0101": "Halden (-2019)"}
REGION = {"0": "Hele landet", "03": "Oslo", "31": "Østfold", "0301": "Oslo", "3101": "Halden", "0101": "Halden (-2019)"}


def years(a: int, b: int) -> dict[str, str]:
    return {str(y): str(y) for y in range(a, b + 1)}


TABLES = {
    "12292": {"KOKkommuneregion0000": KOSTRA,
              "ContentsCode": {"KOShjelptkjerne00000": "0-66", "KOShjelptkjerne60001": "67-79",
                               "KOShjelptkjerne60000": "67+", "KOShjelptkjerne80000": "80+",
                               "KOSbeboersykehje0000": "sykehjemsbeboere"},
              "Tid": years(2022, 2025)},
    "05810": {"Kjonn": {"0": "Begge kjønn", "1": "Menn", "2": "Kvinner"},
              "Alder": {"999B": "Alle", "00-06": "0-6 år", "07-15": "7-15 år", "67-79": "67-79 år"},
              "ContentsCode": {"Personer1": "Personer"}, "Tid": years(2022, 2026)},
    "14657": {"Kjonn": {"0": "Begge kjønn", "1": "Menn", "2": "Kvinner"},
              "Alder": {f"{a:03d}": f"{a} år" for a in range(0, 3)},
              "ContentsCode": {"Dode": "Døde"},
              "Tid": {f"2025M{m:02d}": f"2025M{m:02d}" for m in range(1, 7)}},
    "07902": {"Kjonn": {"1": "Menn", "2": "Kvinner"}, "AlderX": {"000": "0 år", "001": "1 år"},
              "ContentsCode": {"ForvGjenLevetid": "Forventet gjenstående levetid"}, "Tid": years(2022, 2025)},
    "06947": {"Region": REGION, "ContentsCode": {"Personer": "Personer", "EUskala60": "EU-skala 60"},
              "Tid": years(2022, 2025)},
    "13995": {"KOKkommuneregion0000": KOSTRA,
              "ContentsCode": {"KOSsosantkliente0000": "alle", "KOSantfamBU180000": "forsørger barn"},
              "Tid": years(2022, 2025)},
    "06913": {"Region": REGION,
              "ContentsCode": {c: c for c in ["Folkemengde", "Levende", "Dode", "Fodselsoverskudd",
                                              "Innflyttinger", "Utflyttinger", "Folketilvekst"]},
              "Tid": years(2024, 2026)},
    "06083": {"Region": REGION, "FamilieType": {"1": "Enslige", "2": "Par uten barn", "3": "Par med barn"},
              "ContentsCode": {"Familier": "Familier"}, "Tid": years(2022, 2025)},
}
CODE_LISTS = {"agg_TiAarigGruppering": {"F00-09": "0-9 år", "F10-19": "10-19 år", "F90+": "90 år eller eldre"}}


@dataclass
class Var:
    values: dict

    @property
    def codes(self):
        return list(self.values)


@dataclass
class Info:
    table_id: str
    variables: dict
    order: list = field(default_factory=list)
    time_variable: str = "Tid"

    @property
    def time_unit(self):
        return "monthly" if "M" in self.variables["Tid"].codes[0] else "annual"


class FakeSSB:
    def __init__(self):
        self.tables = {t: {v: dict(c) for v, c in spec.items()} for t, spec in TABLES.items()}
        self.requests: list[tuple[str, list[str]]] = []
        self.bump = 0.0  # added to every value — a "revision"

    def describe(self, table_id):
        spec = self.tables[table_id]
        return Info(table_id, {v: Var(c) for v, c in spec.items()}, order=list(spec))

    def code_list(self, name):
        values = CODE_LISTS[name]
        return pd.DataFrame({"code": list(values), "label": list(values.values())})

    def fetch(self, table_id, filters=None, contents=None, code_list=None, time=None):
        spec = dict(self.tables[table_id])
        for variable, listed in (code_list or {}).items():
            spec[variable] = CODE_LISTS[listed]
        if contents:
            spec["ContentsCode"] = {c: spec["ContentsCode"][c] for c in contents}
        spec["Tid"] = {t: t for t in time}
        self.requests.append((table_id, list(time)))

        rows = []
        for combo in itertools.product(*[list(v.items()) for v in spec.values()]):
            row = {}
            for (variable, _), (code, label) in zip(spec.items(), combo):
                row[variable], row[f"{variable}_code"] = label, code
            # A value that depends only on the observation's codes — like real
            # data, it must not change when a different set of periods is asked for.
            codes = "|".join(code for code, _ in combo)
            row["value"] = float(sum(map(ord, codes)) % 97 + 1) + self.bump
            rows.append(row)
        df = pd.DataFrame(rows)
        tid = df["Tid_code"]
        # The wrapper puts the parsed period before `value`.
        if tid.str.contains("M").any():
            df.insert(len(df.columns) - 1, "date", pd.to_datetime(tid.str.replace("M", "-") + "-01"))
        else:
            df.insert(len(df.columns) - 1, "year", tid.astype(int).astype("Int64"))
        return df


def fake_klass(monkeypatch, module):
    kommuner = pd.DataFrame({"code": ["0301", "3101"], "name": ["Oslo", "Halden"]})
    fylker = pd.DataFrame({"code": ["03", "31"], "name": ["Oslo", "Østfold"]})
    corr = pd.DataFrame({"sourceCode": ["0301", "3101"], "sourceName": ["Oslo", "Halden"],
                         "targetCode": ["03", "31"], "targetName": ["Oslo", "Østfold"]})
    monkeypatch.setattr(module.klass, "kommuner", lambda *a, **k: kommuner)
    monkeypatch.setattr(module.klass, "fylker", lambda *a, **k: fylker)
    monkeypatch.setattr(module.klass, "correspondence", lambda *a, **k: corr)


@pytest.fixture
def pipeline(monkeypatch, tmp_path):
    """Ingestion and transform wired to a fake SSB and a throwaway warehouse."""
    import importlib.util
    import sys

    monkeypatch.setattr(config, "SQLITE_PATH", tmp_path / "w.sqlite")
    monkeypatch.setattr(config, "SUPABASE_DB_URL", "")
    monkeypatch.setattr(storage, "_SOURCE", None)
    monkeypatch.delenv("FULL", raising=False)
    monkeypatch.delenv("ONLY", raising=False)
    db.reset_engines()

    sys.path.insert(0, str(ROOT / "01_ingestion"))
    spec = importlib.util.spec_from_file_location("run", ROOT / "01_ingestion" / "run.py")
    run = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(run)
    ssb_module = run._load(ROOT / "01_ingestion" / "ssb.py")

    fake = FakeSSB()
    monkeypatch.setattr(ssb_module, "_ssb", fake)
    fake_klass(monkeypatch, ssb_module)
    monkeypatch.setattr(run, "_load", lambda path: ssb_module)
    monkeypatch.setattr(run, "source_files", lambda: [ROOT / "01_ingestion" / "ssb.py"])
    yield run, fake
    db.reset_engines()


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
    assert set(transform.build_tables(transform.read_raw())) <= set(storage.tables())
    assert set(DELIVERY_COLUMNS) == set(transform.build_tables(transform.read_raw()))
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
