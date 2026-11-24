import pytest

from perfradar.storage import db


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    yield c
    c.close()


@pytest.fixture(autouse=True)
def _isolated_db(tmp_path, monkeypatch):
    monkeypatch.setenv("PERFRADAR_DB", str(tmp_path / "test.db"))
    monkeypatch.setenv("PERFRADAR_DATA", str(tmp_path / "data"))
