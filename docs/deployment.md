# Deploying the dashboard

How to publish the dashboard on **Streamlit Community Cloud**, reading the
Supabase copy of the warehouse. The app is public: anyone with the link can
open it.

- [How a deployed app gets its data](#how-a-deployed-app-gets-its-data)
- [1. Before you deploy](#1-before-you-deploy)
- [2. Create the app](#2-create-the-app)
- [3. Check it](#3-check-it)
- [Updating the data](#updating-the-data)
- [Updating the code](#updating-the-code)
- [Troubleshooting](#troubleshooting)

---

## How a deployed app gets its data

```
your machine                          Supabase                    Streamlit Cloud
make pipeline -> warehouse.sqlite --make push--> schema samfunn <--reads-- app.py
                 (master)                         (replica)       (dashboard_reader)
```

- **Nothing changes locally.** The pipeline still builds SQLite on your
  machine; `make push` copies the result to Supabase.
- The server has **no SQLite file and runs no pipeline**: it can't reach your
  laptop, has no permanent disk, and isn't a job runner. It only reads
  Supabase Postgres, schema `samfunn`, through the session pooler.
- It logs in as **`dashboard_reader`**, a role that can only `select`. The
  owner password stays in your `~/.bashrc` and never goes to Streamlit.
- New data reaches the app only when you run `make push` from your machine.

This does **not** follow Streamlit's
[Supabase tutorial](https://docs.streamlit.io/develop/tutorials/databases/supabase).
That tutorial uses `st-supabase-connection` and Supabase's Data API (project
URL + API key). This project reads Postgres directly with SQLAlchemy and keeps
its tables out of the Data API on purpose ([why](supabase.md#1-create-the-project)).
Only the Community Cloud steps carry over.

## 1. Before you deploy

| Check | How | Done when |
|---|---|---|
| The data is in Supabase | `make check-database` | every table `OK`, exit 0. If not: `make push` |
| The read-only role exists | [supabase.md §5](supabase.md#5-a-read-only-role-for-the-deployed-app) | see the SQL check below |
| CI passes on the branch you deploy | `make ci`, and the GitHub Actions run | green |
| The branch is merged | deploy from `main` | the app follows the branch you pick |

### The reader password

`dashboard_reader` is a second database login, only for the app. Its password
is a **new one you make up**: not your Supabase account password, not the
database password in your `~/.bashrc`. Generate one (letters and digits only,
so it never needs URL-encoding) and keep it in a password manager:

```bash
tr -dc 'A-Za-z0-9' </dev/urandom | head -c 32; echo
```

If the role doesn't exist yet, create it with the SQL in
[supabase.md §5](supabase.md#5-a-read-only-role-for-the-deployed-app). If it
does (`role "dashboard_reader" already exists`) and you don't know its
password, set a new one in the **SQL editor**. The grants are safe to re-run:

```sql
alter role dashboard_reader with password 'PASTE-IT-HERE';
grant usage on schema samfunn to dashboard_reader;
grant select on all tables in schema samfunn to dashboard_reader;
alter default privileges for role postgres in schema samfunn
  grant select on tables to dashboard_reader;
```

### Check the role

Supabase's `postgres` login can't `set role` to another role in the SQL editor
(`permission denied to set role`), so ask Postgres what the role may do
instead:

```sql
select
  has_schema_privilege('dashboard_reader', 'samfunn', 'usage')              as can_use_schema,
  has_table_privilege ('dashboard_reader', 'samfunn.etl_tables', 'select')  as can_read,
  has_schema_privilege('dashboard_reader', 'samfunn', 'create')             as can_create,
  has_table_privilege ('dashboard_reader', 'samfunn.etl_tables', 'insert')  as can_write;
```

Expected: `true, true, false, false` (reads, can't change anything). If
`can_read` is false, re-run the grants above.

### The app's URL

**Your `~/.bashrc` doesn't change.** `SUPABASE_DB_URL` keeps the owner login;
`make push` needs it. The app gets a **second** URL, a copy of yours with the
login and password swapped, and it lives only in Streamlit's Secrets:

| | Where | Login | Used by |
|---|---|---|---|
| `SUPABASE_DB_URL` | your `~/.bashrc`, unchanged | `postgres`, can do anything | `make push`, on your machine |
| the app's `url` | Streamlit Secrets only | `dashboard_reader`, read only | the deployed app |

With made-up values, only the part before `@` changes:

```
yours:  postgresql://postgres.qwertyuiopasdfgh:OwnerPass123@aws-0-eu-central-1.pooler.supabase.com:5432/postgres
app's:  postgresql://dashboard_reader.qwertyuiopasdfgh:Reader9x7Kq2mZ@aws-0-eu-central-1.pooler.supabase.com:5432/postgres
```

- `postgres` → `dashboard_reader`
- the project ID after the dot (`qwertyuiopasdfgh` here) stays the same
- the password → the reader password

Why not paste your own URL: it would work, but then the owner password sits on
Streamlit's servers, and a leak could delete the database. The reader password
can only read statistics that are public anyway.

## 2. Create the app

At [share.streamlit.io](https://share.streamlit.io), sign in with GitHub, then
**Create app** → **Yup, I have an app**:

| Field | Value |
|---|---|
| Repository | `Manteplante/societal-trends-norway` |
| Branch | `main` |
| Main file path | `app.py` |
| App URL | optional, a subdomain of your choice |

Open **Advanced settings**:

- **Python version:** `3.12`, the same as `.python-version`.
- **Secrets:** the only place the app's settings go. Nothing is set on your
  machine. Paste this, with the app's URL from
  [step 1](#the-apps-url) on the `url` line:

  ```toml
  DATA_SOURCE = "postgres"
  SUPABASE_DB_SCHEMA = "samfunn"

  [connections.postgresql]
  url = "postgresql://dashboard_reader.PROJECTID:READERPASSWORD@aws-0-<region>.pooler.supabase.com:5432/postgres"
  ```

  | Name | Why |
  |---|---|
  | `DATA_SOURCE` | read Supabase: there is no SQLite file on the server |
  | `SUPABASE_DB_SCHEMA` | the schema `make push` writes to |
  | `url` under `[connections.postgresql]` | the login; the app looks for it under exactly that header |

  [`.streamlit/secrets.example.toml`](../.streamlit/secrets.example.toml) has
  the same block, commented.

**Save**, then **Deploy**. The build log shows on the right.

What happens on the server, and why nothing else is needed:

- **Dependencies** come from `uv.lock`, which Community Cloud picks over any
  other dependency file. Don't add a `requirements.txt`: only one is used, and
  two would drift.
- **`ssb-statistikkbanken`** is a git dependency, so its GitHub repo must stay
  public, or the build fails.
- **The theme** comes from `.streamlit/config.toml` at the repo root, as it
  does locally.
- **`DATA_SOURCE = "postgres"`** matters: without it the app looks for a
  SQLite file that isn't there, and every page shows its empty state.

**Sharing.** A public repo gives a public app; anyone with the link can view
it. Check it under the app's **Settings → Sharing**.

## 3. Check it

Open the app and go through the pages:

- **Every page shows data.** Empty states mean the app can't read Supabase,
  see [Troubleshooting](#troubleshooting).
- **The home page** shows each source's status from the replica. Its dates
  should match `make db-status` locally.

## Updating the data

```bash
make sync              # = make pipeline + make push
make check-database    # optional: replica matches the master
```

The app caches each table for **10 minutes** (`ttl=600` in
`backend/storage.py`), so new data appears within 10 minutes. To see it at
once, use **Reboot app** on the app's **⋮** menu in the workspace.

There is no scheduled job yet: the data is as fresh as your last `make push`.

## Updating the code

Merging to `main` redeploys automatically. Changes to `pyproject.toml` or
`uv.lock` reinstall the dependencies, which makes that build slower.

To change secrets later: workspace → the app's **⋮** → **Settings** →
**Secrets**. The app restarts with the new values.

## Troubleshooting

| Symptom | Look at |
|---|---|
| Every page shows its empty state and says it reads **SQLite** | the app isn't seeing `DATA_SOURCE`. It's missing, misspelled, or sits **below** a `[section]` header, which makes it part of that section. Leftover settings from an earlier app (a `[gcp_…]` block, say) do this. The Secrets box should hold only the four lines from [step 2](#2-create-the-app), with `DATA_SOURCE` and `SUPABASE_DB_SCHEMA` above `[connections.postgresql]` |
| Every page shows its empty state and says it reads **Supabase** | the URL is wrong (user must be `dashboard_reader.PROJECTID`, port 5432; see [The app's URL](#the-apps-url)) |
| Empty after working fine | Supabase free-tier projects pause when idle; resume the project in the Supabase dashboard, then reboot the app |
| One page empty, the others fine | that table isn't in the replica: `make check-database`, then `make push`. Or it is new since the grants: re-run the §5 grants |
| Build fails installing `ssb-statistikkbanken` | its GitHub repo is private or renamed |
| Build fails on the Python version | set 3.12 in the app's settings |
| App asleep, "wake up" button | Community Cloud sleeps apps without visitors; it wakes on the click |
| Data stale | last `make push` was long ago, or the 10-minute cache: see [Updating the data](#updating-the-data) |

By design, the app never shows the database URL or the driver's error message.
At most, a failure says it "could not connect", so the Cloud log won't say which
part of the URL is wrong. Check the parts against
[supabase.md §2](supabase.md#2-get-the-connection-string) instead. Don't paste
the URL into an issue or a chat.
