# Developing in the Streamlit template

How to work on this dashboard day to day: set up, run, change things, test,
and hand work over.

- [Set up once](#set-up-once)
- [The daily loop](#the-daily-loop)
- [Where things live](#where-things-live)
- [How Streamlit is wired here](#how-streamlit-is-wired-here)
- [Charts and the theme](#charts-and-the-theme)
- [Reading local or Supabase](#reading-local-or-supabase)
- [Notebooks](#notebooks)
- [Tests and CI](#tests-and-ci)
- [Git workflow](#git-workflow)
- [Releases and dependency updates](#releases-and-dependency-updates)
- [Windows, without WSL](#windows-without-wsl)
- [Troubleshooting](#troubleshooting)

---

## Set up once

You need [`uv`](https://docs.astral.sh/uv/) and `make`. Developed on
WSL2/Linux; macOS works unchanged. For Windows, see
[Windows](#windows-without-wsl).

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh      # uv, standalone
git clone https://github.com/<you>/societal-trends-norway.git
cd societal-trends-norway

make setup       # .venv from uv.lock + the notebook kernel
make pipeline    # SSB → 02_data/warehouse.sqlite (live; avoid 07:55–08:15)
make app         # the dashboard, reading that SQLite file
```

No settings are needed to develop locally: every value has a working default.
For Supabase, add exports to `~/.bashrc` (see [supabase.md](supabase.md)).

## The daily loop

```bash
make app                  # leave it running; Streamlit reloads on save
# edit a page, delivery.py, charts.py …
make test                 # quick, quiet
make transform            # rebuild page tables from raw_*, no network
make ci                   # before handing over: compile + every test
```

Run `make` on its own for the full menu, grouped by what you're trying to do:

| Group | Targets |
|---|---|
| Start here | `help` · `setup` · `doctor` · `status` |
| Use the dashboard | `app` · `refresh` |
| Run the pipeline | `pipeline` · `ingestion` · `transform` · `notebooks` |
| Database | `db-status` · `db-import` |
| Check your work | `ci` · `test` · `compile` · `report` |
| Housekeeping | `notebook-kernel` · `clean` · `reset-data` |

`make pipeline FULL=1` refetches every period, ignoring watermarks.
`make pipeline ONLY=06913` limits the run to one SSB table.

## Where things live

```
01_ingestion/   ssb.py: the SSB tables, declared as data; run.py runs every source
02_data/        warehouse.sqlite — generated, gitignored, safe to delete
03_notebooks/   exploration, not part of the pipeline
04_pages/       the dashboard pages, NN_name.py, in filename order
05_tests/       pytest; conftest.py holds a fake SSB and KLASS
backend/        everything imported: storage, db, model/, charts, ui …
docs/           these guides
app.py          entry point: page config + navigation
.streamlit/     config.toml (theme), secrets.example.toml (deploy only)
```

| To change | Edit |
|---|---|
| which SSB tables are fetched | `SOURCES` in `01_ingestion/ssb.py` |
| dimensions and facts | `backend/model/dims.py`, `facts.py` |
| a table a page reads | `backend/model/delivery.py` + `build_tables()` in `backend/transform.py` |
| a page | `04_pages/NN_name.py` |
| the look | `.streamlit/config.toml` **and** `backend/charts.py` (kept equal by a test) |
| the masthead and CSS | `backend/ui.py` |

[SKILLS.md](../SKILLS.md) has step-by-step recipes for each of these;
[data-model.md](data-model.md) explains the layers.

## How Streamlit is wired here

- **`app.py` owns the app.** It calls `st.set_page_config` once and declares
  navigation with `st.navigation`, listing every `04_pages/NN_*.py`. Streamlit
  only auto-discovers a folder literally named `pages/`, so the list is
  explicit. Drop a file in `04_pages/` and it appears.
- **A page never calls `st.set_page_config`.** A second call is an error.
- **Every page is load → guard → draw:**

  ```python
  ui.page_head("🔄 Befolkningsendringer", eyebrow="SSB 06913", lead="…")
  df = storage.load("befolkning_endringer")
  if df.empty:
      st.info(f"Ingen `befolkning_endringer`-tabell ennå. Leser fra `{storage.describe()}`.")
      st.stop()
  ```

  The guard is not optional: `test_app.py` renders every page with no data at
  all, as on a fresh clone or a deploy whose database is unreachable.
- **Reads are cached** with a `ttl` (staleness) and `max_entries` (memory).
  Keep both on every cache. Never put a DataFrame in `st.session_state`: it is
  per session and never evicted.
- **Pages don't compute.** Streamlit reruns the whole script on every click, so
  a groupby in a page runs on every interaction. Put it in
  `backend/model/delivery.py`, which runs once per pipeline run.
- **Shared widgets:** `regions.pick(df)` gives the region slicer the regional
  pages share. Filters go in the sidebar, and only when there is something to
  filter.

## Charts and the theme

- Every chart goes through `charts.style(fig)`, with `width="stretch"`.
- `charts.PALETTE` is a fixed eight-hue order, validated for colour-vision
  separation and contrast on the paper surface. Hues are assigned in order and
  never cycled; past `charts.SERIES_LIMIT`, make the dimension a slicer.
- Pass `category_orders` with the colour sequence, so a filter never repaints
  the series that survive it.
- One y-axis per chart.
- The surface and palette live in both `.streamlit/config.toml` and
  `backend/charts.py`. `test_theme.py` fails if they drift, so change both.
- Tables: `st.dataframe(df, width="stretch", hide_index=True)`.
- Text people read is Norwegian; code identifiers are English.

## Reading local or Supabase

```bash
make app                        # SQLite, 02_data/warehouse.sqlite
DATA_SOURCE=postgres make app   # Supabase Postgres
```

In code, `storage.use("postgres")` or `storage.load(name, source="postgres")`.
Writes always go to SQLite. See [supabase.md](supabase.md).

## Notebooks

`03_notebooks/` is for exploring: the wrapper's search → describe → values loop,
and SQL over the star. Notebooks no longer feed pages.

```python
import sys; sys.path.insert(0, "..")     # required: the kernel runs in 03_notebooks/
from backend import storage
storage.sql("select * from dim_region where is_current limit 5")
```

`make notebooks` runs them all and discards the output, so `.ipynb` files stay
clean. If a kernel fails with `No such file or directory: …/.venv/bin/python3`,
another checkout took over the shared kernel: run `make notebook-kernel` here.

## Tests and CI

**CI is synthetic.** GitHub Actions runs `make ci` on every push and PR,
against a fake SSB and KLASS. There's no network and no warehouse, and it
takes about a minute. It never calls SSB's live API, so an SSB outage can't
turn CI red. When you change ingestion or the model, extend the fakes in
`05_tests/conftest.py` and the tests that use them.

Checking against real SSB data is a local step: `make pipeline`, then
`make ci`. With a warehouse present, `test_page_tables.py` also checks that
every table a page reads really exists.

`make ci` byte-compiles the code, then runs `05_tests/`:

| Test | Guards |
|---|---|
| `test_app.py` | every page renders with no data |
| `test_page_tables.py`, `test_table_names.py` | every `storage.load("x")` names a table something builds |
| `test_incremental.py` | watermarks, the revision window, `FULL` / `ONLY`, page-table columns |
| `test_star.py` | surrogate keys never change; facts join their dimensions; region history |
| `test_storage_db.py` | soft reads, hard writes, `doctor` never leaks the password |
| `test_theme.py` | `config.toml` and `charts.py` agree |

The synthetic tests never touch the network or your warehouse: the `pipeline`
fixture gives each test a throwaway SQLite, a fake SSB and a fake KLASS.

## Git workflow

- Work on the feature branch you created. Don't commit to `main`.
- Keep commits small: code and docs in separate commits.
- Never commit `02_data/`, `.env` or `.streamlit/secrets.toml`.
- `make ci` before pushing. The synthetic `ci` workflow runs on every push to
  every branch.
- Dependencies: `uv add <pkg>` (or `uv add --dev`), and commit `pyproject.toml`
  and `uv.lock` together. Never `pip install`.

## Releases and dependency updates

**Releases come from commit messages** ([Conventional
Commits](https://www.conventionalcommits.org)), through release-please
(`.github/workflows/release-please.yml`, `release-please-config.json`):

| Commit type | Effect |
|---|---|
| `feat: …` | next release bumps the minor version (0.1.0 → 0.2.0) |
| `fix: …` | next release bumps the patch version (0.2.0 → 0.2.1) |
| `feat!:` / `BREAKING CHANGE:` | minor too, until 1.0 (`bump-minor-pre-major`) |
| `chore`, `docs`, `ci`, `refactor`, `test`, `deps`, … | **no release** and not in the changelog |

On every push to `main`, release-please updates one open **release PR**:
the version in `pyproject.toml` and `uv.lock`, plus `CHANGELOG.md`. Merging
that PR tags `vX.Y.Z` and publishes a GitHub release. Nothing is released
until you merge it.

If you squash-merge, the **PR title** becomes the commit message, so it must
follow the same format.

**Dependabot** (`.github/dependabot.yml`) opens update PRs every Monday at
06:00 Oslo time:
- Python (`uv`): minor and patch bumps grouped into one PR, each major bump in
  its own PR. Prefix `chore(deps)`.
- GitHub Actions: all grouped into one PR. Prefix `ci(deps)`.

Neither prefix cuts a release on its own. Review a Dependabot PR like any
other: CI runs `make ci` on it.

**One-time repo settings** (Settings → Actions → General → Workflow
permissions): tick **Allow GitHub Actions to create and approve pull
requests**, or release-please can't open its PR.

## Windows, without WSL

Everything Python is cross-platform. Only `make` is missing: install it
(`choco install make`), or run the commands it wraps:

```powershell
uv sync                                    # make setup
uv run python 01_ingestion/run.py          # make ingestion
uv run python -m backend.transform         # make transform
uv run streamlit run app.py                # make app
uv run pytest 05_tests -v                  # make test
```

## Troubleshooting

| Symptom | Fix |
|---|---|
| Every page says "Ingen …-tabell ennå" | no warehouse yet: `make pipeline`, or `make db-import` for files in `02_data/tables/` |
| A page empty after a change | `make transform`, then reload; `make report` shows which table each page reads |
| `dim_region: natural key is now …; rebuilding` | expected once after the region-history change; the dimension gets new keys |
| `stored key … differs … Run with FULL=1` | a table's key changed shape: `make pipeline FULL=1` |
| SSB errors around 08:00 | SSB's publishing peak, 07:55–08:15: run later |
| Everything stale | `make reset-data`, then `make pipeline` |
