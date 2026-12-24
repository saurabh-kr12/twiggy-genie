from collections.abc import Generator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.db import create_direct_engine, get_db
from app.main import create_app
from app.mcp_server import set_mcp_db_override


@pytest.fixture(scope="session")
def db_engine():
    engine = create_direct_engine()
    yield engine
    engine.dispose()


@pytest.fixture()
def db_session(db_engine) -> Generator[Session, None, None]:
    """
    Wrap each test in an outer Postgres transaction. Even when app code calls
    db.commit(), SQLAlchemy commits only a SAVEPOINT; teardown rolls everything back.
    """
    connection = db_engine.connect()
    outer_tx = connection.begin()
    session = Session(bind=connection, join_transaction_mode="create_savepoint")
    try:
        yield session
    finally:
        session.close()
        outer_tx.rollback()
        connection.close()


@pytest.fixture()
def client(db_session: Session) -> Generator[TestClient, None, None]:
    test_app = create_app()

    def _override_get_db() -> Generator[Session, None, None]:
        yield db_session

    test_app.dependency_overrides[get_db] = _override_get_db
    set_mcp_db_override(db_session)
    try:
        with TestClient(test_app) as test_client:
            yield test_client
    finally:
        set_mcp_db_override(None)
        test_app.dependency_overrides.clear()