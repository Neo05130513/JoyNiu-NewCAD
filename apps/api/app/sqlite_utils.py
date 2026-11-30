"""Shared SQLite connection helper with consistent WAL, timeout, and FK PRAGMAs."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import sqlite3
from typing import Any, Iterator


_UNSET = object()


def _is_memory_database(database: str | Path) -> bool:
    text = str(database)
    return text == ":memory:" or text.startswith("file::memory:")


def open_sqlite(
    database: str | Path,
    *,
    timeout: float = 15.0,
    check_same_thread: bool = True,
    isolation_level: Any = _UNSET,
    row_factory: Any = None,
    read_only: bool = False,
) -> sqlite3.Connection:
    """Open a SQLite connection configured for concurrent single-node safety."""

    kwargs: dict[str, Any] = {
        "timeout": timeout,
        "check_same_thread": check_same_thread,
    }
    if isolation_level is not _UNSET:
        kwargs["isolation_level"] = isolation_level

    if read_only:
        if _is_memory_database(database):
            raise ValueError("Cannot open an in-memory SQLite database in read-only URI mode")
        uri = Path(database).expanduser().resolve(strict=True).as_uri() + "?mode=ro"
        connection = sqlite3.connect(uri, uri=True, **kwargs)
        connection.execute(f"PRAGMA busy_timeout = {max(1000, int(timeout * 1000))}")
        connection.execute("PRAGMA query_only = ON")
        if row_factory is not None:
            connection.row_factory = row_factory
        return connection

    connection = sqlite3.connect(str(database), **kwargs)
    if row_factory is not None:
        connection.row_factory = row_factory
    connection.execute("PRAGMA foreign_keys = ON")
    if not _is_memory_database(database):
        connection.execute(f"PRAGMA busy_timeout = {max(1000, int(timeout * 1000))}")
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA synchronous = NORMAL")
    return connection


@contextmanager
def sqlite_session(
    database: str | Path,
    *,
    timeout: float = 15.0,
    check_same_thread: bool = True,
    isolation_level: Any = _UNSET,
    row_factory: Any = None,
    read_only: bool = False,
) -> Iterator[sqlite3.Connection]:
    """Open, commit/rollback, and deterministically close a SQLite connection."""

    connection = open_sqlite(
        database,
        timeout=timeout,
        check_same_thread=check_same_thread,
        isolation_level=isolation_level,
        row_factory=row_factory,
        read_only=read_only,
    )
    try:
        with connection:
            yield connection
    finally:
        connection.close()
