import os
from collections.abc import Iterator

import pytest
from sqlalchemy.orm import Session
from starlette.testclient import TestClient

from app.db.session import engine, get_db
from app.main import app


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def db_client() -> Iterator[TestClient]:
    """API client on a rolled-back transaction of the PostGIS test database."""
    if os.getenv("RUN_DB_TESTS") != "1":
        pytest.skip("PostgreSQL/PostGIS integration tests are disabled")
    if not engine.url.database.endswith("_test"):
        pytest.fail("Integration tests require a *_test database")
    with engine.connect() as connection:
        transaction = connection.begin()

        def override_db() -> Iterator[Session]:
            with Session(bind=connection, join_transaction_mode="create_savepoint") as session:
                yield session

        app.dependency_overrides[get_db] = override_db
        try:
            with TestClient(app) as client:
                yield client
        finally:
            app.dependency_overrides.clear()
            transaction.rollback()
