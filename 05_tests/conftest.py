"""A fake SSB and a throwaway warehouse, shared by the pipeline tests.

No network. `FakeSSB` mimics the three wrapper calls ingestion makes
(`describe`, `fetch`, `code_list`) and the KLASS lookups, with the real table
ids, variable names and code formats (KOSTRA's `EAK` / `EKA03`, `0` / `0301`,
monthly `2025M01`, an aggregation code list). The `pipeline` fixture wires
01_ingestion/ to it and gives each test its own SQLite file.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd
import pytest

from backend import config, db, storage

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
        self.kommuner = pd.DataFrame({"code": ["0301", "3101"], "name": ["Oslo", "Halden"]})
        self.fylker = pd.DataFrame({"code": ["03", "31"], "name": ["Oslo", "Østfold"]})
        # (from date, code, new name): KLASS answers the new name on and after
        # that date — a region renamed, for the history in dim_region.
        self.renames: list[tuple[str, str, str]] = []

    def regions_on(self, frame: pd.DataFrame, on: str) -> pd.DataFrame:
        frame = frame.copy()
        for since, code, name in self.renames:
            if str(on) >= since:
                frame.loc[frame["code"] == code, "name"] = name
        return frame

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


def fake_klass(monkeypatch, module, fake):
    """KLASS answers from `fake.kommuner` / `fake.fylker` (with `fake.renames`
    applied by date), so a test can change them between runs."""
    monkeypatch.setattr(module.klass, "kommuner", lambda on, *a, **k: fake.regions_on(fake.kommuner, on))
    monkeypatch.setattr(module.klass, "fylker", lambda on, *a, **k: fake.regions_on(fake.fylker, on))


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
    fake_klass(monkeypatch, ssb_module, fake)
    monkeypatch.setattr(run, "_load", lambda path: ssb_module)
    monkeypatch.setattr(run, "source_files", lambda: [ROOT / "01_ingestion" / "ssb.py"])
    yield run, fake
    db.reset_engines()
