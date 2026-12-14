"""`storage` on the warehouse, against a throwaway SQLite file.

The contract CLAUDE.md states: reads soft-fail, writes hard-fail, writes go to
SQLite only, and `diagnose()` never echoes a credential — here the database
password inside SUPABASE_DB_URL.
"""

import time

import pandas as pd
import pytest

from backend import config, db, storage

PASSWORD = "pw-do-not-print-0x5f3759df"
PROJECT = "project-ref-do-not-print"
URL = f"postgresql://postgres.{PROJECT}:{PASSWORD}@aws-0-eu-north-1.pooler.supabase.com:5432/postgres"


@pytest.fixture
def warehouse(monkeypatch, tmp_path):
    """A fresh, empty SQLite path; Postgres unconfigured; source reset."""
    monkeypatch.setattr(config, "SQLITE_PATH", tmp_path / "w.sqlite")
    monkeypatch.setattr(config, "SUPABASE_DB_URL", "")
    monkeypatch.setattr(config, "DATA_SOURCE", "sqlite")
    monkeypatch.setattr(storage, "_SOURCE", None)
    db.reset_engines()
    yield tmp_path / "w.sqlite"
    db.reset_engines()


def test_reads_soft_fail_without_a_database(warehouse):
    assert storage.load("anything").empty
    assert storage.tables() == []
    assert storage.sql("select * from nowhere").empty
    assert storage.load_figure("nothing") is None
    assert not warehouse.exists(), "a read must never create the database file"


def test_reads_soft_fail_on_unreachable_postgres(warehouse, monkeypatch, tmp_path):
    # A Unix socket in a folder that does not exist: refused at once, offline,
    # on every machine. A TCP address can hang for the full connect timeout
    # where a firewall drops packets instead of refusing them.
    monkeypatch.setattr(config, "SUPABASE_DB_URL", f"postgresql://u:p@/none?host={tmp_path}/no-such-dir")
    assert storage.load("anything", source="postgres").empty

    # After one connection failure, soft reads skip Postgres for a while
    # instead of paying a connect timeout each — a page reads several times.
    assert db._is_down("postgres")
    started = time.monotonic()
    assert storage.tables("postgres") == []
    assert storage.sql("select 1", source="postgres").empty
    assert time.monotonic() - started < 0.5


def test_outage_memory_expires(warehouse, monkeypatch, tmp_path):
    monkeypatch.setattr(config, "SUPABASE_DB_URL", f"postgresql://u:p@/none?host={tmp_path}/no-such-dir")
    monkeypatch.setattr(db, "DOWN_FOR", 0.0)
    storage.tables("postgres")
    assert not db._is_down("postgres")


def test_save_then_load_keeps_rows_order_and_types(warehouse):
    df = pd.DataFrame({
        "region_code": ["0301", "03", "0"],
        "year": pd.array([2024, 2024, 2025], dtype="Int64"),
        "value": [1.5, None, 3.0],
    })
    storage.save("t", df)
    back = storage.load("t")
    assert list(back.columns) == list(df.columns), "the hidden _row key must not show"
    assert list(back["region_code"]) == ["0301", "03", "0"], "row order and leading zeros kept"
    assert back["value"].isna().tolist() == [False, True, False]
    assert storage.tables() == ["t"]


def test_saving_the_same_frame_again_writes_nothing(warehouse):
    df = pd.DataFrame({"k": ["a", "b"], "v": [1, 2]})
    storage.save("t", df, key=["k"])
    assert storage.save("t", df, key=["k"]) == {"inserted": 0, "updated": 0, "deleted": 0, "unchanged": 2}
    counts = storage.save("t", pd.DataFrame({"k": ["a"], "v": [9]}), key=["k"])
    assert counts == {"inserted": 0, "updated": 1, "deleted": 1, "unchanged": 0}


def test_writes_hard_fail(warehouse):
    with pytest.raises(db.WarehouseError):
        storage.save("t", pd.DataFrame({"k": ["a", "a"], "v": [1, 2]}), key=["k"])


def test_writes_never_go_to_postgres(warehouse, monkeypatch):
    monkeypatch.setattr(config, "SUPABASE_DB_URL", URL)
    with pytest.raises(ValueError, match="SQLite only"):
        storage.save("t", pd.DataFrame({"v": [1]}), source="postgres")


