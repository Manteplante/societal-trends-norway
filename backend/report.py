"""Print a markdown snapshot of what this pipeline currently is.

    make report

Sources, tables (with their columns), figures, and which table each page reads
— derived by inspection, so it describes *your* pipeline rather than the
example one. CI appends this to the run summary, so every build shows the shape
of the data it just built.

Read-only and never fails: it is a report, not a check. The assertions live in
`05_tests/`.
"""

from __future__ import annotations

import re
from pathlib import Path

from . import config, ingest, storage

ROOT = config.ROOT
INGESTION, PAGES = ROOT / "01_ingestion", ROOT / "04_pages"

# storage.load("name") / storage.load_figure("name"), literal arguments only.
CALL = re.compile(r"""storage\.(load|load_figure)\(\s*["']([^"']+)["']""")

MAX_COLUMNS = 8  # keep the table readable when a frame is very wide


def sources() -> list[tuple[str, str, str]]:
    """(source module, raw tables it filled, watermark) for every module in 01_ingestion/."""
    marks = ingest.status()
    raw = [t for t in storage.tables("sqlite") if t.startswith("raw_")]
    found = []
    for path in sorted(INGESTION.glob("*.py")):
        if path.name.startswith("_") or path.name == "run.py":
            continue
        if path.stem == "ssb":
            tables = [t for t in raw if t.startswith(("raw_ssb_", "raw_klass_"))]
            newest = ", ".join(f"{s.removeprefix('ssb_')} {p}" for s, p in zip(marks.get("source", []), marks.get("last_period", [])))
        else:
            tables = [t for t in raw if t == f"raw_{path.stem}" or t.startswith(f"raw_{path.stem}_")]
            newest = ""
        found.append((path.stem, f"{len(tables)}", newest or "—"))
    return found


def pages() -> list[tuple[str, list[str]]]:
    """(page filename, what it loads) for every page — figures marked as such."""
    found = []
    for path in sorted(PAGES.glob("[0-9]*.py")):
        seen: list[str] = []
        for kind, name in CALL.findall(path.read_text(encoding="utf-8")):
            label = f"`{name}`" + (" _(figure)_" if kind == "load_figure" else "")
            if label not in seen:
                seen.append(label)
        found.append((path.name, seen))
    return found


def main() -> None:
    out: list[str] = []

    out.append("### Sources")
    rows = sources()
    if rows:
        out += ["", "| Source | Raw tables | Loaded up to |", "| --- | --- | --- |"]
        out += [f"| `{n}` | {t} | {w} |" for n, t, w in rows]
    else:
        out += ["", "_None in `01_ingestion/`._"]

    out += ["", "### Tables"]
    names = storage.tables()
    if names:
        out += ["", "| Table | Rows | Columns |", "| --- | --- | --- |"]
        for name in names:
            df = storage.load(name)
            cols = list(df.columns)
            shown = ", ".join(f"`{c}`" for c in cols[:MAX_COLUMNS])
            if len(cols) > MAX_COLUMNS:
                shown += f" _(+{len(cols) - MAX_COLUMNS} more)_"
            out.append(f"| `{name}` | {len(df):,} | {shown or '—'} |")
    else:
        out += ["", "_No tables yet — run `make pipeline`._"]

    figures = storage.figures()
    out += ["", "### Figures", "", ", ".join(f"`{f}`" for f in figures) or "_None._"]

    out += ["", "### Pages", "", "| Page | Reads |", "| --- | --- |"]
    for name, loads in pages():
        out.append(f"| `{name}` | {', '.join(loads) or '_nothing — status only_'} |")

    out += ["", f"_Reading from `{storage.describe()}`._"]
    print("\n".join(out))


if __name__ == "__main__":
    main()
