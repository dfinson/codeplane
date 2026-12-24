"""Inbox reads: open decisions, failed or interrupted sessions and PRs needing attention."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import structlog
from sqlalchemy import and_, exists, or_, select

from backend.models.db import DecisionRow, JobRow, ProjectRow, RecipeRunRow, TrackerOperationRow
from backend.models.domain import (
    RESTART_INTERRUPTION_REASONS,
    PullRequestChecks,
    PullRequestReview,
    PullRequestState,
    present_failure_reason,
)
from backend.models.schemas.inbox import DecisionLink, InboxItem
from backend.persistence.repository import BaseRepository
from backend.services.action_policy.classifier import present_proposed_action

if TYPE_CHECKING:
    from sqlalchemy.sql import Select

_DELIVERY_HUMAN_STATES = ("uncertain", "failed", "not_applied")
_LIMIT = 500

log = structlog.get_logger()


def _scoped(query: Select[Any], project_id: str | None) -> Select[Any]:
    return query.where(JobRow.project_id == project_id) if project_id else query


def _alternatives(raw: str | None) -> list[str]:
    try:
        value = json.loads(raw or "[]")
    except ValueError:
        return []
    return [str(entry) for entry in value] if isinstance(value, list) else []


def _links(raw: str | None) -> list[DecisionLink]:
    try:
        return DecisionLink.parse_list(json.loads(raw or "[]"))
    except ValueError:
        return []


class InboxRepository(BaseRepository):
    async def _rows(self, query: Select[Any], source: str) -> list[Any]:
        rows = list((await self._session.execute(query.limit(_LIMIT + 1))).all())
        if len(rows) > _LIMIT:
            log.warning("inbox_source_truncated", source=source, limit=_LIMIT)
            del rows[_LIMIT:]
        return rows

    async def items(self, project_id: str | None) -> list[InboxItem]:
        return [
            *await self._decisions(project_id),
            *await self._failed(project_id),
            *await self._prs(project_id),
            *await self._deliveries(project_id),
        ]

    async def _deliveries(self, project_id: str | None) -> list[InboxItem]:
        # Operations awaiting approval with a linked decision already surface as that decision.
        query = (
            select(TrackerOperationRow, JobRow.title, ProjectRow.name)
            .outerjoin(JobRow, JobRow.id == TrackerOperationRow.job_id)
            .outerjoin(ProjectRow, ProjectRow.id == TrackerOperationRow.project_id)
            .where(
                or_(
                    TrackerOperationRow.state.in_(_DELIVERY_HUMAN_STATES),
                    and_(
                        TrackerOperationRow.state == "awaiting_approval",
                        TrackerOperationRow.decision_id.is_(None),
                    ),
                )
            )
            .order_by(TrackerOperationRow.updated_at)
        )
        if project_id:
            query = query.where(TrackerOperationRow.project_ref == project_id)
        return [
            InboxItem(
                id=f"delivery:{op.id}",
                kind="tracker_delivery",
                job_id=op.job_id,
                job_title=job_title,
                project_id=op.project_id,
                project_name=project_name,
                title=f"Tracker {op.action} on {op.ticket_ref}: {op.state.replace('_', ' ')}",
                detail=op.error_detail or op.error_code,
                created_at=op.updated_at,
            )
            for op, job_title, project_name in await self._rows(query, "tracker_delivery")
        ]

    async def _decisions(self, project_id: str | None) -> list[InboxItem]:
        query = (
            select(DecisionRow, JobRow, ProjectRow.name)
            .join(JobRow, JobRow.id == DecisionRow.job_id)
            .outerjoin(ProjectRow, ProjectRow.id == JobRow.project_id)
            .where(DecisionRow.resolution.is_(None))
            .order_by(DecisionRow.requested_at)
        )
        rows = await self._rows(_scoped(query, project_id), "decision")
        return [
            InboxItem(
                id=f"decision:{decision.id}",
                kind="decision",
                decision_kind=decision.kind,
                category=decision.category,
                decision_id=decision.id,
                job_id=job.id,
                job_title=job.title,
                worktree_path=job.worktree_path,
                project_id=job.project_id,
                project_name=project_name,
                title=decision.question or decision.description,
                detail=present_proposed_action(decision.proposed_action),
                why=decision.why,
                recommendation=decision.recommendation,
                alternatives=_alternatives(decision.alternatives),
                links=_links(decision.links),
                spec_note=decision.spec_note,
                summary=decision.summary,
                stop_reason=decision.stop_reason,
                from_coordinator=job.role == "coordinator",
                created_at=decision.requested_at,
            )
            for decision, job, project_name in rows
        ]

    async def _failed(self, project_id: str | None) -> list[InboxItem]:
        # Recipe-run jobs continue through their run admission, so resume_job refuses them.
        in_recipe = exists(select(RecipeRunRow.id).where(RecipeRunRow.job_id == JobRow.id)).label("in_recipe")
        query = (
            select(JobRow, ProjectRow.name, in_recipe)
            .outerjoin(ProjectRow, ProjectRow.id == JobRow.project_id)
            .where(JobRow.state == "failed", JobRow.archived_at.is_(None))
            .order_by(JobRow.updated_at)
        )
        orchestrated_projects = set(
            (
                await self._session.execute(
                    select(JobRow.project_id).where(
                        JobRow.role == "coordinator",
                        JobRow.project_id.is_not(None),
                        JobRow.state.not_in(["completed", "failed", "canceled"]),
                    )
                )
            ).scalars()
        )
        items: list[InboxItem] = []
        for job, project_name, recipe_owned in await self._rows(_scoped(query, project_id), "failed"):
            reason = job.failure_reason or ""
            interrupted = reason in RESTART_INTERRUPTION_REASONS
            superseded = job.role == "coordinator" and job.project_id in orchestrated_projects
            items.append(
                InboxItem(
                    id=f"job:{job.id}",
                    kind="interrupted" if interrupted else "failed",
                    job_id=job.id,
                    job_title=job.title,
                    worktree_path=job.worktree_path,
                    project_id=job.project_id,
                    project_name=project_name,
                    title=f"{'Interrupted' if interrupted else 'Failed'}: {job.title or job.id}",
                    detail=present_failure_reason(reason) or None,
                    resumable=job.source == "managed"
                    and not job.observation_only
                    and not superseded
                    and not recipe_owned,
                    from_coordinator=job.role == "coordinator",
                    created_at=job.updated_at,
                )
            )
        return items

    async def _prs(self, project_id: str | None) -> list[InboxItem]:
        query = (
            select(JobRow, ProjectRow.name)
            .outerjoin(ProjectRow, ProjectRow.id == JobRow.project_id)
            .where(
                JobRow.pr_url.is_not(None),
                JobRow.archived_at.is_(None),
                JobRow.pr_state == PullRequestState.OPEN,
                or_(
                    JobRow.pr_checks == PullRequestChecks.failure,
                    JobRow.pr_review_decision.in_(
                        (PullRequestReview.CHANGES_REQUESTED, PullRequestReview.REVIEW_REQUIRED)
                    ),
                ),
            )
            .order_by(JobRow.pr_checked_at)
        )
        items: list[InboxItem] = []
        for job, project_name in await self._rows(_scoped(query, project_id), "pull_request"):
            if job.pr_checks == PullRequestChecks.failure:
                kind, title = "checks_failed", "Checks failing"
            elif job.pr_review_decision == PullRequestReview.CHANGES_REQUESTED:
                kind, title = "review_finding", "Changes requested"
            else:
                kind, title = "pr_attention", "Review required"
            items.append(
                InboxItem(
                    id=f"pr:{job.id}",
                    kind=kind,
                    job_id=job.id,
                    job_title=job.title,
                    project_id=job.project_id,
                    project_name=project_name,
                    title=f"{title}: {job.title or job.pr_url}",
                    pr_url=job.pr_url,
                    from_coordinator=job.role == "coordinator",
                    created_at=job.pr_checked_at or job.updated_at,
                )
            )
        return items
