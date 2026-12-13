# Supabase — the remote database

How this project uses Supabase: what goes there, how to connect, how the
dashboard reads it, and how to deploy against it.

- [What Supabase is here](#what-supabase-is-here)
- [1. Create the project](#1-create-the-project)
- [2. Get the connection string](#2-get-the-connection-string)
- [3. Put it in `~/.bashrc`](#3-put-it-in-bashrc)
- [4. Read from Supabase](#4-read-from-supabase)
- [5. A read-only role for the deployed app](#5-a-read-only-role-for-the-deployed-app)
- [6. Deploy the dashboard](#6-deploy-the-dashboard)
- [Sync: `make push`, `pull`, `check-database`](#sync-make-push-pull-check-database)
- [Troubleshooting](#troubleshooting)

---

## What Supabase is here

Supabase is the **remote copy of the warehouse**: a Postgres database in your
Supabase project, schema `samfunn`. It holds the same tables as the local
SQLite file — `raw_*`, `dim_*`, `fact_*`, the page tables and the `etl_*`
bookkeeping — under the same names.

| | Local SQLite | Supabase Postgres |
|---|---|---|
| Where | `02_data/warehouse.sqlite` | your project, schema `samfunn` |
| Role | **master** — the pipeline writes here | **replica** — receives a copy |
| Written by | `make pipeline` | `make push` *(coming next — see [Sync](#sync-make-push-pull-check-database))* |
| Read by | `make app`, notebooks, scripts | a deployed app, or `DATA_SOURCE=postgres` locally |

Two rules follow, and the code enforces both:

- **Nothing writes to Postgres directly.** `storage.save(..., source="postgres")`
  raises. Anything changed by hand in Postgres is overwritten by the next push.
- **Reads soft-fail.** An unreachable or paused project gives empty tables, so
  pages show their empty state instead of crashing. Writes raise.

Only the database is used. Not Supabase Storage buckets, Auth or the REST
Data API. The `supabase` Python package isn't a dependency: Postgres is reached
directly with SQLAlchemy and `psycopg`.

## 1. Create the project

1. Create a project at [supabase.com](https://supabase.com). Note the
   **database password** you choose.
2. Nothing else needs doing in the dashboard: the pipeline creates schema
   `samfunn` and its tables on the first push.

**Why `samfunn` and not `public`:** Supabase publishes the `public` schema
through its Data API. Any table there without row-level security can then be
read with the project's public key. A schema the API doesn't expose has no such
side door.

## 2. Get the connection string

In the Supabase dashboard, click **Connect** and copy the **Session pooler**
URI:

```
postgresql://postgres.<project-ref>:<password>@aws-0-<region>.pooler.supabase.com:5432/postgres
```

| Choice | Use it? | Why |
|---|---|---|
| **Session pooler**, port 5432 | ✅ | IPv4; keeps the session, so the schema setting holds |
| Transaction pooler, port 6543 | ❌ | drops per-session settings: queries land in the wrong schema |
| Direct connection, `db.<ref>.supabase.co` | ❌ | IPv6 only, which WSL and many networks can't reach |

Replace `[YOUR-PASSWORD]` with the real password. If it contains `@`, `:`, `/`
or `#`, URL-encode it, e.g. `@` → `%40`.

## 3. Put it in `~/.bashrc`

Credentials come from your shell, not from a file in the repo:

```bash
# ~/.bashrc
export SUPABASE_DB_URL='postgresql://postgres.<ref>:<password>@aws-0-<region>.pooler.supabase.com:5432/postgres'
# export SUPABASE_DB_SCHEMA=samfunn   # the default
# export DATA_SOURCE=sqlite           # the default; postgres = read Supabase
```

Open a new terminal (or `source ~/.bashrc`), then check:

```bash
make doctor
```

`doctor` reports which settings this shell can see and whether the database
answers. It never prints the URL, host, project ref or user, nor any message
from the database driver, so its output is safe to paste into an issue.

**Where a setting is found** (first match wins):

1. the environment, i.e. `~/.bashrc`: the normal way;
2. `.env` in the repo root: optional, never needed;
3. Streamlit secrets: only for a deployed app, which has no shell.

> **`~/.bashrc` is only read by interactive shells.** Cron, some VS Code tasks,
> IDE "run" buttons and a Jupyter kernel started from a GUI don't see its
> exports. If something works in the terminal but not there, that's why.
> Launch from a terminal, or set the variable in that tool's own environment.

## 4. Read from Supabase

The same calls read either database; only the source changes.

**The dashboard:**

```bash
make app                        # SQLite (default)
DATA_SOURCE=postgres make app   # Supabase
```

`make app` prints which one it reads.

**A notebook or a script:**

```python
from backend import storage

storage.use("postgres")                              # every read from here on
df = storage.load("befolkning_endringer")
storage.load("dim_region", source="sqlite")          # or per call
storage.sql("select count(*) from fact_population_change", source="postgres")
storage.describe()                                   # "Supabase Postgres, schema samfunn"
```

## 5. A read-only role for the deployed app

A deployed app only reads, so give it a login that can only read. Then a
leaked app secret can't change your data. Run this once in Supabase's **SQL
editor**, after the first push has created the schema:

```sql
create role dashboard_reader login password 'choose-a-long-password';

grant usage on schema samfunn to dashboard_reader;
grant select on all tables in schema samfunn to dashboard_reader;

-- tables the pipeline creates later are readable too
alter default privileges for role postgres in schema samfunn
  grant select on tables to dashboard_reader;
```

Through the pooler, the role's user name carries the project ref:
`dashboard_reader.<project-ref>`.

## 6. Deploy the dashboard

Streamlit Community Cloud, main file `app.py`. A hosted app has no
`~/.bashrc`, so its settings go in the app's **Secrets**. Copy
`.streamlit/secrets.example.toml` and fill in the read-only role:

```toml
DATA_SOURCE = "postgres"
SUPABASE_DB_SCHEMA = "samfunn"

[connections.postgresql]
url = "postgresql://dashboard_reader.<project-ref>:<reader-password>@aws-0-<region>.pooler.supabase.com:5432/postgres"
```

Never commit `.streamlit/secrets.toml` (it's gitignored), and never put the
owner password there.

## Sync: `make push`, `pull`, `check-database`

> **Not built yet. It's the next commit.** Until then the Supabase schema
> stays empty unless you fill it yourself. This section describes the planned
> design.

| Target | Does |
|---|---|
| `make push` | SQLite → Postgres: creates missing tables, upserts the rows whose `_row_hash` differs, deletes rows gone from SQLite. One transaction per table; prints inserted / updated / deleted. |
| `make pull` | Postgres → SQLite, to rebuild the local master on a new machine |
| `make check-database` | per table: row count, watermark and a digest of every `(key, _row_hash)`; prints OK/DIFF and exits 1 on drift |
| `make sync` | `make pipeline` + `make push` — what a scheduled job runs |

Every table has a primary key and a `_row_hash`, so a push sends only what
changed, and both databases end up with the same surrogate keys.

## Troubleshooting

| Symptom | Look at |
|---|---|
| Pages empty with `DATA_SOURCE=postgres` | `make doctor`; has anything been pushed yet? |
| `doctor` flags the transaction pooler | use the Session pooler URI (port 5432) |
| `doctor` flags the direct host | same — the direct host is IPv6-only |
| `doctor` flags `[YOUR-PASSWORD]` | the placeholder is still in the URL |
| Works in the terminal, not in a tool | that tool doesn't read `~/.bashrc` (see above) |
| Everything was fine, now empty | free-tier projects pause when idle; resume it in the dashboard |
| One slow page load, then instant empties | after one failed connection, reads skip Postgres for 60 s (connect timeout 5 s), so a paused project can't stall every page |
