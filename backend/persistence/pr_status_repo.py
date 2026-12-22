"""Persistence for pull-request status observed on hosted jobs."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlalchemy import or_, select, update

from backend.models.db import JobRow
from backend.models.domain import PullRequestState
from backend.persistence.repository import BaseRepository

if TYPE_CHECKING:
    from datetime import datetime


@dataclass(frozen=True)
class PRTarget:
    job_id: str
    repo: str
    pr_url: str
    pr_state: str | None
    pr_checks: str | None
    pr_review_decision: str | None


class PRStatusRepository(BaseRepository):
    async def targets(self) -> list[PRTarget]:
        """Jobs whose PR may still change: anything not yet merged, since a closed PR can be reopened."""
        rows = (
            await self._session.execute(
                select(
                    JobRow.id,
                    JobRow.repo,
                    JobRow.pr_url,
                    JobRow.pr_state,
                    JobRow.pr_checks,
                    JobRow.pr_review_decision,
                ).where(
                    JobRow.pr_url.is_not(None),
                    JobRow.repo.is_not(None),
                    JobRow.archived_at.is_(None),
                    or_(JobRow.pr_state.is_(None), JobRow.pr_state != PullRequestState.MERGED),
                )
            )
        ).all()
        return [PRTarget(*row) for row in rows]

    async def record(
        self,
        job_id: str,
        *,
        pr_url: str,
        state: str,
        checks: str | None,
        review_decision: str | None,
        checked_at: datetime,
    ) -> bool:
        """Store the status read for ``pr_url``; False when the job no longer points at that PR."""
        result = await self._session.execute(
            update(JobRow)
            .where(JobRow.id == job_id, JobRow.pr_url == pr_url)
            .values(pr_state=state, pr_checks=checks, pr_review_decision=review_decision, pr_checked_at=checked_at)
        )
        return bool(result.rowcount)  # type: ignore[attr-defined]
