"""push / pull / check-database, with a second SQLite file standing in for Supabase.

`db.engine("postgres")` builds a plain SQLite engine when SUPABASE_DB_URL starts
with `sqlite:`, so the whole sync path runs offline. Postgres-only behaviour
(types, schema, the pooler) is checked by hand against the real project — see
docs/supabase.md.
"""

from __future__ import annotations

import sqlite3

import pytest

from backend import config, db, sync, transform

PASSWORD = "s3cret-Pa55word"
UNREACHABLE = f"postgresql://postgres.abcdefghijklmnop:{PASSWORD}@/none?host=/nonexistent-socket-dir"


@pytest.fixture
def two(pipeline, monkeypatch, tmp_path):
    """A built local warehouse and an empty "remote" one. Yields both paths."""
    run, _ = pipeline
    run.run()
    transform.run()
    remote = tmp_path / "remote.sqlite"
    monkeypatch.setattr(config, "SUPABASE_DB_URL", f"sqlite:///{remote}")
    db.reset_engines()
    return config.SQLITE_PATH, remote


def written(results: dict) -> int:
    return sum(c["inserted"] + c["updated"] + c["deleted"] for c in results.values())


def statuses() -> dict[str, str]:
    return dict(zip(*sync.check()[["table", "status"]].to_dict("list").values()))


def test_push_then_check_is_all_ok(two):
    results = sync.push()
    assert "etl_tables" in results and "dim_region" in results and "befolkning_endringer" in results
    report = sync.check()
    assert set(report["status"]) == {"OK"}, report.to_string()
    assert (report["sqlite_rows"] == report["postgres_rows"]).all()
    assert sync.main(["check"]) == 0


def test_a_second_push_writes_nothing(two):
    sync.push()
    assert written(sync.push()) == 0


def test_the_registry_goes_last_and_dimensions_before_facts(two):
    order = list(sync.push())
    assert order[-1] == "etl_tables"
    assert max(order.index(n) for n in order if n.startswith("dim_")) < min(
        order.index(n) for n in order if n.startswith("fact_")
    )


def test_drift_is_reported_then_repaired(two, capsys):
    _, remote = two
    sync.push()
    with sqlite3.connect(remote) as con:
        con.execute("update dim_region set _row_hash = 'tampered' where region_sk = "
                    "(select min(region_sk) from dim_region where region_sk >= 0)")
    assert statuses()["dim_region"] == "DIFF"
    assert sync.main(["check"]) == 1
    assert "DIFF" in capsys.readouterr().out

    results = sync.push()
    assert results["dim_region"]["updated"] == 1
    assert written(results) == 1
    assert set(statuses().values()) == {"OK"}


def test_a_row_deleted_locally_is_deleted_remotely(two):
    local, remote = two
    sync.push()
    gone = "Tid_code = '2025' and Region_code = '0301' and ContentsCode_code = 'Personer'"
    with sqlite3.connect(local) as con:
        assert con.execute(f"delete from raw_ssb_lavinntekt where {gone}").rowcount == 1
    assert statuses()["raw_ssb_lavinntekt"] == "DIFF"
    assert sync.push()["raw_ssb_lavinntekt"]["deleted"] == 1
    with sqlite3.connect(remote) as con:
        assert con.execute(f"select count(*) from raw_ssb_lavinntekt where {gone}").fetchone() == (0,)


def test_surrogate_keys_are_identical_on_both_sides(two):
    sync.push()
    for name in ("dim_region", "dim_period", "fact_population_change"):
        local = db.read(name, "sqlite", strict=True, keep_hash=True)
        remote = db.read(name, "postgres", strict=True, keep_hash=True)
        assert local.equals(remote), name


def test_a_table_only_in_the_remote_is_reported_not_dropped(two, capsys):
    _, remote = two
    sync.push()
    with sqlite3.connect(remote) as con:
        con.execute("create table stray (id integer primary key, _row_hash text)")
    sync.push()
    assert "only in Postgres" in capsys.readouterr().out
    assert "stray" in db.tables("postgres")


def test_pull_rebuilds_an_empty_sqlite(two, monkeypatch, tmp_path):
    sync.push()
    before = sync.check()
    monkeypatch.setattr(config, "SQLITE_PATH", tmp_path / "new-machine.sqlite")
    db.reset_engines()
    sync.pull()
    after = sync.check()
    assert set(after["status"]) == {"OK"}, after.to_string()
    assert after["sqlite_rows"].tolist() == before["sqlite_rows"].tolist()


def test_pull_refuses_to_overwrite_a_sqlite_with_data(two):
    sync.push()
    with pytest.raises(db.WarehouseError, match="FORCE=1"):
        sync.pull()
    assert written(sync.pull(force=True)) == 0


def test_an_unset_url_says_where_to_put_it(pipeline, capsys):
    for command in ("push", "pull", "check"):
        assert sync.main([command]) == 1
        assert "export it in ~/.bashrc" in capsys.readouterr().err


def test_failures_never_print_the_url(pipeline, monkeypatch, capsys):
    run, _ = pipeline
    run.run()
    monkeypatch.setattr(config, "SUPABASE_DB_URL", UNREACHABLE)
    db.reset_engines()
    for command in ("push", "check"):
        assert sync.main([command]) == 1
        out = capsys.readouterr()
        text = out.out + out.err
        assert "failed" in text
        for secret in (PASSWORD, "abcdefghijklmnop", "nonexistent-socket-dir"):
            assert secret not in text, f"{command} printed part of the URL"
