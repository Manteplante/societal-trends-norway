# ══════════════════════════════════════════════════════════════════════════════
#  official-societal-tendencies — make targets
#
#  `make` on its own prints the menu below, grouped by what you are trying to do.
#  Lines starting `##@` are section headers; `## text` after a target is its help.
#
#  Configuration comes from the environment — export it in ~/.bashrc. `.env` is
#  only an example. `make doctor` shows what this shell can see.
# ══════════════════════════════════════════════════════════════════════════════

.DEFAULT_GOAL := help
MAKEFLAGS += --no-print-directory

PY     ?= uv run python
KERNEL ?= official-societal-tendencies

# Run options for the pipeline, passed to the scripts as environment:
#   make pipeline FULL=1        ignore watermarks, refetch every period
#   make pipeline ONLY=06913    only sources whose name or SSB table id matches
export FULL ONLY FORCE TRACE

# Recipes are prefixed with @ so make does not echo the command itself — the
# scripts print their own progress, which is the part worth reading.

# Every target, because several share a name with a directory (`ingestion`)
# and make would otherwise skip them as "up to date".
.PHONY: help setup doctor status \
        app refresh \
        pipeline ingestion transform notebooks \
        db-import db-status push pull check-database sync \
        ci test compile report \
        notebook-kernel clean reset-data

BOLD  := \033[1m
DIM   := \033[2m
RESET := \033[0m

##@ Start here

help:  ## Show this menu
	@printf "\n$(BOLD)official-societal-tendencies$(RESET) — usage: make $(DIM)<target>$(RESET)\n"
	@awk 'BEGIN {FS = ":.*?## "} \
		/^##@/ {printf "\n$(BOLD)%s$(RESET)\n", substr($$0, 5); next} \
		/^[a-z-]+:.*?## / {printf "  make %-16s %s\n", $$1, $$2}' $(MAKEFILE_LIST)
	@printf "\n$(DIM)Typical day: make status → make pipeline → make app$(RESET)\n\n"

setup:  ## First time on this machine: install dependencies + notebook kernel
	@uv sync
	@$(MAKE) notebook-kernel
	@printf "\n$(BOLD)Next:$(RESET) make doctor, then make pipeline\n"

doctor:  ## Is my configuration right? Checks settings and credentials (never prints them)
	@$(PY) -m backend.doctor

status:  ## Where do things stand? Config check + what the pipeline has built
	@$(MAKE) doctor
	@echo
	@$(MAKE) report

##@ Use the dashboard

app:  ## Open the dashboard — reads local SQLite (DATA_SOURCE=postgres make app reads Supabase)
	@$(PY) -c "from backend import storage; print(f'[app] reading {storage.describe()}')"
	@uv run streamlit run app.py

refresh:  ## Fetch fresh data, then open the dashboard (pipeline + app)
	@$(MAKE) pipeline
	@$(MAKE) app

##@ Run the pipeline   (fetches live from SSB — avoid 07:55–08:15)

pipeline:  ## Fetch what is new from SSB, then rebuild the tables (FULL=1: everything; ONLY=06913)
	@$(MAKE) ingestion
	@$(MAKE) transform
	@printf "\n$(BOLD)Pipeline done.$(RESET) make db-status shows how far each source got.\n"

ingestion:  ## Stage 1: new SSB periods + KLASS regions → raw_* tables in SQLite
	@$(PY) 01_ingestion/run.py

transform:  ## Stage 2: raw_* → the tables pages read (no network)
	@$(PY) -m backend.transform

# Runs each notebook and discards the rendered copy, so executing never dirties
# the .ipynb files. Not part of the pipeline: notebooks explore, they don't load.
notebooks:  ## Execute every notebook in 03_notebooks/ (exploration — not part of the pipeline)
	@echo "[notebooks] executing 03_notebooks/*.ipynb"
	@$(PY) -m nbconvert --to notebook --execute --stdout --log-level=ERROR \
		--ExecutePreprocessor.kernel_name=$(KERNEL) \
		"--ExecutePreprocessor.extra_arguments=['--IPKernelApp.log_level=ERROR']" \
		03_notebooks/*.ipynb > /dev/null
	@echo "[notebooks] done"

##@ Database   (SQLite in 02_data/ is the master; Supabase Postgres is the replica)

db-status:  ## How far each source has loaded, and the last pipeline runs
	@$(PY) -m backend.status

db-import:  ## Load the files in 02_data/tables/ into SQLite — no SSB fetch
	@$(PY) -c "from backend import storage; storage.import_files()"

push:  ## Copy SQLite → Supabase (changed rows only)
	@$(PY) -m backend.sync push

check-database:  ## Is Supabase in sync with SQLite? Exits 1 on drift
	@$(PY) -m backend.sync check

pull:  ## Rebuild local SQLite from Supabase (new machine; FORCE=1 overwrites)
	@$(PY) -m backend.sync pull

sync:  ## Fetch from SSB, rebuild, then push to Supabase (pipeline + push)
	@$(MAKE) pipeline
	@$(MAKE) push

##@ Check your work

ci:  ## Before you commit: compile + full test suite (exactly what GitHub CI runs)
	@$(MAKE) compile
	@echo "[ci] rendering every page and checking the tables they read"
	@uv run pytest 05_tests -v -ra --tb=short --no-header

test:  ## Just the tests, quietly — fast feedback while editing
	@uv run pytest 05_tests -q

compile:  ## Just the syntax check of backend, ingestion, app and pages
	@echo "[ci] compiling backend, ingestion, app and pages"
	@$(PY) -m compileall -q backend 01_ingestion app.py 04_pages

report:  ## What exists right now: sources, tables + columns, which page reads what
	@$(PY) -m backend.report

##@ Housekeeping

notebook-kernel:  ## Point the Jupyter kernel at this checkout's .venv (if notebooks fail)
	@$(PY) -m ipykernel install --user --name $(KERNEL) --display-name "official-societal-tendencies (.venv)"

clean:  ## Remove caches and stray kernel sockets (never touches data)
	@$(PY) -c "import pathlib, shutil; [shutil.rmtree(p, True) for p in pathlib.Path('.').rglob('__pycache__')]"
	@rm -rf .pytest_cache
	@rm -f 03_notebooks/kernel-ipc-*
	@echo "[clean] caches removed"

# Asks first, unless YES=1. Everything it deletes is rebuilt by `make pipeline`.
reset-data:  ## Delete all generated data in 02_data/ (asks first; YES=1 skips the question)
	@if [ "$(YES)" != "1" ]; then \
		printf "Delete everything generated in 02_data/ (raw files, tables, the SQLite warehouse)? [y/N] "; \
		read answer; [ "$$answer" = "y" ] || [ "$$answer" = "Y" ] || { echo "[reset-data] nothing deleted"; exit 0; }; \
	fi; \
	find 02_data/raw 02_data/tables -mindepth 1 ! -name .gitkeep -delete 2>/dev/null; \
	rm -f 02_data/*.sqlite 02_data/*.sqlite-wal 02_data/*.sqlite-shm; \
	echo "[reset-data] 02_data/ emptied — make pipeline rebuilds it"
