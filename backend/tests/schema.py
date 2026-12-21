"""Fast ORM schema creation for test databases.

``Base.metadata.create_all`` re-compiles and probes 68 tables and their indexes on every
call. Tests build a fresh database per test, so the DDL is rendered once per process
and replayed with ``executescript``.
"""

from __future__ import annotations

import re
import sqlite3
from functools import cache
from typing import TYPE_CHECKING

from sqlalchemy import create_engine

from backend.models.db import Base

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncConnection


_CREATE = re.compile(r"^CREATE (UNIQUE INDEX|TABLE|INDEX|VIEW|TRIGGER) ", re.IGNORECASE)


@cache
def _schema_script(table_names: tuple[str, ...]) -> str:
    del table_names  # cache key only: invalidates the script if the metadata gains tables
    template = sqlite3.connect(":memory:")
    engine = create_engine("sqlite://", creator=lambda: template)
    try:
        Base.metadata.create_all(engine)
        rows = template.execute(
            "SELECT sql FROM sqlite_master WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%' ORDER BY rowid"
        ).fetchall()
    finally:
        engine.dispose()
        template.close()
    # IF NOT EXISTS mirrors create_all's checkfirst, so reopening a file database is a no-op.
    return "\n".join(_CREATE.sub(r"CREATE \1 IF NOT EXISTS ", sql) + ";" for (sql,) in rows)


async def create_schema(connection: AsyncConnection) -> None:
    """Create every ``Base.metadata`` table on an aiosqlite connection."""
    script = _schema_script(tuple(Base.metadata.tables))
    raw = await connection.get_raw_connection()
    await raw.driver_connection.executescript(script)
