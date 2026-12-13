"""SSB Statistikkbanken + KLASS -> raw_* tables, incrementally.

Each SSB table this dashboard uses is one `Source` below. Per run, per source:

1. `ssb.describe()` lists the table's periods (cached by the wrapper);
2. the watermark says how far we got last time;
3. we fetch every newer period plus the `window` most recent loaded ones —
   SSB revises recent figures — as an explicit list (never `from()`, which
   defeats the wrapper's batching);
4. the rows are upserted into `raw_ssb_<name>`, keyed on every `*_code`
   column, so a revision overwrites in place and nothing is duplicated.

Two snapshot tables come with it:

- `raw_ssb_values`: every variable's codes and labels in SSB's own order. The
  delivery builder sorts by it (pages take category order from row order), and
  the star schema's dimensions are built from it.
- `raw_klass_*`: today's kommuner, fylker and kommune -> fylke, so building
  tables needs no network and classifies every table against the same list.

    make ingestion              # incremental
    make ingestion FULL=1       # every period again
    make ingestion ONLY=06913   # one source (by name or table id)
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import date
from typing import Iterator, Optional

import pandas as pd
from ssb_statistikkbanken import SSB, SsbHTTPError, klass

from backend.ingest import Raw, Watermark, periods_to_fetch, selected, watermark

# Revisions: how many already-loaded periods to fetch again, by time unit.
WINDOW = {"annual": 2, "quarterly": 2, "monthly": 3}

# The first year every region in the dashboard is today's unit: 1 January 2024
# split Viken, Vestfold og Telemark and Troms og Finnmark, with several kommuner.
FIRST_YEAR = "2024"


@dataclass(frozen=True)
class Source:
    name: str  # -> raw_ssb_<name>, watermark "ssb_<name>"
    table_id: str
    filters: dict = field(default_factory=dict)
    contents: Optional[list[str]] = None
    code_list: Optional[dict] = None
    since: Optional[str] = None  # first period to load


SOURCES = [
    # Hjemmetjenestebrukere med omfattende bistandsbehov, four overlapping age bands.
    Source("omsorg_bistandsbehov", "12292", {"KOKkommuneregion0000": "*"},
           contents=["KOShjelptkjerne00000", "KOShjelptkjerne60001", "KOShjelptkjerne60000", "KOShjelptkjerne80000"]),
    Source("befolkning_aldersgrupper", "05810", {"Kjonn": "*", "Alder": "*"}),
    # 106 single years rolled up by SSB into ten-year bands.
    Source("dode_per_maaned", "14657", {"Kjonn": "*"}, code_list={"Alder": "agg_TiAarigGruppering"}),
    Source("forventet_levetid", "07902", {"Kjonn": "*", "AlderX": "*"}, contents=["ForvGjenLevetid"]),
    Source("sykehjemsbeboere", "12292", {"KOKkommuneregion0000": "*"},
           contents=["KOSbeboersykehje0000"], since=FIRST_YEAR),
    Source("lavinntekt", "06947", {"Region": "*"}, contents=["Personer", "EUskala60"], since=FIRST_YEAR),
    Source("sosialhjelp", "13995", {"KOKkommuneregion0000": "*"},
           contents=["KOSsosantkliente0000", "KOSantfamBU180000"], since=FIRST_YEAR),
    Source("befolkning_endringer", "06913", {"Region": "*"},
           contents=["Folkemengde", "Levende", "Dode", "Fodselsoverskudd", "Innflyttinger", "Utflyttinger", "Folketilvekst"],
           since=FIRST_YEAR),
    Source("familier", "06083", {"Region": "*", "FamilieType": "*"}, since=FIRST_YEAR),
]

_ssb: Optional[SSB] = None


def ssb() -> SSB:
    global _ssb
    if _ssb is None:
        _ssb = SSB()
    return _ssb


def fetch_with_retry(table_id: str, *, tries: int = 4, **kwargs) -> pd.DataFrame:
    """`ssb.fetch()`, retried when SSB answers with a server error (5xx).

    pxwebpy only retries 429. A 502 from SSB is usually gone seconds later, and
    one should not fail the whole pipeline. Anything else — a 400, a typo'd
    code — raises at once, and so does a 5xx that outlasts every attempt.
    """
    for attempt in range(1, tries + 1):
        try:
            return ssb().fetch(table_id, **kwargs)
        except SsbHTTPError as exc:
            if (exc.status_code or 0) < 500 or attempt == tries:
                raise
            wait = 10 * attempt
            print(f"[ssb] {table_id}: SSB answered {exc.status_code} — retrying in {wait}s ({attempt}/{tries - 1})")
            time.sleep(wait)
    raise AssertionError("unreachable")


def _values(source: Source, info) -> pd.DataFrame:
    """Codes and labels of every variable, in SSB's order — `raw_ssb_values` rows."""
    rows = []
    for position, variable in enumerate(info.order):
        listed = (source.code_list or {}).get(variable)
        if listed:
            values = ssb().code_list(listed)
            pairs = list(zip(values["code"], values["label"]))
        else:
            pairs = list(info.variables[variable].values.items())
        rows += [
            {"table_id": source.table_id, "variable": variable, "variable_position": position,
             "code": str(code), "label": str(label), "sort_order": order}
            for order, (code, label) in enumerate(pairs)
        ]
    return pd.DataFrame(rows)


