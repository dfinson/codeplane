"""Project persistence — the sole store for repo-path membership (AD-5)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, NamedTuple

from sqlalchemy import delete, exists, func, select, text

from backend.models.db import (
    DecisionRow,
    JobRow,
    ProjectRow,
    TaskLinkRow,
    TrackerLinkRow,
)
from backend.models.domain import GLOBAL_PROJECT_ID, GLOBAL_PROJECT_NAME, Project, ProjectMembershipImpact
from backend.persistence.repository import BaseRepository
from backend.services.project.repo_membership import (
    normalize_repo_path,
    parse_project_repo_paths,
    resolve_matching_project_id,
)

if TYPE_CHECKING:
    import builtins

ACTIVE_JOB_STATES = ("preparing", "queued", "running", "waiting_for_approval", "review")


class _ForeignKey(NamedTuple):
    child: str
    column: str
    parent_column: str
    on_delete: str
    nullable: bool


class ProjectJobCounts:
    """Job status counts and last activity for one persisted Project owner.

    Bucket boundaries mirror the frontend classifier
    (``frontend/src/store/selectors.ts``): active = preparing/queued/running;
    awaiting = waiting_for_approval/review/unresolved completed; failed = failed.
    """

    __slots__ = ("active", "awaiting", "failed", "last_activity")

    def __init__(self) -> None:
        self.active = 0
        self.awaiting = 0
        self.failed = 0
        self.last_activity: datetime | None = None


class ProjectRepository(BaseRepository):
    """Database access for Project records."""

    @staticmethod
    def _to_domain(row: ProjectRow) -> Project:
        return Project(
            id=row.id,
            name=row.name,
            repo_paths=parse_project_repo_paths(row.repo_paths),
            created_at=row.created_at,
            updated_at=row.updated_at,
        )

    async def create(self, project_id: str, name: str, repo_paths: builtins.list[str]) -> Project:
        """Insert a new Project row."""
        now = datetime.now(UTC)
        row = ProjectRow(
            id=project_id,
            name=name,
            repo_paths=json.dumps(repo_paths),
            created_at=now,
            updated_at=now,
        )
        self._session.add(row)
        await self._session.flush()
        return self._to_domain(row)

    async def get(self, project_id: str) -> Project | None:
        """Get a single Project by ID."""
        stmt = select(ProjectRow).where(ProjectRow.id == project_id)
        result = await self._session.execute(stmt)
        row = result.scalar_one_or_none()
        return self._to_domain(row) if row else None

    async def list(self) -> builtins.list[Project]:
        """List all Projects, ordered by creation time."""
        stmt = select(ProjectRow).where(ProjectRow.id != GLOBAL_PROJECT_ID).order_by(ProjectRow.created_at)
        result = await self._session.execute(stmt)
        return [self._to_domain(row) for row in result.scalars().all()]

    async def find_by_repo_path(self, repo_path: str) -> Project | None:
        """Return the sole owning Project for ``repo_path``, if unambiguous.

        Mirrors the "refuse to guess" contract of ``resolve_matching_project_id``:
        if more than one Project claims membership of the same repo path, this
        returns ``None`` rather than picking one arbitrarily.
        """
        normalized_repo = normalize_repo_path(repo_path)
        matches = [
            project
            for project in await self.list()
            if any(normalize_repo_path(path) == normalized_repo for path in project.repo_paths)
        ]
        return matches[0] if len(matches) == 1 else None

    async def resolve_project_id_for_repo_path(self, repo_path: str) -> str | None:
        """Return the sole owning Project ID for ``repo_path``, if unambiguous."""
        result = await self._session.execute(
            select(ProjectRow.id, ProjectRow.repo_paths).where(ProjectRow.id != GLOBAL_PROJECT_ID)
        )
        return resolve_matching_project_id(repo_path, result.all())

    async def list_all_repo_paths(self, exclude_project_id: str | None = None) -> dict[str, str]:
        """Return a mapping of ``repo_path -> project_id`` across all Projects.

        Used by the service layer to enforce NFR5 (a repo belongs to at most
        one explicit Project). ``exclude_project_id`` omits a given Project's
        own rows, so updating a Project's own repo membership doesn't
        conflict with itself.
        """
        stmt = select(ProjectRow).where(ProjectRow.id != GLOBAL_PROJECT_ID)
        if exclude_project_id is not None:
            stmt = stmt.where(ProjectRow.id != exclude_project_id)
        result = await self._session.execute(stmt)
        mapping: dict[str, str] = {}
        for row in result.scalars().all():
            for path in parse_project_repo_paths(row.repo_paths):
                mapping[path] = row.id
        return mapping

    async def ensure_global(self, repo_path: str) -> Project:
        """Return the reserved global Project, creating it on first use with ``repo_path``."""
        existing = await self.get(GLOBAL_PROJECT_ID)
        if existing is not None:
            if existing.repo_paths != [repo_path]:
                return await self.update(GLOBAL_PROJECT_ID, repo_paths=[repo_path]) or existing
            return existing
        return await self.create(GLOBAL_PROJECT_ID, GLOBAL_PROJECT_NAME, [repo_path])

    async def update(
        self,
        project_id: str,
        name: str | None = None,
        repo_paths: builtins.list[str] | None = None,
    ) -> Project | None:
        """Update a Project's name and/or repo membership. Returns None if not found."""
        stmt = select(ProjectRow).where(ProjectRow.id == project_id)
        result = await self._session.execute(stmt)
        row = result.scalar_one_or_none()
        if row is None:
            return None
        if name is not None:
            row.name = name
        if repo_paths is not None:
            row.repo_paths = json.dumps(repo_paths)
        row.updated_at = datetime.now(UTC)
        await self._session.flush()
        return self._to_domain(row)

    async def active_job_count(self, project_id: str) -> int:
        """Count jobs in the Project that are still running or waiting on someone."""
        count = await self._session.scalar(
            select(func.count())
            .select_from(JobRow)
            .where(JobRow.project_id == project_id, JobRow.state.in_(ACTIVE_JOB_STATES))
        )
        return int(count or 0)

    async def delete(self, project_id: str) -> bool:
        """Delete a Project and every row that depends on it, in the current transaction.

        Walks the live SQLite foreign-key graph instead of a hand-kept table list, so a
        table added later cannot make Project deletion fail. Nullable references are
        cleared; required references are deleted together with their own dependents.
        """
        await self._session.flush()
        graph = await self._foreign_key_graph()
        await self._purge(graph, "projects", "id", [project_id])
        result = await self._session.execute(delete(ProjectRow).where(ProjectRow.id == project_id))
        await self._session.flush()
        return bool(getattr(result, "rowcount", 0))

    async def _foreign_key_graph(self) -> dict[str, builtins.list[_ForeignKey]]:
        """Map each parent table to the single-column foreign keys that reference it."""
        tables = (
            (
                await self._session.execute(
                    text("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")
                )
            )
            .scalars()
            .all()
        )
        graph: dict[str, list[_ForeignKey]] = {}
        for child in tables:
            fks = (await self._session.execute(text(f'PRAGMA foreign_key_list("{child}")'))).mappings().all()
            if not fks:
                continue
            groups: dict[int, list[Any]] = {}
            for fk in fks:
                groups.setdefault(int(fk["id"]), []).append(fk)
            nullable = {
                str(col["name"]): not col["notnull"] and not col["pk"]
                for col in (await self._session.execute(text(f'PRAGMA table_info("{child}")'))).mappings()
            }
            for group in groups.values():
                if len(group) != 1:
                    continue
                fk = group[0]
                graph.setdefault(str(fk["table"]), []).append(
                    _ForeignKey(
                        child=str(child),
                        column=str(fk["from"]),
                        parent_column=str(fk["to"] or "id"),
                        on_delete=str(fk["on_delete"]).upper(),
                        nullable=nullable.get(str(fk["from"]), False),
                    )
                )
        return graph

    async def _purge(
        self,
        graph: dict[str, builtins.list[_ForeignKey]],
        table: str,
        column: str,
        values: builtins.list[Any],
        depth: int = 0,
    ) -> None:
        """Clear or delete rows referencing ``table.column`` IN ``values``, dependents first."""
        if not values or depth > 16:
            return
        params = {f"v{i}": value for i, value in enumerate(values)}
        placeholders = ", ".join(f":v{i}" for i in range(len(values)))
        for fk in graph.get(table, []):
            if fk.parent_column != column or fk.on_delete == "SET NULL":
                continue
            where = f'"{fk.column}" IN ({placeholders})'
            if fk.on_delete != "CASCADE" and fk.nullable:
                await self._session.execute(text(f'UPDATE "{fk.child}" SET "{fk.column}" = NULL WHERE {where}'), params)
                continue
            for referenced in sorted({ref.parent_column for ref in graph.get(fk.child, [])}):
                child_values = (
                    (
                        await self._session.execute(
                            text(f'SELECT DISTINCT "{referenced}" FROM "{fk.child}" WHERE {where}'), params
                        )
                    )
                    .scalars()
                    .all()
                )
                await self._purge(graph, fk.child, referenced, [v for v in child_values if v is not None], depth + 1)
            if fk.on_delete != "CASCADE":
                await self._session.execute(text(f'DELETE FROM "{fk.child}" WHERE {where}'), params)

    async def membership_impact(
        self,
        project_id: str,
        removed_repo_paths: builtins.list[str],
    ) -> ProjectMembershipImpact:
        """Count work that would be affected by removing member repositories."""
        if not removed_repo_paths:
            return ProjectMembershipImpact()

        active_jobs = await self._session.scalar(
            select(func.count())
            .select_from(JobRow)
            .where(JobRow.repo.in_(removed_repo_paths), JobRow.state.in_(ACTIVE_JOB_STATES))
        )
        all_jobs = await self._session.scalar(
            select(func.count()).select_from(JobRow).where(JobRow.repo.in_(removed_repo_paths))
        )
        task_links = await self._session.scalar(
            select(func.count())
            .select_from(TaskLinkRow)
            .where(TaskLinkRow.project_id == project_id, TaskLinkRow.repo_path.in_(removed_repo_paths))
        )
        tracker_links = await self._session.scalar(
            select(func.count()).select_from(TrackerLinkRow).where(TrackerLinkRow.project_id == project_id)
        )
        active_count = int(active_jobs or 0)
        return ProjectMembershipImpact(
            active_job_count=active_count,
            historical_job_count=max(0, int(all_jobs or 0) - active_count),
            task_link_count=int(task_links or 0),
            tracker_link_count=int(tracker_links or 0),
        )

    async def job_counts_by_project(self, project_ids: builtins.list[str]) -> dict[str, ProjectJobCounts]:
        """Count persisted owners, including pending decisions on archived Jobs."""
        if not project_ids:
            return {}
        pending = exists(
            select(DecisionRow.id).where(
                DecisionRow.job_id == JobRow.id,
                DecisionRow.resolution.is_(None),
            )
        )
        stmt = select(
            JobRow.project_id,
            JobRow.state,
            JobRow.resolution,
            JobRow.updated_at,
            JobRow.archived_at,
            pending,
        ).where(JobRow.project_id.in_(project_ids))
        result = await self._session.execute(stmt)
        counts: dict[str, ProjectJobCounts] = {}
        for project_id, state, resolution, updated_at, archived_at, has_pending in result.all():
            bucket = counts.setdefault(project_id, ProjectJobCounts())
            if has_pending:
                bucket.awaiting += 1
            elif archived_at is not None:
                pass
            elif state in ("preparing", "queued", "running"):
                bucket.active += 1
            elif state in ("waiting_for_approval", "review") or (
                state == "completed" and (not resolution or resolution == "unresolved")
            ):
                bucket.awaiting += 1
            elif state == "failed":
                bucket.failed += 1
            if bucket.last_activity is None or updated_at > bucket.last_activity:
                bucket.last_activity = updated_at
        return counts
