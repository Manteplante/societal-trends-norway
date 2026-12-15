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

- The server has **no SQLite file and runs no pipeline**. It only reads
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

**Check the role without a local secret.** In Supabase's **SQL editor**:

```sql
set role dashboard_reader;
select count(*) from samfunn.etl_tables;                 -- works: a number
create table samfunn.should_fail (x int);                -- must fail: permission denied
reset role;
```

If the `select` fails, re-run the `grant` statements from §5. They only cover
tables that existed when you ran them, plus later ones via `alter default
privileges`.

**Build the reader URL.** In Supabase → **Connect** → **Session pooler** →
**URI**, copy the string and change two things:

- user `postgres.<project-ref>` → `dashboard_reader.<project-ref>`
- the password → the reader's password (letters and digits only, see
  [supabase.md §2](supabase.md#2-get-the-connection-string))

Keep it in a password manager, not in a file in the repo. You paste it once,
in step 2.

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
- **Secrets:** paste the block from
  [`.streamlit/secrets.example.toml`](../.streamlit/secrets.example.toml),
  with the reader URL from step 1:

  ```toml
  DATA_SOURCE = "postgres"
  SUPABASE_DB_SCHEMA = "samfunn"

  [connections.postgresql]
  url = "postgresql://dashboard_reader.<project-ref>:<reader-password>@aws-0-<region>.pooler.supabase.com:5432/postgres"
  ```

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
| Every page shows its empty state | `DATA_SOURCE = "postgres"` missing from Secrets, or the URL is wrong (user must be `dashboard_reader.<project-ref>`, port 5432) |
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
