"""The Supabase Storage path of `storage`, against a fake bucket.

No network: the bucket client is replaced by `FakeBucket`, which keeps objects
in a dict and mimics the three calls storage makes (`list`, `download`,
`upload`). The contract under test is the one CLAUDE.md states — reads
soft-fail, writes hard-fail, and `diagnose()` never echoes a credential.
"""

import io

import pandas as pd
import pytest

from backend import config, storage

KEY = "sb_secret_test_value_do_not_print"
URL = "https://project-ref-do-not-print.supabase.co"


class FakeBucket:
    def __init__(self, objects=None, fail=False):
        self.objects = dict(objects or {})
        self.fail = fail
        self.uploads = []

    def list(self, path=None, options=None):
        if self.fail:
            raise RuntimeError(f"boom with {KEY}")
        options = options or {}
        limit, offset = options.get("limit", 100), options.get("offset", 0)
        prefix = f"{path}/" if path else ""
        names = sorted(n[len(prefix):] for n in self.objects if n.startswith(prefix))
        rows = [{"name": n, "id": f"id-{n}"} for n in names]
        if not path:
            rows.insert(0, {"name": "some-folder", "id": None})  # folders have no id
        return rows[offset : offset + limit]

    def download(self, path):
        if self.fail or path not in self.objects:
            raise RuntimeError(f"not found, key {KEY}")
        return self.objects[path]

    def upload(self, path, payload, options=None):
        if self.fail:
            raise RuntimeError("new row violates row-level security policy")
        self.uploads.append((path, options))
        self.objects[path] = payload


def csv_bytes(df):
    return df.to_csv(index=False).encode()


@pytest.fixture
def bucket(monkeypatch, tmp_path):
    """Remote mode with a fake bucket; local secrets and files kept out of it."""
    fake = FakeBucket()
    monkeypatch.setattr(config, "SUPABASE_BUCKET", "tables")
    monkeypatch.setattr(config, "SUPABASE_PREFIX", "")
    monkeypatch.setattr(config, "SUPABASE_URL", URL)
    monkeypatch.setattr(config, "SUPABASE_KEY", KEY)
    monkeypatch.setattr(config, "SUPABASE_UPLOAD", False)
    monkeypatch.setattr(config, "FILE_FORMAT", "csv")
    monkeypatch.setattr(config, "TABLES_DIR", tmp_path / "tables")
    monkeypatch.setattr(storage, "_secret", lambda key: "")
    monkeypatch.setattr(storage, "_connection_secret", lambda key: "")
    monkeypatch.setattr(storage, "_STORE", fake)
    monkeypatch.setattr(storage, "_STORE_RESOLVED", True)
    return fake


def test_loads_a_table_from_the_bucket(bucket):
    bucket.objects["sales.csv"] = csv_bytes(pd.DataFrame({"a": [1, 2]}))
    assert storage.tables() == ["sales"]
    assert storage.load("sales")["a"].tolist() == [1, 2]
    assert storage.describe() == "supabase://tables"


def test_prefix_is_part_of_every_object_path(bucket, monkeypatch):
    monkeypatch.setattr(config, "SUPABASE_PREFIX", "dash")
    bucket.objects["dash/sales.csv"] = csv_bytes(pd.DataFrame({"a": [3]}))
    bucket.objects["elsewhere.csv"] = b"a\n9\n"
    assert storage.tables() == ["sales"]
    assert storage.load("sales")["a"].tolist() == [3]


def test_listing_pages_past_the_limit(bucket, monkeypatch):
    monkeypatch.setattr(storage, "LIST_PAGE", 3)
    for n in range(8):
        bucket.objects[f"t{n}.csv"] = b"a\n1\n"
    assert storage.tables() == [f"t{n}" for n in range(8)]


def test_reads_soft_fail(bucket):
    assert storage.load("missing").empty
    bucket.fail = True
    assert storage.tables() == []
    assert storage.load("anything").empty
    assert storage.load_figure("anything") is None


def test_no_upload_unless_switched_on(bucket):
    storage.save("sales", pd.DataFrame({"a": [1]}))
    assert bucket.uploads == []
    assert (config.TABLES_DIR / "sales.csv").exists()


def test_upload_replaces_with_content_type(bucket, monkeypatch):
    monkeypatch.setattr(config, "SUPABASE_UPLOAD", True)
    storage.save("sales", pd.DataFrame({"a": [1]}))
    path, options = bucket.uploads[0]
    assert path == "sales.csv"
    assert options["upsert"] == "true"
    assert options["content-type"] == "text/csv"
    assert pd.read_csv(io.BytesIO(bucket.objects["sales.csv"]))["a"].tolist() == [1]


def test_writes_hard_fail(bucket, monkeypatch):
    monkeypatch.setattr(config, "SUPABASE_UPLOAD", True)
    bucket.fail = True
    with pytest.raises(RuntimeError, match="Upload of sales.csv"):
        storage.save("sales", pd.DataFrame({"a": [1]}))


def test_upload_without_a_bucket_raises(bucket, monkeypatch):
    monkeypatch.setattr(config, "SUPABASE_UPLOAD", True)
    monkeypatch.setattr(config, "SUPABASE_BUCKET", "")
    with pytest.raises(RuntimeError, match="SUPABASE_BUCKET is empty"):
        storage.save("sales", pd.DataFrame({"a": [1]}))


def test_upload_all_pushes_tables_and_figures(bucket):
    config.TABLES_DIR.mkdir(parents=True)
    (config.TABLES_DIR / "sales.csv").write_bytes(b"a\n1\n")
    (config.TABLES_DIR / "trend.png").write_bytes(b"\x89PNG")
    (config.TABLES_DIR / ".gitkeep").write_bytes(b"")
    assert storage.upload_all() == ["sales.csv", "trend.png"]
    assert dict(bucket.uploads)["trend.png"]["content-type"] == "image/png"


def test_diagnose_never_echoes_credentials(bucket):
    for fail in (False, True):
        bucket.fail = fail
        report = "\n".join(storage.diagnose())
        assert KEY not in report and URL not in report
        assert "boom" not in report  # no library/exception text either
    assert "could not list the bucket" in report
