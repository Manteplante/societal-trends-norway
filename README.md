# Societal Trends Norway

[![ci](../../actions/workflows/ci.yml/badge.svg)](../../actions/workflows/ci.yml)

A Streamlit dashboard on Norwegian public statistics — elderly care, population,
mortality, life expectancy, low income, social assistance and families — fed
straight from [Statistikkbanken](https://www.ssb.no/statbank), Statistics
Norway's open statistics API.

It is two things at once, and worth being clear about which is which:

- a **testbed for [`ssb_statistikkbanken`](https://github.com/Manteplante/ssb_statistikkbanken)**,
  a Python wrapper around Statistikkbanken and KLASS, exercised here against
  real tables rather than a test suite;
- a **small warehouse + dashboard**, built on a Streamlit template, so the
  wrapper's output has somewhere real to land.

The shape is **fetch → warehouse → charts**. SSB data lands in a local
**SQLite** warehouse, which grows incrementally. A **star schema** with
surrogate keys sits on top, and the page tables are built from it. **Supabase
Postgres** holds a copy for a deployed app. The same `storage.load("name")`
reads either one.

- [Getting started](#getting-started)
- [Documentation](#documentation)
- [The SSB wrapper](#the-ssb-wrapper)
  - [Where it comes from](#where-it-comes-from)
  - [The loop: search → describe → values → fetch → plot](#the-loop-search--describe--values--fetch--plot)
  - [KLASS: which regions actually exist](#klass-which-regions-actually-exist)
  - [What this repo ingests](#what-this-repo-ingests)
- [How it works](#how-it-works)
  - [Memory](#memory)
- [Charts](#charts)
- [Build your own](#build-your-own)
- [Notebooks](#notebooks)
- [Supabase](#supabase)
- [Reference](#reference)
- [Credits](#credits)
- [License](#license)

---

## Getting started

You need [`uv`](https://docs.astral.sh/uv/) — which handles Python versions,
virtual environments and packages in one tool — and `make`.

Install uv with the **standalone installer** rather than `pip install uv`. It
puts a single binary on your PATH, independent of any Python you already have:

```bash
# Linux / macOS / WSL
curl -LsSf https://astral.sh/uv/install.sh | sh

# Windows PowerShell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

New to uv? [Python's uv: The Ultimate Guide](https://realpython.com/python-uv/)
on Real Python is a thorough introduction.

Then clone and run:

```bash
git clone https://github.com/<you>/societal-trends-norway.git
cd societal-trends-norway

make setup      # creates .venv from uv.lock, registers the notebook kernel
make pipeline   # fetches from SSB into 02_data/warehouse.sqlite
make app        # opens the dashboard, reading that file
```

Run `make` on its own for the full menu. `02_data/` is generated, not
committed. **`make pipeline` calls the live SSB API**, so it needs network.

No configuration is needed to work locally. Supabase credentials go in
`~/.bashrc`; see [docs/supabase.md](docs/supabase.md).

---

## Documentation

| | |
|---|---|
| [docs/development.md](docs/development.md) | developing in the Streamlit template: the daily loop, pages, charts, tests, Windows |
| [docs/data-model.md](docs/data-model.md) | the warehouse: raw, star schema, region history, incremental loads, querying |
| [docs/supabase.md](docs/supabase.md) | Supabase Postgres: connect, read, sync |
| [docs/deployment.md](docs/deployment.md) | publish the dashboard on Streamlit Community Cloud, reading Supabase |
| [SKILLS.md](SKILLS.md) | playbooks: add an SSB table, a fact, a page table, a page — and which tests to update |
| [CLAUDE.md](CLAUDE.md) | the rules for coding agents, and the wrapper's full API |

---

## The SSB wrapper

Statistikkbanken is a PxWeb API: powerful, and awkward by hand. Every table has
its own dimensions with their own code lists, the mandatory ones must all be
named or the request 400s, values come back as a flat matrix with codes rather
than labels, and the useful selections are large enough to need splitting.

`ssb_statistikkbanken` closes that gap. The point of this repo is that **the
ingestion contains no cleanup code at all** — no renaming, no splitting a
combined `"code - label"` column, no retyping, no manual binning. What comes out
of `fetch()` is what gets stored.

### Where it comes from

It is a private package, not on PyPI, installed straight from its git repo. In
`pyproject.toml`:

```toml
dependencies = [
    "ssb-statistikkbanken",
    # ...
]

[tool.uv.sources]
ssb-statistikkbanken = { git = "https://github.com/Manteplante/ssb_statistikkbanken", branch = "main" }
```

`uv sync` resolves it like any other dependency and pins the exact commit in
`uv.lock`, so a clone gets the same version. Import it anywhere in the repo:

```python
from ssb_statistikkbanken import SSB, klass

ssb = SSB()
```

> **Notebook kernels ignore `uv run --with`.** Anything a notebook imports has to
> be a real project dependency, which is why the wrapper is listed in
> `pyproject.toml` rather than added ad hoc.

### The loop: search → describe → values → fetch → plot

Five steps, the same for any table id. `03_notebooks/01_ssb_ingest_tables.ipynb`
walks through them for each SSB table this repo uses.

```python
ssb.search("dødelighetstabeller", limit=5)   # 1. which table?
ssb.describe("07902")                        # 2. what's in it — renders as a card
ssb.values("07902", "ContentsCode")          # 3. what codes can I filter on?

df = ssb.fetch("07902", Kjonn="*", AlderX="*",
               contents="ForvGjenLevetid", time="*")   # 4. get it
```

`fetch()` returns tidy, typed data — one row per observation:

| Kjonn | Kjonn_code | AlderX | AlderX_code | Tid | year | value |
|---|---|---|---|---|---|---|
| Begge kjønn | 0 | 0 år | 000 | 1966 | 1966 | 73.96 |

Every dimension arrives as a **label column and a `_code` sibling**, `year` is
already an `Int16`, and `value` is a nullable numeric. Three defaults do most of
the work:

- **Mandatory variables you leave out are selected in full** (`*`), and
  eliminable ones you skip are aggregated away by SSB — so a short call still
  produces a valid request.
- **Values check before the request goes out.** A typo comes back as
  `UnknownVariableError: did you mean Kjonn?` instantly, not as an HTTP 400.
- **Selections over 800,000 cells are split and stitched automatically.**

Two things it does that are easy to get wrong by hand, both used here:

```python
# Server-side aggregation: 106 single ages arrive as 11 ten-year bands.
ssb.fetch("14657", Kjonn="*", code_list={"Alder": "agg_TiAarigGruppering"}, time="*")

# SSB's own value order, not alphabetical.
info["Alder"].labels     # ['Alle', '0-6 år', '7-15 år', '16-44 år', ...]
```

That second one matters more than it looks. `df.pivot_table(...)` sorts
categories as text, which files `7-15 år` between `67-79 år` and `80 år eller
eldre` and pushes the `Alle` total to the end. SSB publishes the intended order
and the wrapper hands it back, so charts read correctly.

> **`decimals` is a hint, not a promise.** SSB reports it per table, but a table
> can mix units across `ContentsCode`. Table 07902 declares `decimals = 0` while
> life expectancy is plainly fractional — the wrapper checks the actual values
> and falls back to `Float64`. That is one more thing that would otherwise be
> manual cleanup.

### KLASS: which regions actually exist

KOSTRA table 12292 puts 891 values in one region dimension: today's
municipalities, every municipality and county merged or split away since 2015
(`Halden (-2019)`, `Viken (2020-2023)`), and KOSTRA's municipality groups.
Filtering that to "the ones operational today" by hand means a list that rots at
the next reform.

The wrapper ships KLASS — Statistics Norway's classification service — so it is
a join instead:

```python
kommuner = klass.kommuner(2025)                                # 358 municipalities
fylker = klass.fylker(2025)                                    # 16 counties
kommune_til_fylke = klass.correspondence(131, 104, date=2025)  # kommune -> fylke
```

That drops 518 of the 891 values and leaves 15 current counties, 357 current
municipalities, and Landet. Each municipality also carries its county, which is
what lets the page narrow a 278-entry dropdown to one county's worth. Next
year's reform is a date change, not a list edit.

The one adjustment needed: **SSB prefixes county codes with `EKA`** (`EKA32`)
where KLASS uses the bare digits (`32`).

> **The reform gap is real, and the dashboard says so.** Statistics Norway does
> not backcast KOSTRA figures onto new boundaries, so a region has no figures
> before its current borders took effect. Filtering to current regions therefore
> empties the early years: 4 of 15 counties report in 2015, 8 in 2020, all 15
> from 2024. Only Oslo, Rogaland, Møre og Romsdal and Nordland survived both
> reforms unchanged. Landet is unaffected.

### What this repo ingests

Nine SSB tables, declared as data in `01_ingestion/ssb.py`, each with a page:

| SSB table | Page table | Page |
|---|---|---|
| **12292** Omsorgstjenester — supplerende grunnlagstall | `omsorg_bistandsbehov` | `03_omsorgstjenester.py` |
| **05810** Aldersgrupper og kjønnsfordeling | `befolkning_aldersgrupper` | `04_befolkning.py` |
| **14657** Døde per måned | `dode_per_maaned` | `05_dodelighet_maaned.py` |
| **07902** Dødelighetstabeller | `forventet_gjenstaende_levetid` | `06_forventet_levetid.py` |
| **12292** Beboere i sykehjem | `sykehjemsbeboere` | `07_sykehjemsbeboere.py` |
| **06947** Lavinntekt (EU-skala 60) | `lavinntekt_eu60` | `08_lavinntekt.py` |
| **13995** Sosialhjelpsmottakere | `sosialhjelp_mottakere` | `09_sosialhjelp.py` |
| **06913** Befolkningsendringer | `befolkning_endringer` | `10_befolkningsendringer.py` |
| **06083** Familier etter familietype | `familier_familietype` | `11_familier.py` |

The first `make pipeline` fetches everything. After that it fetches only new
periods plus a short revision window, so a run with nothing new from SSB
writes nothing. It fails loudly if SSB is unreachable, rather than leaving the
pages on stale tables.

> **Avoid 07:55–08:15**, Statistics Norway's publishing peak.

---

## How it works

```
SSB / KLASS ─► raw_*  ─►  dim_* + fact_*  ─►  page tables  ─►  04_pages/
  make ingestion            make transform (offline)            storage.load()
                  └──────── SQLite 02_data/warehouse.sqlite (master) ──► Supabase Postgres (replica)
```

| Stage | Code | Writes |
|---|---|---|
| ingestion | `01_ingestion/ssb.py` (+ any other `01_ingestion/*.py` with a `fetch()`) | `raw_*`, upserted, with a watermark per source |
| transform | `backend/model/dims.py`, `facts.py`, `delivery.py` | dimensions, facts, the page tables |
| pages | `04_pages/*.py` | nothing — they read |

`backend/storage.py` is the one API for data, from pages, notebooks and
scripts alike:

```python
from backend import storage

storage.load("befolkning_endringer")       # -> DataFrame, empty if it isn't there
storage.sql("select * from dim_region where is_current")
storage.tables()
storage.use("postgres")                    # read Supabase from here on
storage.save("my_scratch", df)             # writes go to SQLite only
```

Two rules keep the dashboard hard to break: **reads never raise** (missing
table, unreachable database → empty, so pages show an empty state), and
**writes do raise**. [docs/data-model.md](docs/data-model.md) covers the
layers, the star schema and region history in full.

| | |
|---|---|
| `app.py` | entry point: page config and navigation; `make app` runs it |
| `backend/` | storage, database, the model, charts, UI |
| `01_ingestion/` | sources; `ssb.py` declares the SSB tables |
| `02_data/` | `warehouse.sqlite`, generated and not committed |
| `03_notebooks/` | exploration |
| `04_pages/` | the dashboard; `00_home.py` is the landing page |
| `05_tests/` | renders every page, checks every table name, guards the star |
| `docs/` | the guides |

> **Why `backend/` has no number.** Python can't import a module whose name
> starts with a digit, and `backend` is the only folder imported as one. The
> numbered folders are all found by path instead. `app.py` declares its
> navigation explicitly, because Streamlit only auto-discovers a folder
> literally named `pages/`.

### Memory

Streamlit reruns your script on every interaction. Every read here is cached
with both a `ttl` **and** a `max_entries` cap, so the cache evicts
least-recently-used entries instead of growing until it exhausts RAM. Tune
them in `backend/storage.py`.

- **Aggregate in the model, not in a page.** A page that loads a million rows
  to draw ten bars keeps a million rows in RAM per cache entry.
- **Load only what you need:** `storage.load("x", columns=[...])`.
- **Don't put frames in `st.session_state`.** It is per-session and never
  evicted; the cache is shared and bounded.

---

## Charts

Every chart goes through `charts.style()`, so the dashboard reads as one thing
and a change lands everywhere at once:

```python
from backend import charts

st.plotly_chart(charts.style(px.line(df, x="year", y="value", color="Kjonn",
                                     color_discrete_sequence=charts.PALETTE)),
                width="stretch")
```

`PALETTE` is a fixed eight-hue earthy categorical order — terracotta, teal,
ochre, fjord blue, moss, plum, clay, brick — picked to sit with the terracotta
accent and validated for colour-vision separation, lightness, chroma and 3:1
contrast on the paper. Charts sit on the app's
warm paper (`charts.SURFACE`, `#faf8f4`), which is also `backgroundColor` in
`.streamlit/config.toml` (`test_theme.py` keeps them equal, along with
`chartCategoricalColors`). Three rules come with it:

- **Hues are assigned in order and never cycled.** A ninth series would repeat
  the first hue, so pages cap at `charts.SERIES_LIMIT` (or make the dimension a
  slicer instead — that is why the eleven age bands on the mortality page are a
  dropdown and sex carries the colour).
- **Pass `category_orders` as well as the sequence.** Plotly maps colour by
  position in that list, so a longer list silently wraps — and a stable list is
  what stops a filter from repainting the series that survive it.
- **Re-validate before changing a hue or the order.** The separation holds
  for adjacent slots in this order; swapping two can put a near-identical pair
  side by side. Every page also keeps its table in a "Vis data" expander, so no
  number depends on colour alone. Don't remove it.

`style()` also draws in the app's own fonts, gives tooltips a paper card,
rounds bar ends, leaves a 2px paper gap between touching bars and a paper
ring around markers, and forces whole-number axis ticks, leaving date and category axes
alone, and pins `dtick=1` on a narrow range so integer formatting can't print
the same label twice.

---

## Build your own

Step-by-step recipes are in [SKILLS.md](SKILLS.md). In short:

- **Another SSB table:** one `Source(...)` line in `01_ingestion/ssb.py`, a
  `Fact(...)` in `backend/model/facts.py`, and a builder in `delivery.py`.
- **A non-SSB source:** one file in `01_ingestion/` with a `fetch()`. The file
  is the registration.
- **Files you already have:** put them in `02_data/tables/`, then run
  `make db-import`.
- **A page:** `04_pages/NN_name.py`, as load → guard → draw.

`make ci` renders every page with no data at all and checks every
`storage.load("x")` names a table something builds. CI runs it on every push with
**synthetic data**, a fake SSB, so it never calls SSB's live API. Check real
data locally with `make pipeline`, then `make ci`. See
[docs/development.md](docs/development.md#tests-and-ci).

---

## Notebooks

`03_notebooks/` is for exploration: the wrapper's search → describe → values
loop, and SQL over the star. Notebooks are not part of `make pipeline`, and
pages don't depend on them.

```python
import sys; sys.path.insert(0, "..")      # required: the notebook runs from 03_notebooks/
from backend import storage

storage.sql("select * from dim_region where region_code = '1833'")
```

`make notebooks` runs them all and discards the output, so `.ipynb` files are
committed clean.

---

## Supabase

Optional. Everything works locally without it. Supabase Postgres (schema
`samfunn`) holds a copy of the warehouse, so a deployed app has something to
read. The local SQLite file stays the master.

```bash
# ~/.bashrc
export SUPABASE_DB_URL='postgresql://postgres.<ref>:<password>@aws-0-<region>.pooler.supabase.com:5432/postgres'
```

```bash
make doctor                     # checks it, without ever printing it
DATA_SOURCE=postgres make app   # read Supabase locally
```

[docs/supabase.md](docs/supabase.md) covers the session pooler, the read-only
role for a deployed app, Streamlit Cloud secrets and troubleshooting.
`make push` copies the warehouse there, and `make check-database` checks that
the two match.

---

## Reference

| Setting | Default | |
|---|---|---|
| `DATA_SOURCE` | `sqlite` | where reads go: `sqlite` or `postgres` |
| `SQLITE_PATH` | `02_data/warehouse.sqlite` | the local warehouse |
| `SUPABASE_DB_URL` | *(empty)* | Supabase session pooler URI — `~/.bashrc`, never committed |
| `SUPABASE_DB_SCHEMA` | `samfunn` | the Postgres schema |
| `APP_NAME` / `APP_ICON` | *Official societal tendencies* / 📦 | browser tab |
| `FULL` / `ONLY` | *(empty)* | for `make pipeline`: refetch everything / one SSB table |

Only `backend/config.py` reads settings, in the order shell (`~/.bashrc`) →
`.env` → Streamlit secrets. Every value has a working default.
[.env.example](.env.example) lists them as `export` lines.

## Credits

- Data: [Statistisk sentralbyrå](https://www.ssb.no) (Statistics Norway), via
  Statistikkbanken and KLASS.
- Wrapper: [`ssb_statistikkbanken`](https://github.com/Manteplante/ssb_statistikkbanken),
  built on [pxwebpy](https://pypi.org/project/pxwebpy/).
- Frontpage image generated with OpenAI; the prompt is credited on the home page.

## License

MIT.
