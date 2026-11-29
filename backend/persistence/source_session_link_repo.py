"""Persistence for links from external agent sessions to the CodePlane records they produced."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import delete, func, select, text, update

from backend.models.db import Base, SourceSessionLinkRow
from backend.persistence.repository import BaseRepository

if TYPE_CHECKING:
    from sqlalchemy import Column, ForeignKey, Table

_BATCH = 400


@dataclass(frozen=True, slots=True)
class SourceSessionLink:
    source_system: str
    source_id: str
    target_kind: str
    target_id: str
    run_id: str
    job_id: str | None = None
    source_updated_at: datetime | None = None
    transcript_records: int = 0
    transcript_prefix_sha256: str | None = None
    detail: str | None = None


class SourceSessionLinkRepository(BaseRepository):
    """Database access for ``source_session_links``."""

    @staticmethod
    def _to_domain(row: SourceSessionLinkRow) -> SourceSessionLink:
        return SourceSessionLink(
            source_system=row.source_system,
            source_id=row.source_id,
            target_kind=row.target_kind,
            target_id=row.target_id,
            run_id=row.run_id,
            job_id=row.job_id,
            source_updated_at=(
                row.source_updated_at.replace(tzinfo=UTC)
                if row.source_updated_at is not None and row.source_updated_at.tzinfo is None
                else row.source_updated_at
            ),
            transcript_records=row.transcript_records,
            transcript_prefix_sha256=row.transcript_prefix_sha256,
            detail=row.detail,
        )

    async def get(self, source_system: str, source_id: str, target_kind: str) -> SourceSessionLink | None:
        stmt = select(SourceSessionLinkRow).where(
            SourceSessionLinkRow.source_system == source_system,
            SourceSessionLinkRow.source_id == source_id,
            SourceSessionLinkRow.target_kind == target_kind,
        )
        row = (await self._session.execute(stmt)).scalar_one_or_none()
        return self._to_domain(row) if row else None

    async def list_for_system(self, source_system: str) -> list[SourceSessionLink]:
        stmt = (
            select(SourceSessionLinkRow)
            .where(SourceSessionLinkRow.source_system == source_system)
            .order_by(SourceSessionLinkRow.created_at, SourceSessionLinkRow.id)
        )
        return [self._to_domain(row) for row in (await self._session.execute(stmt)).scalars().all()]

    async def add(self, link: SourceSessionLink) -> SourceSessionLink:
        self._session.add(
            SourceSessionLinkRow(
                id=str(uuid.uuid4()),
                source_system=link.source_system,
                source_id=link.source_id,
                target_kind=link.target_kind,
                target_id=link.target_id,
                job_id=link.job_id,
                run_id=link.run_id,
                source_updated_at=link.source_updated_at,
                transcript_records=link.transcript_records,
                transcript_prefix_sha256=link.transcript_prefix_sha256,
                detail=link.detail,
                created_at=datetime.now(UTC),
            )
        )
        await self._session.flush()
        return link

    async def update_progress(
        self,
        source_system: str,
        source_id: str,
        target_kind: str,
        *,
        transcript_records: int,
        transcript_prefix_sha256: str | None,
        source_updated_at: datetime | None,
    ) -> None:
        """Record how far a later import consumed the source. ``run_id`` keeps naming
        the run that created the target, so rollback by run stays well defined."""
        stmt = (
            update(SourceSessionLinkRow)
            .where(
                SourceSessionLinkRow.source_system == source_system,
                SourceSessionLinkRow.source_id == source_id,
                SourceSessionLinkRow.target_kind == target_kind,
            )
            .values(
                transcript_records=transcript_records,
                transcript_prefix_sha256=transcript_prefix_sha256,
                source_updated_at=source_updated_at,
            )
        )
        result = await self._session.execute(stmt)
        if result.rowcount != 1:  # type: ignore[attr-defined]
            raise LookupError(f"No {target_kind} link for {source_system}:{source_id}")

    async def delete_run(self, source_system: str, run_id: str) -> RunDeletion:
        """Delete every job, chat and unreferenced project one import run created.

        Dependent rows are found from the foreign keys in the SQLAlchemy metadata
        and deleted leaf-first, so the walk follows schema changes without a
        hand-kept table list. It refuses to run when a job outside the run is a
        child of a run job, or when a table unknown to the metadata references a
        table the walk deletes from and holds rows.
        """
        links = [
            link
            for link in await self.list_for_system(source_system)
            if link.run_id == run_id and link.target_kind in {"job", "chat", "project"}
        ]
        job_ids = sorted({link.target_id for link in links if link.target_kind == "job"})
        chat_ids = sorted({link.target_id for link in links if link.target_kind == "chat"})
        project_ids = sorted({link.target_id for link in links if link.target_kind == "project"})
        await self._refuse_unknown_references()
        jobs = Base.metadata.tables["jobs"]
        if job_ids:
            outside = await self._session.scalar(
                select(func.count())
                .select_from(jobs)
                .where(jobs.c.parent_job_id.in_(job_ids), jobs.c.id.not_in(job_ids))
            )
            if outside:
                raise RollbackRefusedError(f"{outside} job(s) outside run {run_id} are children of its jobs")
        deleted: dict[str, int] = {}
        await self._delete_where(jobs.c.id, job_ids, deleted)
        await self._delete_where(Base.metadata.tables["chats"].c.id, chat_ids, deleted)
        kept: list[str] = []
        removable: list[str] = []
        for project_id in project_ids:
            (kept if await self._project_referenced(project_id) else removable).append(project_id)
        await self._delete_where(Base.metadata.tables["projects"].c.id, removable, deleted)
        result = await self._session.execute(
            delete(SourceSessionLinkRow).where(
                SourceSessionLinkRow.source_system == source_system, SourceSessionLinkRow.run_id == run_id
            )
        )
        deleted["source_session_links"] = deleted.get("source_session_links", 0) + (result.rowcount or 0)  # type: ignore[attr-defined]
        await self._session.flush()
        return RunDeletion(deleted=deleted, kept_projects=kept)

    async def _delete_where(self, column: Column[Any], values: list[Any], deleted: dict[str, int]) -> None:
        """Delete rows of ``column.table`` whose ``column`` is in ``values``, dependents first."""
        table = column.table
        for start in range(0, len(values), _BATCH):
            chunk = values[start : start + _BATCH]
            for fk in _references_to(table):
                if (fk.ondelete or "").upper() == "SET NULL":
                    continue
                referenced = list(
                    (await self._session.execute(select(fk.column).where(column.in_(chunk)))).scalars().all()
                )
                referenced = [value for value in referenced if value is not None]
                if referenced:
                    await self._delete_where(fk.parent, referenced, deleted)
            result = await self._session.execute(delete(table).where(column.in_(chunk)))
            if result.rowcount:  # type: ignore[attr-defined]
                deleted[table.name] = deleted.get(table.name, 0) + result.rowcount  # type: ignore[attr-defined]

    async def _project_referenced(self, project_id: str) -> bool:
        for table in Base.metadata.tables.values():
            if table.name == "projects" or "project_id" not in table.c:
                continue
            column = table.c.project_id
            fk = next(iter(column.foreign_keys), None)
            if fk is not None and (fk.ondelete or "").upper() == "SET NULL":
                continue
            if await self._session.scalar(select(func.count()).select_from(table).where(column == project_id)):
                return True
        return False

    async def _refuse_unknown_references(self) -> None:
        known = set(Base.metadata.tables)
        names = (await self._session.execute(text("SELECT name FROM sqlite_master WHERE type = 'table'"))).scalars()
        for name in [n for n in names if n not in known and not n.startswith("sqlite_")]:
            quoted = name.replace('"', '""')
            fks = (await self._session.execute(text(f'PRAGMA foreign_key_list("{quoted}")'))).all()
            if not any(row[2] in known for row in fks):
                continue
            if await self._session.scalar(text(f'SELECT COUNT(*) FROM "{quoted}"')):
                raise RollbackRefusedError(f"table {name} is not in the schema metadata and references it")


def _references_to(table: Table) -> list[ForeignKey]:
    return [fk for other in Base.metadata.tables.values() for fk in other.foreign_keys if fk.column.table is table]


class RollbackRefusedError(RuntimeError):
    """A run cannot be rolled back without deleting rows it did not create."""


@dataclass(frozen=True)
class RunDeletion:
    deleted: dict[str, int]
    kept_projects: list[str]
