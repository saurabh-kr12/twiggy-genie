from collections.abc import Generator

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from app.config import settings


def normalize_pg_url(url: str) -> str:
    """Force SQLAlchemy to use psycopg v3 even when Neon gives postgresql://."""
    if url.startswith("postgres://"):
        return url.replace("postgres://", "postgresql+psycopg://", 1)
    if url.startswith("postgresql://"):
        return url.replace("postgresql://", "postgresql+psycopg://", 1)
    return url

def create_direct_engine(url: str | None = None) -> Engine:
    """Direct (non-pooler) engine for DDL, seeding, and transactional pytest."""
    target = url or settings.direct_database_url or settings.database_url
    return create_engine(
        normalize_pg_url(target),
        connect_args={"prepare_threshold": None},
        pool_pre_ping=True,
    )

engine_kwargs: dict = {
    # Disable psycopg3 client-side prepared statements so PgBouncer transaction
    # pooling never hits stale/duplicate statement plans after schema edits.
    "connect_args": {"prepare_threshold": None},
    "pool_pre_ping": True,
}
if settings.use_null_pool:
    # Let Neon's PgBouncer pool connections; serverless functions should not hold idle pools.
    engine_kwargs["poolclass"] = NullPool

engine = create_engine(normalize_pg_url(settings.database_url), **engine_kwargs)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()