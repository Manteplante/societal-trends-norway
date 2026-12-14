# Plan: test the warehouse against Supabase

## Context

The warehouse is in SQLite and reads can already target Supabase Postgres
(`DATA_SOURCE=postgres`). But nothing ever puts data into Postgres: `make push`,
`make pull` and `make check-database` aren't built. The Postgres path has only been
tested against an *unreachable* server, never a real one.

The user has **no Supabase setup yet**. Their answers:
- **The user runs every command that touches Supabase and pastes the output.** I
  never see the URL. `doctor`, `push` and `check` never print it.
- **Push straight to schema `samfunn`.** No throwaway test schema.

Outcome:
- local SQLite pushed to Supabase;
- `check-database` reports OK;
- the dashboard renders from Supabase;
- a read-only role is ready for a later deployment.

## Phase 0 — the user's setup, done before any code runs against Supabase

1. **Feature branch:** `main` is checked out. Create the branch for this work; I
   don't create branches.
2. **Project:** create one at supabase.com. Write down the database password, and
   ideally keep it letters and digits only, so it needs no URL-encoding.
3. **Connection URL:** Connect → **Session pooler** URI, port 5432. Not the
   transaction pooler (6543) and not the direct host.
4. **`~/.bashrc`:**
   `export SUPABASE_DB_URL='postgresql://postgres.<ref>:<password>@aws-0-<region>.pooler.supabase.com:5432/postgres'`.
   Then open a new terminal.
5. **Check:** run `make doctor` and paste the output. It must show Supabase
   reachable. It prints no secrets.

## Phase 1 — build sync (my code, tested offline)

**`backend/sync.py`** (new):
- **`push()`:** read SQLite's `etl_tables` registry (`db.registry("sqlite")`).
  For each table in `schema.PUSH_ORDER` (etl → dim → fact → raw → delivery →
  figure):
  - read it with `db.read(name, "sqlite", keep_hash=True)`;
  - write it with
    `db.write(name, df, key, mode="replace", order_by=..., source="postgres")`.
  - This reuses the hashed upsert. Only changed rows are sent, rows gone from
    SQLite are deleted, and there is one transaction per table.
  - Fixed tables (`etl_*`, `figures`) use their keys from `schema.FIXED`.
  - Prints per table: inserted / updated / deleted / unchanged.
  - Postgres tables missing from SQLite are reported, never dropped
    automatically.
- **`check()`:** per table, compares on both sides:
  - row count;
  - the sha1 of the sorted `(key…, _row_hash)` pairs, using
    `db._stored_hashes` + `db._align_keys`.

  It prints an OK/DIFF table and exits 1 on any DIFF or missing table.
- **`pull()`:** the reverse, Postgres → SQLite, for a new machine. It refuses if
  SQLite already has data, unless `FORCE=1`.
- Never prints the URL. Connection failures use the existing generic
  `WarehouseError`.

**`backend/db.py`**, small changes so the code keys on the engine's dialect
rather than the source name:
- `engine("postgres")`: when `SUPABASE_DB_URL` starts with `sqlite:`, build a
  plain SQLite engine, with no `connect_timeout` and no `search_path`.
- `_begin()`: run `CREATE SCHEMA` / `SET search_path` only when
  `conn.dialect.name == "postgresql"`.

This lets tests use **two SQLite files** as "local" and "remote", as planned
originally. CI stays synthetic: no Postgres container.

**Makefile**, in the "Database" group:
- `push`: "Copy SQLite → Supabase (changed rows only)";
- `check-database`: "Is Supabase in sync with SQLite? Exits 1 on drift";
- `pull`: "Rebuild local SQLite from Supabase (new machine)";
- `sync`: `pipeline` + `push`.

Each fails fast with "SUPABASE_DB_URL is not set — export it in ~/.bashrc" when
the setting is missing.

**`05_tests/test_sync.py`**, with two SQLite files and the existing `pipeline`
fixture:
- **Push:** after a push, `check` is all OK.
- **Second push:** 0 written.
- **Drift:** mutate a remote row → `check` reports DIFF and exits 1 → push →
  exactly 1 updated → OK.
- **Deletes:** a row deleted locally is deleted remotely.
- **Keys:** surrogate keys are identical on both sides.
- **Pull:** pull into an empty SQLite rebuilds the same digests.
- **Errors:** an unset URL gives the "export it in ~/.bashrc" error, and the
  output never contains the URL.