def _fetch_source(source: Source) -> Iterator[Raw]:
    info = ssb().describe(source.table_id)
    all_periods = info.variables[info.time_variable].codes
    mark_name = f"ssb_{source.name}"
    last = watermark(mark_name)
    window = WINDOW.get(info.time_unit or "annual", 2)
    periods = periods_to_fetch(all_periods, last, window, since=source.since)

    yield Raw("raw_ssb_values", _values(source, info), ["table_id", "variable", "code"])

    if not periods:
        print(f"[ssb] {source.name} ({source.table_id}): nothing to fetch")
        return

    span = f"{periods[0]}–{periods[-1]}" if len(periods) > 1 else periods[0]
    kind = "all periods" if last is None else f"since watermark {last}, window {window}"
    print(f"[ssb] {source.name} ({source.table_id}): {len(periods)} period(s) {span} — {kind}")

    df = fetch_with_retry(
        source.table_id,
        filters=source.filters,
        contents=source.contents,
        code_list=source.code_list,
        time=periods,
    )
    key = [c for c in df.columns if c.endswith("_code")]
    loaded = sorted(set(df["Tid_code"].astype(str))) if "Tid_code" in df else []
    newest = max([last or ""] + loaded)
    yield Raw(
        f"raw_ssb_{source.name}",
        df,
        key,
        watermark=Watermark(mark_name, source.table_id, newest) if newest else None,
    )


def _klass() -> Iterator[Raw]:
    """Today's regions, as snapshots (replaced each run)."""
    today = date.today().isoformat()
    for name, frame, key in (
        ("raw_klass_kommune", klass.kommuner(today), ["code"]),
        ("raw_klass_fylke", klass.fylker(today), ["code"]),
        ("raw_klass_kommune_fylke", klass.correspondence(131, 104, date=today), ["sourceCode"]),
    ):
        frame = frame.copy()
        for col in frame.columns:
            if frame[col].dtype == object:
                frame[col] = frame[col].map(lambda v: v if v is None or isinstance(v, str) else str(v))
        frame["valid_on"] = today
        print(f"[klass] {name}: {len(frame)} rows (valid {today})")
        yield Raw(name, frame, key, mode="replace")


def fetch() -> Iterator[Raw]:
    if selected("klass"):
        yield from _klass()
    for source in SOURCES:
        if selected(source.name, source.table_id):
            yield from _fetch_source(source)
