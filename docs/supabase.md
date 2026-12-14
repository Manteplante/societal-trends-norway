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
| Written by | `make pipeline` | `make push` (see [Sync](#sync-make-push-pull-check-database)) |
| Read by | `make app`, notebooks, scripts | a deployed app, or `DATA_SOURCE=postgres` locally |

Two rules follow, and the code enforces both:

- **Nothing writes to Postgres directly.** `storage.save(..., source="postgres")`
  raises. Only `make push` writes there. Rows added or deleted by hand in
  Postgres are put back by the next push, but a value edited by hand is not
  noticed: sync compares each row's stored `_row_hash`, and a hand edit leaves
  that unchanged.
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

The code needs to know **where the database is** and **how to log in**. Both
fit in one line of text, the connection URL.

In the Supabase dashboard, click **Connect** at the top of the project page.
On the **Direct** tab ("Connection string"):

1. **Connection Method:** **Session pooler**. The dialog opens on *Direct
   connection*, which is the wrong one (see the table below).
2. **Type:** **URI**, a single `postgresql://…` string, which is the form
   `SUPABASE_DB_URL` takes.
3. Copy the string. Copy it exactly instead of building it from the template
   below, because the host prefix varies (`aws-0-`, `aws-1-`, …).

Ignore the other tabs (Framework, Server, ORM, MCP) and the optional "Agent
Skills". Those are for client libraries and AI tools that act on the project
directly. Here, all access goes through `backend/storage.py`, and nothing writes
to Postgres except `make push`.

```
postgresql://postgres.<project-ref>:[YOUR-DATABASE-PASSWORD]@aws-0-<region>.pooler.supabase.com:5432/postgres
```

| Part | Meaning |
|---|---|
| `postgres.<project-ref>` | user name; through the pooler it carries the project ref |
| `[YOUR-DATABASE-PASSWORD]` | placeholder: replace it **and the brackets** with the password |
| `aws-…pooler.supabase.com` | the pooler's host |
| `:5432` | session pooler (6543 would be the transaction pooler) |
| `/postgres` | database name; the tables live in schema `samfunn` inside it |

| Choice | Use it? | Why |
|---|---|---|
| **Session pooler**, port 5432 | ✅ | IPv4; keeps the session, so the schema setting holds |
| Transaction pooler, port 6543 | ❌ | drops per-session settings: queries land in the wrong schema |
| Direct connection, `db.<ref>.supabase.co` | ❌ | IPv6 only, which WSL and many networks can't reach |

The session pooler is the only one that is both reachable over IPv4 and
session-scoped. Every connection sets `search_path` to `samfunn`
(`backend/db.py`). A session pooler keeps one backend connection for your
whole session, so that setting holds. A transaction pooler can switch backends
on every transaction, so queries silently fall back to `public`. The only cost
is fewer concurrent clients, which doesn't matter for one pipeline and a small
dashboard.

**The password.** If it contains `@ : / ? # % &`, the URL becomes ambiguous. For
example, an `@` ends the password early. Either URL-encode those characters
(`@` → `%40`) or, simpler, use **Reset database password** in the same dialog
and choose letters and digits only.

To generate one in a WSL (or any Linux) terminal, 32 random letters and digits:

```bash
tr -dc 'A-Za-z0-9' </dev/urandom | head -c 32; echo
```

`/dev/urandom` is the kernel's random source, and `tr -dc` keeps only letters
and digits, so the result never needs URL-encoding. Paste it into **Reset
database password**, then into the URL. The password appears on screen but
isn't stored: shell history records the command, not its output. Clear the
screen afterwards (`clear`) if someone could see it.

**Treat the finished URL as a secret.** Don't paste it into chats, issues or
commits. `make doctor` output is what you share.

## 3. Put it in `~/.bashrc`

Credentials come from your shell, not from a file in the repo. `~/.bashrc`
runs each time a terminal starts, and whatever it `export`s is visible to every
program started from that terminal, including `make` and Python.

```bash
nano ~/.bashrc
```

Go to the very bottom and add one line with your full URL:

```bash
# ~/.bashrc
export SUPABASE_DB_URL='postgresql://postgres.<ref>:<password>@aws-0-<region>.pooler.supabase.com:5432/postgres'
# export SUPABASE_DB_SCHEMA=samfunn   # the default
# export DATA_SOURCE=sqlite           # the default; postgres = read Supabase
```

Use **single quotes**. In double quotes or bare, bash expands `$` and `!` in a
password and silently changes it. Save and exit nano with **Ctrl+O**, **Enter**,
**Ctrl+X**.

**Open a new terminal.** A terminal reads `~/.bashrc` once, when it starts, so
the one you edited in doesn't see the change. In VS Code, close the terminal
(🗑) and open **Terminal → New Terminal**. Check that the variable is there,
without printing it:

```bash
[ -n "$SUPABASE_DB_URL" ] && echo set || echo missing
```

Then check the connection:

```bash
make doctor
```

`doctor` reports which settings this shell can see and whether the database
answers. It never prints the URL, host, project ref or user, nor any message
from the database driver, so its output is safe to paste into an issue.

A working setup, before the first push, looks like this:

```
Supabase Postgres (the replica)

  ✓ SUPABASE_DB_URL is set (from the environment)
    schema: samfunn
  ✓ it is a Supabase session pooler URI (IPv4) — the recommended one

  ✓ connection working.
    tables visible remotely: 0
```

| Line | Means |
|---|---|
| `is set (from the environment)` | the new terminal read `~/.bashrc` |
| `session pooler URI (IPv4)` | the right URL: pooler host, port 5432 |
| `connection working` | password accepted, project awake |
| `tables visible remotely: 0` | expected: `samfunn` stays empty until the first `make push` |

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

`backend/sync.py`. All of them read `SUPABASE_DB_URL`, and stop with
"export it in ~/.bashrc" when it isn't set.

| Target | Does |
|---|---|
| `make push` | SQLite → Postgres. Creates missing tables and the `samfunn` schema, upserts the rows whose `_row_hash` differs, and deletes rows gone from SQLite. One transaction per table. Prints new / changed / removed / unchanged per table. |
| `make check-database` | Per table: row count and a digest of every `(key, _row_hash)` on both sides. Prints OK / DIFF / MISSING and exits 1 if any table isn't OK. |
| `make pull` | Postgres → SQLite, to rebuild the local master on a new machine. Refuses if SQLite already has tables; `make pull FORCE=1` overwrites. |
| `make sync` | `make pipeline` + `make push`: what a scheduled job runs. |

What a push copies, in this order:

1. dimensions, then facts, `raw_*`, the page tables and `figures`;
2. the bookkeeping (`etl_watermark`, `etl_runs`);
3. the registry `etl_tables`, last, so once it lands every table it names is
   complete.

Dimensions go before the facts that point at them, so a reader of the replica
never sees a fact whose key isn't there yet.

**Hashes are copied, not recomputed.** Each row's `_row_hash` is computed once,
when SQLite is written, and travels with the row. A float or timestamp that
comes back from Postgres slightly differently can't fake a change, so a second
push writes 0 rows. Both databases also end up with the same surrogate keys.

**Tables only in Postgres** (renamed or dropped locally) are reported, never
dropped. Drop them by hand in the SQL editor if they're unwanted.

**Typical first run:**

```bash
make push             # every table created; "new" = SQLite's row counts
make check-database   # every table OK, exit 0
make push             # again: 0 rows written
```

**Errors never print the URL.** A failure prints the table and the error's
class name. To see the driver's full message, re-run with `TRACE=1`. That
message can include the database user or host, so read it yourself and don't
paste it anywhere.

## Troubleshooting

| Symptom | Look at |
|---|---|
| Pages empty with `DATA_SOURCE=postgres` | `make doctor`; has anything been pushed yet? (`make check-database`) |
| `push` failed with only a class name | re-run with `TRACE=1` for the driver's message; read it, don't paste it |
| `check-database` says DIFF after a push | something else wrote to Postgres; `make push` again repairs it |
| `doctor` flags the transaction pooler | use the Session pooler URI (port 5432) |
| `doctor` flags the direct host | same — the direct host is IPv6-only |
| `doctor` flags a `[YOUR-…PASSWORD]` placeholder | Supabase's placeholder, or its brackets, is still in the URL; put the database password there |
| `doctor` flags a `<…>` placeholder | a template was copied as it is (`<ref>`, `<password>`, `<host>`); copy the real URI from Supabase → Connect |
| `SUPABASE_DB_URL` not set right after editing `~/.bashrc` | the terminal predates the edit; open a new one |
| Works in the terminal, not in a tool | that tool doesn't read `~/.bashrc` (see above) |
| Everything was fine, now empty | free-tier projects pause when idle; resume it in the dashboard |
| One slow page load, then instant empties | after one failed connection, reads skip Postgres for 60 s (connect timeout 5 s), so a paused project can't stall every page |
