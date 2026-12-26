import os
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from starlette.testclient import TestClient

from reviewpilot.api import create_app
from reviewpilot.storage import repositories

SECRET = "fixture-only-webhook-secret"
REPO_ID = 9_000_000_011
INSTALLATION_ID = 8_000_000_023


@pytest.fixture(scope="session")
def database_url():
    configured_url = os.environ.get("REVIEWPILOT_TEST_DATABASE_URL")
    if not configured_url:
        pytest.fail("Set REVIEWPILOT_TEST_DATABASE_URL to a local PostgreSQL maintenance database")
    url = make_url(configured_url)
    if url.drivername != "postgresql+psycopg" or url.host not in {"localhost", "127.0.0.1", "::1"}:
        pytest.fail("The test database URL must use PostgreSQL with Psycopg on loopback")
    name = f"reviewpilot_test_{uuid4().hex}"
    admin = create_engine(url, isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            conn.execute(text(f'CREATE DATABASE "{name}"'))
        try:
            test_url = url.set(database=name).render_as_string(hide_password=False)
            with pytest.MonkeyPatch.context() as patch:
                patch.setenv("REVIEWPILOT_DATABASE_URL", test_url)
                config = Config("alembic.ini")
                command.upgrade(config, "head")
                command.check(config)
                command.downgrade(config, "base")
                command.upgrade(config, "head")
            yield test_url
        finally:
            with admin.connect() as conn:
                conn.execute(text(f'DROP DATABASE "{name}" WITH (FORCE)'))
    finally:
        admin.dispose()


@pytest.fixture
def db(database_url):
    engine = create_engine(database_url, connect_args={"options": "-c timezone=UTC"})
    with engine.begin() as conn:
        conn.execute(
            text(
                "TRUNCATE publications, review_threads, pr_leases, jobs, deliveries, "
                "pull_requests, repositories, calls, remote_quota, webhook_retries"
            )
        )
        conn.execute(
            repositories.insert().values(
                repo_id=REPO_ID,
                installation_id=INSTALLATION_ID,
                owner="sandbox",
                name="demo",
                enabled=True,
                public=True,
            )
        )
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def client(db, database_url):
    with TestClient(create_app(database_url, SECRET), base_url="https://testserver") as client:
        yield client
