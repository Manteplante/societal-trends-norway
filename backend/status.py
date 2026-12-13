"""How far each source has loaded, and what the last pipeline runs did.

    make db-status

Read-only, from the SQLite warehouse: the watermark per source (the newest SSB
period it holds) and the most recent rows of `etl_runs`.
"""

from __future__ import annotations

import pandas as pd

from . import db, ingest, storage

RECENT_RUNS = 10


def main() -> None:
    print(f"Warehouse: {storage.describe('sqlite')}\n")
    if not db.configured("sqlite"):
        print("No warehouse yet — run `make pipeline` (or `make db-import`).")
        return

    marks = ingest.status()
    print("Sources (watermark = newest period loaded)\n")
    if marks.empty:
        print("  none loaded yet — run `make ingestion`\n")
    else:
        marks = marks.assign(loaded_at=marks["loaded_at"].dt.strftime("%Y-%m-%d %H:%M"))
        print(marks.to_string(index=False), "\n")

    runs = db.read("etl_runs", "sqlite")
    print(f"Last {RECENT_RUNS} runs\n")
    if runs.empty:
        print("  none yet")
        return
    runs = runs.sort_values("run_id", ascending=False).head(RECENT_RUNS)
    seconds = (runs["finished_at"] - runs["started_at"]).dt.total_seconds()
    runs = runs.assign(
        started=runs["started_at"].dt.strftime("%Y-%m-%d %H:%M"),
        took=seconds.map(lambda s: "" if pd.isna(s) else f"{s:.0f}s"),
        detail=runs["detail"].str.slice(0, 70),
    )
    print(runs[["run_id", "stage", "target", "status", "started", "took", "detail"]].to_string(index=False))


if __name__ == "__main__":
    main()
