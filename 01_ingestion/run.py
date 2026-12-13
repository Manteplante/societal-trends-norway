"""Fetch every source in this folder into the warehouse's raw_* tables.

Drop a module in here with a `fetch()` function and it is picked up
automatically: no registry to keep in sync, the filename is the source name.

`fetch()` returns or yields any of:

- **`Raw` items** (`from backend.ingest import Raw`) — a table name, a frame and
  its primary key. Upserted by default, so loading is incremental; give one a
  `Watermark` to record how far the source got. `ssb.py` works this way.

      yield Raw("raw_prices", df, key=["product", "date"])

- **one DataFrame** — the whole source, replacing `raw_<module>` each run:

      01_ingestion/prices.py  ->  DataFrame  ->  raw_prices

- **many**, as a dict or `(label, DataFrame)` pairs — `raw_<module>_<label>`
  each. Yield pairs to stream hundreds without holding them in memory.

Scrape it, call an API, read a shared drive — the rest of the pipeline neither
knows nor cares which. Files starting with `_` are helpers, not sources;
`_http.py` ships with `get_html()` and `soup()`.

Already have files? `make db-import` loads 02_data/tables/ without a source.

    make ingestion              # incremental
    make ingestion FULL=1       # ignore watermarks, refetch everything
    make ingestion ONLY=06913   # only matching sources
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))  # run as a script, so put the repo root on the path
sys.path.insert(0, str(HERE))  # so sources can `from _http import ...`

import pandas as pd

from backend import db, ingest, storage
from backend.ingest import Raw


def source_files() -> list[Path]:
    """Every source module in this folder, in filename order."""
    return sorted(
        path
        for path in HERE.glob("*.py")
        if not path.name.startswith("_") and path.name != "run.py"
    )


def _load(path: Path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[path.stem] = module
    spec.loader.exec_module(module)
    return module


def run() -> None:
    found = source_files()
    if not found:
        print("[ingest] No sources in 01_ingestion/ — nothing to fetch.")
        return
    if ingest.full_refresh():
        print("[ingest] FULL=1 — ignoring watermarks, fetching every period")
    if ingest.only():
        print(f"[ingest] ONLY={','.join(ingest.only())}")

    for path in found:
        fetch = getattr(_load(path), "fetch", None)
        if fetch is None:
            print(f"[ingest] {path.name}: no fetch() function — skipped")
            continue
        with db.run_log("ingest", path.stem) as log:
            written = _collect(path.stem, fetch())
            log["detail"] = ", ".join(f"{name} +{n}" for name, n in written.items())


def _collect(name: str, result) -> dict[str, int]:
    """Write whatever fetch() returned. Returns {table: rows inserted or updated}."""
    written: dict[str, int] = {}

    def note(table: str, counts: dict[str, int]) -> None:
        written[table] = written.get(table, 0) + counts["inserted"] + counts["updated"]
        print(
            f"[ingest] {table}: +{counts['inserted']:,} new, {counts['updated']:,} changed, "
            f"{counts['unchanged']:,} unchanged"
            + (f", {counts['deleted']:,} removed" if counts["deleted"] else "")
        )

    if isinstance(result, pd.DataFrame):
        note(f"raw_{name}", storage.save(f"raw_{name}", result))
        return written

    pairs = result.items() if isinstance(result, dict) else result
    for item in pairs:
        if isinstance(item, Raw):
            note(item.name, ingest.write(item))
        else:
            label, df = item
            note(f"raw_{name}_{label}", storage.save(f"raw_{name}_{label}", df))

    if not written:
        print(f"[ingest] {name}: returned nothing")
    return written


if __name__ == "__main__":
    run()
