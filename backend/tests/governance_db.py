"""Build a migrated-shape data.db for governance tests (migration 0096 keeps the ledger there)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import create_engine, event

from backend.models.db import Base, JobRow, ProjectRow

if TYPE_CHECKING:
    from pathlib import Path

_NOW = datetime(2026, 1, 1, tzinfo=UTC)
_PROJECT_ID = "governance-tests"


def _filler(column: Any) -> object:
    try:
        python_type = column.type.python_type
    except NotImplementedError:
        return "x"
    if python_type is bool:
        return False
    if python_type in (int, float):
        return python_type(0)
    if python_type is datetime:
        return _NOW
    return "x"


def application_db(directory: Path, *job_ids: str, state: str = "succeeded") -> Path:
    """Create ``directory/data.db`` from the ORM metadata and insert terminal ``jobs`` rows."""
    path = directory / "data.db"
    engine = create_engine(f"sqlite:///{path}")
    event.listen(engine, "connect", lambda connection, _record: connection.execute("PRAGMA foreign_keys=ON"))
    try:
        Base.metadata.create_all(engine)
        if job_ids:
            insert_jobs(path, *job_ids, state=state)
    finally:
        engine.dispose()
    return path


def insert_jobs(path: Path, *job_ids: str, state: str = "succeeded") -> None:
    """Insert ``jobs`` rows, filling required columns governance does not read."""
    table = JobRow.__table__
    engine = create_engine(f"sqlite:///{path}")
    try:
        with engine.begin() as connection:
            connection.execute(
                ProjectRow.__table__.insert()
                .prefix_with("OR IGNORE")
                .values(id=_PROJECT_ID, name="governance-tests", repo_paths="[]", created_at=_NOW, updated_at=_NOW)
            )
            existing = {row[0] for row in connection.exec_driver_sql("SELECT id FROM jobs").all()}
            for job_id in job_ids:
                if job_id in existing:
                    continue
                values: dict[str, object] = {
                    "id": job_id,
                    "state": state,
                    "project_id": _PROJECT_ID,
                    "repo": "/repo",
                    "base_ref": "main",
                }
                for column in table.columns:
                    if column.name not in values and not column.nullable and column.server_default is None:
                        values[column.name] = (
                            column.default.arg
                            if column.default is not None and not callable(column.default.arg)
                            else _filler(column)
                        )
                connection.execute(table.insert().values(**values))
    finally:
        engine.dispose()