**Docs:** `docs/supabase.md`'s "Sync" section goes from "planned" to real.
CLAUDE.md, SKILLS.md and the README drop "not built yet", in a separate commit.

## Phase 2 — the real test against Supabase (the user runs it, pastes output)

| Step | Command | Expect |
|---|---|---|
| 1 | `make doctor` | Supabase reachable, schema `samfunn` not yet created |
| 2 | `make push` | every table created; inserted = SQLite row counts (~250k rows; first push a minute or two) |
| 3 | `make check-database` | every table OK, exit 0 |
| 4 | `make push` again | 0 inserted / updated / deleted |
| 5 | `DATA_SOURCE=postgres make app` | all 9 pages identical to `make app` |
| 6 | `make pipeline && make push` | only the revision window's changes are pushed (often 0) |
| 7 | Supabase SQL editor: the `dashboard_reader` SQL from `docs/supabase.md` | role created |
| 8 | optional: a temporary `export SUPABASE_DB_URL=` with the reader login, then `DATA_SOURCE=postgres make app` | pages render; `make push` fails with a permission error, proving it's read-only |

**What this exercises:** Postgres-specific behaviour the SQLite tests can't
reach.
- types: booleans (`is_current`), nullable integers, text codes, bytea for
  `figures`;
- `CREATE SCHEMA`;
- `search_path` through the session pooler;
- the chunk size of `ON CONFLICT` upserts;
- reflection of Postgres tables in `db.read()`.

Any failure is fixed in code, with a synthetic test added where possible.

## Phase 1b — `.claude/settings.json` guardrails (asked by the user)

This is a project-level `.claude/settings.json`, committed so it applies to every
checkout. Its `permissions.deny` covers what CLAUDE.md already forbids, so the
harness enforces the rules instead of trusting the agent. Write it through the
`update-config` skill.

- **Secrets:**
  - `Read` of `~/.bashrc`, `~/.profile`, `~/.bash_profile`, `.env`,
    `.streamlit/secrets.toml` and `**/*.json` key files outside the repo;
  - `Bash(cat ~/.bashrc*)`, `Bash(grep * ~/.bashrc*)`, `Bash(env)`,
    `Bash(printenv*)`, `Bash(echo $SUPABASE*)`, `Bash(set)`.
- **Git, which is the user's action:**
  - `git commit`, `git push`, `git merge`, `git rebase`, `git reset --hard`;
  - `git checkout -b`, `git switch`, `git branch`, `git worktree`;
  - `gh pr create`.
- **Dependencies:** `pip install`, `uv add`, `uv remove`, `uv pip`, `uvx`.
- **Live and remote steps the user runs:**
  - `make pipeline`, `make ingestion`, `make notebooks`;
  - `make push`, `make pull`, `make sync`;
  - `make reset-data`.

Allowed, so the agent isn't blocked:
- `git add`, `git status`, `git diff`, `git log`, `git show`, `git restore --staged`;
- `make ci`, `make test`, `make compile`, `make report`, `make doctor`,
  `make transform`.

**Trade-off to state:** `Bash` deny rules match command prefixes. A compound or
rewritten command (`bash -c '…'`, `sh -c`) can slip past them. They are a
guardrail on top of CLAUDE.md, not a sandbox. CLAUDE.md gets a one-line pointer
to the file.

## Files

- **New:** `backend/sync.py`, `05_tests/test_sync.py`.
- **Edited:**
  - `backend/db.py`: dialect checks;
  - `Makefile`: 4 targets plus `.PHONY`;
  - `backend/doctor.py`: point to `make push` when the schema is empty;
  - docs: `docs/supabase.md`, CLAUDE.md, SKILLS.md, README.

## Commits

1. `fix(db): key Postgres-only setup on the dialect, so sync can be tested with two SQLite files`
2. `feat(sync): make push / pull / check-database between SQLite and Supabase Postgres`
   (with tests)
3. `chore(claude): settings.json denies secrets, git writes, installs and live/remote make targets`
4. `docs: Supabase sync is real`

## Verification

- Offline:
  - `make ci` passes, including `test_sync.py`;
  - `make -n push` shows the right command.
- Online: Phase 2, steps 1–6 pass. 7–8 come when deploying.
