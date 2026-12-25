"""SQLite startup must never replace another database."""
import pytest


def test_sqlite_worker_refuses_existing_database(tmp_path, _revision_templates):
    existing = tmp_path / "existing.db"
    existing.write_bytes(b"existing database")
    with pytest.raises(FileExistsError):
        _revision_templates.seed_sqlite(existing)
    assert existing.read_bytes() == b"existing database"
