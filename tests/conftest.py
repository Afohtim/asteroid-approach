"""Shared fixtures. Database tests need a PostgreSQL database called asteroid_test.

Each database test works in its own temporary schema, which is removed afterwards.
"""

import os
import uuid
from pathlib import Path

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

import cad_api

SCHEMA_FILE = Path(__file__).parent.parent / "schema.sql"
TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql://localhost/asteroid_test"
)


@pytest.fixture(autouse=True)
def no_live_api(monkeypatch):
    def blocked(*args, **kwargs):
        pytest.fail("a test tried to call the live API")

    monkeypatch.setattr(cad_api, "urlopen", blocked)


@pytest.fixture
def database_url():
    """Connection details that lead to a new, empty schema."""
    name = f"test_{uuid.uuid4().hex}"
    identifier = sql.Identifier(name)
    with psycopg.connect(TEST_DATABASE_URL, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE SCHEMA {}").format(identifier))
        try:
            yield make_conninfo(TEST_DATABASE_URL, options=f"-c search_path={name}")
        finally:
            admin.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(identifier))


@pytest.fixture
def connect(database_url):
    connections = []

    def _connect():
        connections.append(psycopg.connect(database_url))
        return connections[-1]

    yield _connect
    for conn in connections:
        conn.close()


@pytest.fixture
def conn(connect):
    conn = connect()
    conn.execute(SCHEMA_FILE.read_text())
    conn.commit()
    return conn
