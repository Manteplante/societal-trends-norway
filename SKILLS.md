# SKILLS.md — playbooks for working in this repo

Step-by-step recipes for the jobs that come up again and again: adding an SSB
table, shaping data, exploring in a notebook, adding a page. Each ends with the
tests to update. `CLAUDE.md` holds the rules; this file says how to follow
them. When the two disagree, `CLAUDE.md` wins — say so, and fix whichever is
stale. Background is in [docs/](docs/).

- [Design principles — the short list](#design-principles--the-short-list)
- [1. Ingestion — add or change an SSB table](#1-ingestion--add-or-change-an-ssb-table)
- [2. Data — dimensions, facts, page tables](#2-data--dimensions-facts-page-tables)
  - [Add a fact for a new source](#add-a-fact-for-a-new-source)
  - [Add a page table](#add-a-page-table)
  - [Region history (`dim_region`)](#region-history-dim_region)
  - [Changing a dimension's natural key](#changing-a-dimensions-natural-key)
- [3. Notebooks — only when the user asks](#3-notebooks--only-when-the-user-asks)
- [4. Pages — load → guard → draw](#4-pages--load--guard--draw)
- [5. Backend — where things live](#5-backend--where-things-live)
- [6. Tests — what to update when](#6-tests--what-to-update-when)

```
SSB / KLASS ─► raw_*  ─►  dim_* + fact_*  ─►  page tables  ─►  04_pages/
  01_ingestion/   (upsert,     backend/model/       backend/model/      storage.load()
  ssb.py          watermark)   dims.py, facts.py    delivery.py
                  └──────────── SQLite 02_data/warehouse.sqlite (master) ──► Supabase Postgres (replica)
```

---

## Design principles — the short list

Every playbook below assumes these. Break one only after asking.

1. **SQLite is the master.** The pipeline writes SQLite (`02_data/warehouse.sqlite`);
   Supabase Postgres (schema `samfunn`) only ever receives a copy. Never write
   to Postgres from code — `storage.save(..., source="postgres")` raises on purpose.
2. **Reads soft-fail, writes hard-fail.** `storage.load()` returns an empty
   frame when a table, the file or Postgres is missing. `storage.save()` and
   `db.write()` raise. Never wrap a write in `try/except`.
3. **Incremental by default.** A raw table is upserted on its key; only new or
   changed rows are written (`_row_hash`). A re-run with nothing new writes
   nothing — keep it that way.
4. **Pages consume, they don't compute.** Joins, pivots and shares belong in
   `backend/model/delivery.py`, which runs once per pipeline run.
5. **Naming:** Python identifiers and the star (`dim_*`, `fact_*`, their
   columns) are English. Page tables keep their Norwegian names until a
   dedicated rename commit. SSB codes (`Kjonn`, `Tid_code`) and text people
   read in the dashboard are never translated.
6. **Credentials live in `~/.bashrc`** (`export SUPABASE_DB_URL=…`). `.env` is
   optional, `.streamlit/secrets.toml` is for a deployed app only. Never print,
   log or echo a URL that holds a password — not even its host.
7. **Small commits, user commits.** Stage the work and hand over ordered
   `git add` / `git commit` blocks, code before docs. Never branch, switch
   branch, commit or push.
8. **`make pipeline` is the user's step.** It calls SSB live. Verify with
   `make ci` and the fake SSB in `05_tests/conftest.py`; then name the stage the
   user should run.

---

## 1. Ingestion — add or change an SSB table

All SSB sources are declared as data in `01_ingestion/ssb.py`; there is no
per-table code.

1. **Find the table** in a notebook or a Python shell, with the wrapper:

   ```python
   from ssb_statistikkbanken import SSB
   ssb = SSB()
   ssb.search("sysselsatte", limit=10)          # read the label column: hits match value labels too
   info = ssb.describe("13470")
   info.order, info.mandatory, info.time_unit, info.periods
   ssb.values("13470", "Region", search="oslo")
   ```

2. **Declare it** — one line in `SOURCES`:

   ```python
   Source("sysselsatte", "13470", {"Region": "*", "Kjonn": "*"},
          contents=["Sysselsatte"], since=FIRST_YEAR),
   ```

   - `name` becomes `raw_ssb_<name>` and the watermark `ssb_<name>`;
   - `filters` use the variable codes from `info.order`; lists, `*` and
     wildcards work, never `",".join(...)`;
   - `code_list={"Alder": "agg_..."}` lets SSB roll up a dimension;
   - `since` sets the first period. Leave it out to take everything.

3. **Don't fetch with `top()` / `from()`.** The ingestion lists periods itself,
   so batching and the revision window (`WINDOW`) keep working.
4. **Key:** every `*_code` column. A raw table is upserted on it; a fetch that
   repeats a period updates rows in place, never duplicates them.
5. **Not SSB?** Any other `01_ingestion/<name>.py` with a `fetch()` works:
   return a DataFrame (full replace of `raw_<name>`), or yield
   `backend.ingest.Raw(name, df, key=[...])` for an incremental upsert, with
   `watermark=` to remember how far it got. Files starting with `_` are helpers.
   API keys come from `os.getenv`.
6. **Files you already have:** put them in `02_data/tables/` and run
   `make db-import` — no scraper needed.

The user then runs `make ingestion ONLY=13470` (or `make pipeline`), and
`make db-status` shows the new watermark. `FULL=1` refetches everything —
for a changed filter, or monthly to catch revisions older than the window.

**Tests:** add the table's fake metadata to `TABLES` in `05_tests/conftest.py`
(its variables, codes, labels and a few periods), then extend
`test_incremental.py` if the source behaves differently (a new time unit, a
code list).

---

## 2. Data — dimensions, facts, page tables

`backend/transform.py` runs three steps, all offline from `raw_*`:

| Step | File | Rule |
|---|---|---|
| dimensions | `backend/model/dims.py` | integer `*_sk` keys, **never renumbered**; a `-1` "Ukjent" member each |
| facts | `backend/model/facts.py` | one per SSB table at SSB's grain: `*_sk` columns + `value`, published values only |
| page tables | `backend/model/delivery.py` | facts joined to dims, in exactly the columns a page reads |

### Add a fact for a new source

1. Add a `Fact(...)` to `FACTS` in `facts.py`: its `fact_<english_name>`, the
   raw table, the SSB table id, and which SSB variable holds region, sex, age
   or family type. Set `kostra=True` when regions come as `EAK` / `EKA03`.
2. A new kind of dimension (say, education level)? Add a builder in
   `dims.py` that uses `_keyed()` and `_with_unknown()`, and register it in
   `DIMENSIONS` with its natural key. Build it from `raw_ssb_values` (SSB's own
   order becomes `sort_order`) or from KLASS — never hand-type codes.
3. Never derive a measure in a fact. Shares, differences and sums ("øvrige",
   `andel`) are computed in the page-table builder.

### Add a page table

1. Write a builder in `delivery.py` that starts from
   `star.observations("fact_...")`. That join brings every dimension's
   columns, with each `sort_order` renamed `<dim>_sort`.
2. **Order rows explicitly** by the dims' `*_sort` and the period. Pages take
   category order from row order.
3. Register it in `build_tables()` in `transform.py` — the dict's keys are what
   `05_tests/test_table_names.py` checks pages against.
4. Aggregate here, not in a page.

### Region history (`dim_region`)

`dim_region` is a type 2 dimension: a region has one row — one version, with
its own `region_sk` — per name it has carried since 2015.

- Versions come from `raw_klass_region`: KLASS snapshots on 1 January of
  each year, plus today's. Today's counts as next 1 January, so versions change
  at year boundaries and keys hold still between runs.
- The natural key is `(region_code, valid_from)`. `valid_to` is exclusive and
  empty for the version in force; `is_current` marks that version.
- **Facts** point at the version valid at the start of their period
  (`facts.region_version()`).
- **Page tables** show today's name for every year: `Star.observations()`
  relabels each version with its region's current name, level and county, and
  keeps the period's own name in `region_name_then`.
- In SQL, join on `region_sk` to get the name as it was. For today's name,
  join `dim_region` a second time on `region_code` where `is_current`.

### Changing a dimension's natural key

`transform._drop_if_rekeyed()` drops a stored dimension whose natural-key
columns changed and rebuilds it with new keys. The facts are rebuilt in full
every run, so nothing else holds the old keys. Any other schema change to a
table: rebuild it with `make pipeline FULL=1`.

**Tests:**

- `test_star.py` guards the star: keys never change, every fact key exists in
  its dimension, the `-1` members, region history.
- `test_incremental.py`'s `DELIVERY_COLUMNS` pins each page table's columns —
  update it in the same commit as the builder.
- A new page table needs a row there.

---

## 3. Notebooks — only when the user asks

`03_notebooks/` is for exploration. Notebooks are **not part of
`make pipeline`**, and they don't feed pages any more — a page table comes
from `delivery.py`.

```python
import sys; sys.path.insert(0, "..")     # required: the kernel runs in 03_notebooks/
from backend import storage

storage.use("sqlite")                    # or "postgres" to read Supabase; default from DATA_SOURCE
storage.tables()                         # what exists
df = storage.load("befolkning_endringer")
star = storage.sql("""
    select r.county_name, p.year, sum(f.value) as population
    from fact_population_change f
    join dim_region  r on r.region_sk  = f.region_sk
    join dim_period  p on p.period_sk  = f.period_sk
    join dim_measure m on m.measure_sk = f.measure_sk
    where m.measure_code = 'Folkemengde' and r.region_level = 'municipality'
    group by r.county_name, p.year
""")
```

- Keep notebooks column-name agnostic where you can.
- Only `import` what is a project dependency — a kernel ignores `uv run --with`.
- `storage.save()` from a notebook writes SQLite. Do it only for a scratch table
  you name yourself, never a page table's name: the next `make transform`
  overwrites page tables.
- `make notebooks` executes them all and discards the output; `.ipynb` files
  stay clean. If the kernel points at another checkout, run
  `make notebook-kernel`.

---

## 4. Pages — load → guard → draw

`04_pages/NN_name.py`, ordered by filename; `app.py` finds it.

```python
"""Sysselsatte — reads `sysselsatte`, built by delivery.sysselsatte()."""

import plotly.express as px
import streamlit as st

from backend import charts, regions, storage, ui

ui.page_head("💼 Sysselsatte", eyebrow="SSB 13470", lead="One line on what this shows.")

df = storage.load("sysselsatte")                     # 1. load, by a name build_tables() produces

if df.empty:                                         # 2. guard — always
    st.info(f"Ingen `sysselsatte`-tabell ennå. Leser fra `{storage.describe()}` — "
            "kjør `make pipeline`, eller se Hjem for oppsett.")
    st.stop()

shown, region = regions.pick(df)                     # region slicer, shared by the regional pages
fig = charts.style(px.line(shown, x="year", y="value", color="region"))
st.plotly_chart(fig, width="stretch")                # 3. draw
st.dataframe(shown, width="stretch", hide_index=True)
```

- `ui.page_head(...)`, never `st.header`. Never call `st.set_page_config`.
- Always `charts.style(fig)`: it applies the paper surface, fonts, palette,
  marks and tooltip.
  - Series colours follow `charts.PALETTE`. They are assigned in order, never
    cycled; past `SERIES_LIMIT`, fold the rest into "Other".
  - The palette lives in both `backend/charts.py` and `.streamlit/config.toml`.
    Change both together, and re-run the palette validator.
  - One y-axis per chart. Two scales means two charts.
- Filters go in the sidebar, and only when the data has something to filter.
- Never put a DataFrame in `st.session_state`. Keep `ttl` and `max_entries` on
  every cache.
- Text people read is Norwegian; identifiers are English.
- **Adding or removing a page: ask the developer** whether `00_home.py` should
  link to or describe it before touching home.

**Tests:**

- `test_app.py` renders every page with an empty `02_data/`. That is why the
  guard is mandatory.
- `test_page_tables.py` fails when a `storage.load("x")` names a table nothing
  builds.

Run `make ci` with no warehouse to prove the guard works.

---

## 5. Backend — where things live

| Module | Owns | Don't |
|---|---|---|
| `config.py` | settings, in the order shell → `.env` → Streamlit secrets | read a setting anywhere else |
| `db.py` | engines, hashed upserts, soft reads, run log, outage memory | import it from a page |
| `schema.py` | layer prefixes, fixed `etl_*` tables, column types | — |
| `storage.py` | the API pages and notebooks use: `use`, `load`, `sql`, `save`, `tables`, `describe`, `diagnose` | add a second way into the database |
| `ingest.py` | `Raw`, watermarks, `FULL` / `ONLY`, the revision window | — |
| `transform.py` | runs dims → facts → page tables | put shaping logic here; it goes in `model/` |
| `model/` | the star and the page-table builders | fetch from the network; it is offline by design |
| `charts.py`, `ui.py`, `regions.py` | look and shared slicers | compute data |
| `doctor.py`, `report.py`, `status.py` | `make doctor` / `report` / `db-status` | print a credential, host or library message |

- **Supabase:** `SUPABASE_DB_URL` is the **session pooler** URI (port 5432,
  IPv4). The direct host is IPv6-only, and the transaction pooler (6543)
  drops the per-session `search_path` the warehouse sets. `make doctor` checks which you have, without
  printing it.
- **Outage memory:** after one failed connection, soft Postgres reads skip
  for 60 s, so a paused project can't stall every page.
- **Sync:** `make push` copies SQLite to Postgres (changed rows only),
  `make check-database` checks that they match, and `make pull` rebuilds SQLite
  from Postgres. `docs/supabase.md` has the setup and the details.

---

## 6. Tests — what to update when

| You changed | Update |
|---|---|
| an SSB source | `TABLES` in `conftest.py`; `test_incremental.py` |
| a dimension or fact | `test_star.py` |
| a page table's columns | `DELIVERY_COLUMNS` in `test_incremental.py` |
| a page | nothing new — `test_app.py` and `test_page_tables.py` pick it up |
| storage, db or doctor | `test_storage_db.py`, and keep the "never prints the password" checks |
| the palette or theme | `test_theme.py` checks `charts.py` and `config.toml` agree |

- Tests never touch the network or the real warehouse. The `pipeline`
  fixture gives a throwaway SQLite, a fake SSB and a fake KLASS, so a test can
  change regions, periods or values between two runs. Use it rather than
  mocking `storage`.
- `make test` is the quick loop. `make ci` runs before handing work over.
- **CI is synthetic.** It runs only these fake-SSB tests, never the live API.
  To cover a change, extend the fakes and the tests. Real data is the user's
  local step: `make pipeline`, then `make ci`.
