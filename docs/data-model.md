# The data model

What the warehouse holds, layer by layer, how it grows incrementally, and how
to query the star schema.

- [Layers](#layers)
- [Raw](#raw)
- [Incremental loading](#incremental-loading)
- [The star schema](#the-star-schema)
  - [Dimensions](#dimensions)
  - [Facts](#facts)
  - [Page tables](#page-tables)
- [Region history](#region-history)
- [Querying the star](#querying-the-star)
- [Bookkeeping](#bookkeeping)

---

## Layers

```
SSB / KLASS ─► raw_*  ─►  dim_* + fact_*  ─►  page tables  ─►  04_pages/
               ingestion   transform: dims     transform:       storage.load()
               (upsert)    and facts           delivery
```

Every layer lives in the same database: `02_data/warehouse.sqlite` locally,
schema `samfunn` on Supabase. Table names carry the layer:

| Prefix | Layer | Written by | Example |
|---|---|---|---|
| `raw_` | what SSB and KLASS returned, untouched | `make ingestion` | `raw_ssb_befolkning_endringer` |
| `dim_` | dimensions: who, where, when, what | `make transform` | `dim_region` |
| `fact_` | one per SSB table, keyed by dimensions | `make transform` | `fact_population_change` |
| *(none)* | page tables: exactly what a page reads | `make transform` | `befolkning_endringer` |
| `etl_` | bookkeeping | both stages | `etl_watermark` |

Every table has a primary key and a `_row_hash` column, a hash of the row's
values. A write sends only rows whose hash changed, so a rerun with nothing new
writes nothing. The same hash will let `make push` copy only what changed to
Supabase.

## Raw

`raw_ssb_<source>` is the wrapper's tidy shape: one row per observation, every
dimension as a label column plus its `*_code` sibling, then `year` or `date`,
then `value`. It is keyed on every `*_code` column. Empty SSB cells are kept
here.

Two raw tables describe rather than measure:

| Table | Holds | Used for |
|---|---|---|
| `raw_ssb_values` | every variable's codes and labels, in SSB's own order (`sort_order`) | building dimensions; category order on pages |
| `raw_klass_region` | KLASS's fylker and kommuner on 1 January of each year since 2015, plus today | `dim_region` and its history |

The nine sources are declared in `SOURCES` in `01_ingestion/ssb.py`:

| SSB table | Raw source | Fact | Page table |
|---|---|---|---|
| 12292 | `omsorg_bistandsbehov` | `fact_home_care_needs` | `omsorg_bistandsbehov` |
| 05810 | `befolkning_aldersgrupper` | `fact_population_by_age` | `befolkning_aldersgrupper` |
| 14657 | `dode_per_maaned` | `fact_deaths_by_month` | `dode_per_maaned` |
| 07902 | `forventet_levetid` | `fact_life_expectancy` | `forventet_gjenstaende_levetid` |
| 12292 | `sykehjemsbeboere` | `fact_nursing_home_residents` | `sykehjemsbeboere` |
| 06947 | `lavinntekt` | `fact_low_income` | `lavinntekt_eu60` |
| 13995 | `sosialhjelp` | `fact_social_assistance` | `sosialhjelp_mottakere` |
| 06913 | `befolkning_endringer` | `fact_population_change` | `befolkning_endringer` |
| 06083 | `familier` | `fact_families` | `familier_familietype` |

## Incremental loading

Each source remembers how far it has loaded: its **watermark**, the last
period, in `etl_watermark`. A run:

1. lists the table's periods from SSB's metadata;
2. fetches the periods after the watermark, **plus a revision window** of
   already-loaded ones, because SSB revises recent figures: 2 periods for
   annual and quarterly tables, 3 for monthly;
3. upserts them into `raw_ssb_<source>`. New rows are inserted, revised rows
   updated, unchanged rows skipped.

Periods go to SSB as an explicit list, never as `from()` / `top()`, so large
selections can still be split into batches.

```bash
make pipeline              # incremental
make pipeline FULL=1       # every period again: a changed filter, or monthly to catch old revisions
make pipeline ONLY=06913   # one SSB table
make db-status             # watermarks + the last runs (etl_runs)
```

Revisions older than the window are missed until a `FULL=1` run.

## The star schema

### Dimensions

| Dimension | Natural key | Columns | Built from |
|---|---|---|---|
| `dim_region` | `region_code`, `valid_from` | name, level, county, `valid_from` / `valid_to`, `is_current` | `raw_klass_region` |
| `dim_period` | `period_code` | label, granularity, year, month, `period_start` | `Tid` codes |
| `dim_sex` | `sex_code` | label, `sort_order` | `Kjonn` |
| `dim_age` | `age_scheme`, `age_code` | label, `sort_order` | `Alder` / `AlderX` per table |
| `dim_measure` | `table_id`, `measure_code` | label, `sort_order` | `ContentsCode` per table |
| `dim_family_type` | `family_type_code` | label, `sort_order` | `FamilieType` |

**Surrogate keys** (`region_sk`, `period_sk`, …) are integers:

- given the first time a natural key is seen;
- **never renumbered**: a rebuild looks up existing keys and numbers only new
  members;
- copied unchanged to Supabase, so both databases agree.

Every dimension has a **`-1` "Ukjent" member**. A fact whose code has no match
still loads, pointing at `-1`, so the gap is visible instead of silently
dropped.

Labels and `sort_order` are SSB's own, so the star keeps SSB's category order:
`Alle` first, `7-15 år` before `16-44 år`.

### Facts

One per SSB table, at SSB's grain: the dimension keys plus `value`.

- **Only published numbers.** Empty SSB cells stay in raw.
- **No derived measures.** Shares and differences (`andel`, "øvrige") are
  computed when the page tables are built.
- **Regions:** only codes `dim_region` knows. KOSTRA groups (`EKG13`) stay in
  raw. KOSTRA's own codes are mapped: `EAK` → `0` (Landet), `EKA03` → `03`.

### Page tables

`backend/model/delivery.py` joins facts to dimensions and reproduces exactly
the columns each page reads, ordered by the dimensions' `sort_order`. Pages take
category order from row order. Page tables keep their Norwegian names for now;
the star is English.

## Region history

`dim_region` keeps history: it is a *type 2* dimension. A region has one row per
name it has carried since 2015, and each row has its own `region_sk`
(the key values below are illustrative):

| region_sk | region_code | valid_from | valid_to | is_current | region_name |
|---|---|---|---|---|---|
| 211 | 1833 | 2015-01-01 | 2024-01-01 | false | Rana |
| 212 | 1833 | 2024-01-01 | | true | Rana - Raane |

- `valid_to` is exclusive and empty while the version is in force.
- **Versions change on 1 January.** The yearly snapshots are 1 January
  already. Today's snapshot counts as next 1 January, so a rename seen
  mid-year starts next year and keys stay stable between runs.
- **Facts point at the version valid when their period began.** A 2022 figure
  for Rana joins to "Rana", a 2025 one to "Rana - Raane". A period before a
  region's first known version takes that first version.
- **Page tables show today's name for every year**, so a line on a chart
  doesn't change label mid-way. A region that no longer exists (Viken, Halden
  3001) stays in the facts under its old name but isn't on pages.
- A region gone from KLASS keeps its key, with `is_current = false`.

## Querying the star

```python
from backend import storage

# Population per county, 2026 — names as they are today
storage.sql("""
    select r.county_name, sum(f.value) as population
    from fact_population_change f
    join dim_region  r on r.region_sk  = f.region_sk
    join dim_period  p on p.period_sk  = f.period_sk
    join dim_measure m on m.measure_sk = f.measure_sk
    where m.measure_code = 'Folkemengde' and r.region_level = 'municipality' and p.year = 2026
    group by r.county_name
""")

# A municipality's figures under the name it had at the time
storage.sql("""
    select p.year, r.region_name as name_then, f.value
    from fact_population_change f
    join dim_region r on r.region_sk = f.region_sk
    join dim_period p on p.period_sk = f.period_sk
    where r.region_code = '1833'
    order by p.year
""")
```

For today's name alongside, join `dim_region` a second time on `region_code`
where `is_current`. The SQL runs unchanged on SQLite and on Supabase:
pass `source="postgres"`, or call `storage.use("postgres")` first.

## Bookkeeping

| Table | Holds |
|---|---|
| `etl_watermark` | per source: last period loaded, row count, when |
| `etl_runs` | every ingestion and build: start, end, status, detail |
| `etl_tables` | every table's layer, key columns and row order |