def test_use_switches_the_read_source(warehouse, monkeypatch):
    assert storage.current() == "sqlite"
    storage.use("postgres")
    assert storage.current() == "postgres"
    assert storage.describe() == "Supabase Postgres, schema samfunn"
    with pytest.raises(ValueError):
        storage.use("bucket")


def test_diagnose_never_echoes_the_url(warehouse, monkeypatch):
    monkeypatch.setattr(config, "SUPABASE_DB_URL", URL)
    monkeypatch.setattr(db, "ping", lambda source=None: False)
    report = "\n".join(storage.diagnose())

    assert "SUPABASE_DB_URL is set" in report
    for secret in (PASSWORD, PROJECT, URL, "pooler.supabase.com"):
        assert secret not in report, f"diagnose() leaked {secret!r}"


def test_diagnose_flags_the_transaction_pooler(warehouse, monkeypatch):
    monkeypatch.setattr(config, "SUPABASE_DB_URL", URL.replace(":5432/", ":6543/"))
    monkeypatch.setattr(db, "ping", lambda source=None: False)
    assert "TRANSACTION pooler" in "\n".join(storage.diagnose())


@pytest.mark.parametrize("placeholder", ["[YOUR-PASSWORD]", "[YOUR-DATABASE-PASSWORD]"])
def test_diagnose_flags_supabases_password_placeholder(warehouse, monkeypatch, placeholder):
    monkeypatch.setattr(config, "SUPABASE_DB_URL", URL.replace(PASSWORD, placeholder))
    monkeypatch.setattr(db, "ping", lambda source=None: False)
    report = "\n".join(storage.diagnose())
    assert "[YOUR-…PASSWORD] placeholder" in report
    assert PROJECT not in report


def test_diagnose_flags_a_template_placeholder(warehouse, monkeypatch):
    template = "postgresql://dashboard_reader.<ref>:<reader-password>@<host>:5432/postgres"
    monkeypatch.setattr(config, "SUPABASE_DB_URL", template)
    monkeypatch.setattr(db, "ping", lambda source=None: False)
    report = "\n".join(storage.diagnose())
    assert "<…> placeholder" in report
    for part in ("dashboard_reader", "<reader-password>", template):
        assert part not in report, f"diagnose() quoted {part!r} from the URL"


def test_diagnose_is_quiet_about_placeholders_in_a_real_url(warehouse, monkeypatch):
    monkeypatch.setattr(config, "SUPABASE_DB_URL", URL)
    monkeypatch.setattr(db, "ping", lambda source=None: True)
    assert "placeholder" not in "\n".join(storage.diagnose())


# ── Names in SQL: the guard against injection through a table/column/schema name ──

HOSTILE = [
    'x"; drop table safe; --',
    "x; drop table safe",
    "two words",
    "fylke-nr",
    "æble",
    "1starts_with_digit",
    "",
    "a" * 64,  # Postgres would silently truncate it
]


@pytest.mark.parametrize("name", HOSTILE)
def test_a_hostile_table_name_is_refused_and_nothing_is_touched(warehouse, name):
    storage.save("safe", pd.DataFrame({"v": [1, 2]}))
    with pytest.raises(db.WarehouseError, match="unsafe SQL name"):
        storage.save(name, pd.DataFrame({"v": [1]}))
    assert db.tables("sqlite") == ["etl_tables", "safe"]
    assert len(storage.load("safe")) == 2


@pytest.mark.parametrize("name", HOSTILE)
def test_a_hostile_column_name_is_refused(warehouse, name):
    storage.save("safe", pd.DataFrame({"v": [1]}))
    with pytest.raises(db.WarehouseError, match="unsafe SQL name"):
        storage.save("safe", pd.DataFrame({"v": [1], name: [2]}))
    assert list(storage.load("safe").columns) == ["v"], "no column added"


def test_a_hostile_schema_name_is_refused_before_connecting(warehouse, monkeypatch):
    monkeypatch.setattr(config, "SUPABASE_DB_URL", URL)
    monkeypatch.setattr(config, "SUPABASE_DB_SCHEMA", 'samfunn"; drop schema public cascade; --')
    with pytest.raises(db.WarehouseError, match="unsafe SQL name"):
        db.engine("postgres")
    assert storage.load("anything", source="postgres").empty, "reads still soft-fail"


def test_ordinary_names_pass():
    for name in ["samfunn", "raw_ssb_familier", "KOKkommuneregion0000_code", "_row_hash", "a" * 63]:
        assert db.ident(name) == name
