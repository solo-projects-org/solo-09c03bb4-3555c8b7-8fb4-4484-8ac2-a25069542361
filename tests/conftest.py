"""Pytest fixtures: isolated SQLite DB + FastAPI TestClient."""
from __future__ import annotations

import os
import tempfile

import pytest

_tmp = tempfile.TemporaryDirectory()
_db = os.path.join(_tmp.name, "test_crps.db")
os.environ["CRPS_DB_PATH"] = _db
os.environ["DATA_DIR"] = _tmp.name

from fastapi.testclient import TestClient  # noqa: E402

from app import database as db  # noqa: E402
from app.main import app  # noqa: E402


@pytest.fixture(scope="session")
def client() -> TestClient:
    db.init_db()
    with TestClient(app) as c:
        yield c


@pytest.fixture(autouse=True)
def clean_db():
    # Each test starts from an empty schema.
    conn = db.get_connection()
    try:
        conn.execute("DELETE FROM observations")
        conn.execute("DELETE FROM observation_batches")
        conn.execute("DELETE FROM forecasts")
        conn.commit()
    finally:
        conn.close()
    yield
