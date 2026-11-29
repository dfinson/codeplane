"""Persistence for versioned job stories (``job_story_versions``).

Stories are append-only: each generation inserts the next version for its
job, and the highest version is the current story. ``jobs.story_refresh_requested_at``
marks the current story stale so the background drain loop appends a new one.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import exists, func, select, update

from backend.models.db import JobRow, JobStoryVersionRow, TrailNodeRow
from backend.models.domain import StoryVersion
from backend.persistence.repository import BaseRepository

if TYPE_CHECKING:
    from collections.abc import Collection

_STORY_READY_STATES = ("review", "completed")


class StoryVersionRepository(BaseRepository):
    """Database access for job story versions."""

    @staticmethod
    def _to_domain(row: JobStoryVersionRow) -> StoryVersion:
        return StoryVersion(
            id=row.id,
            job_id=row.job_id,
            version=row.version,
            story=cast("dict[str, Any]", json.loads(row.story_json)),
            model=row.model,
            created_at=row.created_at,
        )

    async def latest(self, job_id: str) -> StoryVersion | None:
        """Return the highest story version for a job."""
        stmt = (
            select(JobStoryVersionRow)
            .where(JobStoryVersionRow.job_id == job_id)
            .order_by(JobStoryVersionRow.version.desc())
            .limit(1)
        )
        row = (await self._session.execute(stmt)).scalar_one_or_none()
        return self._to_domain(row) if row else None

    async def get(self, job_id: str, version: int) -> StoryVersion | None:
        """Return one story version for a job."""
        stmt = select(JobStoryVersionRow).where(
            JobStoryVersionRow.job_id == job_id,
            JobStoryVersionRow.version == version,
        )
        row = (await self._session.execute(stmt)).scalar_one_or_none()
        return self._to_domain(row) if row else None

    async def list_versions(self, job_id: str) -> list[StoryVersion]:
        """Return every story version for a job, newest first."""
        stmt = (
            select(JobStoryVersionRow)
            .where(JobStoryVersionRow.job_id == job_id)
            .order_by(JobStoryVersionRow.version.desc())
        )
        return [self._to_domain(row) for row in (await self._session.execute(stmt)).scalars().all()]

    async def count(self, job_id: str) -> int:
        """Return how many story versions a job has."""
        stmt = select(func.count()).select_from(JobStoryVersionRow).where(JobStoryVersionRow.job_id == job_id)
        return int((await self._session.execute(stmt)).scalar_one())

    async def append(self, job_id: str, story: dict[str, Any], *, model: str | None = None) -> StoryVersion:
        """Insert the next story version for a job and clear its refresh request."""
        next_version_stmt = select(func.coalesce(func.max(JobStoryVersionRow.version), 0) + 1).where(
            JobStoryVersionRow.job_id == job_id
        )
        version = int((await self._session.execute(next_version_stmt)).scalar_one())
        row = JobStoryVersionRow(
            id=str(uuid.uuid4()),
            job_id=job_id,
            version=version,
            story_json=json.dumps(story),
            model=model,
            created_at=datetime.now(UTC),
        )
        self._session.add(row)
        await self._session.execute(update(JobRow).where(JobRow.id == job_id).values(story_refresh_requested_at=None))
        await self._session.flush()
        return self._to_domain(row)

    async def replace_story(self, version_id: str, story: dict[str, Any]) -> None:
        """Update a version's payload in place, e.g. to attach diff snippets.

        Enrichment does not change what was generated, so it does not mint a
        new version.
        """
        await self._session.execute(
            update(JobStoryVersionRow).where(JobStoryVersionRow.id == version_id).values(story_json=json.dumps(story))
        )
        await self._session.flush()

    async def refresh_requested(self, job_id: str) -> bool:
        """Return whether the job's current story has been marked stale."""
        stmt = select(JobRow.story_refresh_requested_at).where(JobRow.id == job_id)
        return (await self._session.execute(stmt)).scalar_one_or_none() is not None

    async def request_refresh(self, job_ids: Collection[str], *, only_stale_candidates: bool = False) -> int:
        """Mark jobs' stories stale so the drain loop appends a new version.

        With ``only_stale_candidates`` only review/completed jobs that already
        have a story and no outstanding request are marked (trail invalidation).
        Returns the number of jobs marked.
        """
        if not job_ids:
            return 0
        stmt = update(JobRow).where(JobRow.id.in_(list(job_ids)))
        if only_stale_candidates:
            stmt = stmt.where(
                JobRow.state.in_(_STORY_READY_STATES),
                JobRow.story_refresh_requested_at.is_(None),
                exists().where(JobStoryVersionRow.job_id == JobRow.id),
            )
        result = await self._session.execute(
            stmt.values(story_refresh_requested_at=datetime.now(UTC)).execution_options(synchronize_session=False)
        )
        await self._session.flush()
        return int(getattr(result, "rowcount", 0) or 0)

    async def jobs_needing_story(self, limit: int) -> list[str]:
        """Return review/completed jobs with trail data and no current story."""
        has_version = exists().where(JobStoryVersionRow.job_id == JobRow.id)
        stmt = (
            select(JobRow.id)
            .where(
                JobRow.state.in_(_STORY_READY_STATES),
                (~has_version) | JobRow.story_refresh_requested_at.is_not(None),
                exists().where(TrailNodeRow.job_id == JobRow.id),
            )
            .limit(limit)
        )
        return list((await self._session.execute(stmt)).scalars().all())
