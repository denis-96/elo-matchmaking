"""PostgreSQL connection helpers built on psycopg3."""

from __future__ import annotations

import os
from collections.abc import Generator
from contextlib import contextmanager

import psycopg
from psycopg.rows import dict_row

DEFAULT_DATABASE_URL = "postgresql://postgres:postgres@127.0.0.1:5432/elo_matchmaking"


def get_database_url() -> str:
    """Return DATABASE_URL from environment or the local PostgreSQL 16 default."""
    return os.getenv("DATABASE_URL", DEFAULT_DATABASE_URL)


def connect_db(
    dsn: str | None = None,
    *,
    autocommit: bool = False,
) -> psycopg.Connection:
    """Open a raw psycopg3 connection returning dictionary rows."""
    kwargs: dict[str, object] = {
        "autocommit": autocommit,
        "row_factory": dict_row,
    }
    search_path = os.getenv("DB_SEARCH_PATH")
    if search_path:
        kwargs["options"] = f"-c search_path={search_path}"
    return psycopg.connect(dsn or get_database_url(), **kwargs)


@contextmanager
def get_connection(
    dsn: str | None = None,
    *,
    autocommit: bool = False,
) -> Generator[psycopg.Connection, None, None]:
    """Context manager yielding a psycopg3 connection (commits on clean exit, rolls back on error)."""
    conn = connect_db(dsn=dsn, autocommit=autocommit)
    try:
        yield conn
        if not autocommit and conn.info.transaction_status != psycopg.pq.TransactionStatus.IDLE:
            conn.commit()
    except Exception:
        if not autocommit and not conn.closed:
            conn.rollback()
        raise
    finally:
        if not conn.closed:
            conn.close()


def get_db_dependency() -> Generator[psycopg.Connection, None, None]:
    """FastAPI dependency yielding a managed database connection."""
    with get_connection() as conn:
        yield conn
