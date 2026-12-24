"""Approval request persistence."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import structlog
from pydantic import ValidationError
from sqlalchemy import func, select, update

from backend.models.db import (
    DecisionRow,
    EventRow,
    JobRow,
    RecipeAttemptExecutionRow,
    RecipeAttemptRow,
    RecipeGateBindingRow,
    RecipeRunRow,
    RecipeStepInstanceRow,
)
from backend.models.domain import Decision, DecisionCategory, DecisionKind, DecisionResolution
from backend.models.events import EventKind
from backend.models.schemas.inbox import DecisionLink
from backend.models.session_event import EventMetadata
from backend.persistence.repository import BaseRepository

if TYPE_CHECKING:
    from datetime import datetime

    from backend.models.api_schemas import JobPendingDecisionPage

log = structlog.get_logger()


def _stored_links(raw: str | None) -> list[dict[str, str]]:
    """Read persisted decision links, dropping malformed JSON and disallowed URLs."""
    try:
        value = json.loads(raw or "[]")
    except ValueError:
        log.warning("decision_links_unreadable")
        return []
    return [link.model_dump() for link in DecisionLink.parse_list(value)]


class DecisionRepository(BaseRepository):
    """Database access for approval request records."""

    @staticmethod
    def _to_domain(row: DecisionRow) -> Decision:
        return Decision(
            id=row.id,
            job_id=row.job_id,
            description=row.description,
            proposed_action=row.proposed_action,
            requested_at=row.requested_at,
            resolved_at=row.resolved_at,
            resolution=DecisionResolution(row.resolution) if row.resolution else None,
            requires_explicit_approval=row.requires_explicit_approval or False,
            notes=row.notes,
            kind=DecisionKind(row.kind),
            project_id=row.project_id,
            category=DecisionCategory(row.category),
            question=row.question,
            why=row.why,
            recommendation=row.recommendation,
            alternatives=list(json.loads(row.alternatives or "[]")),
            binding=json.loads(row.binding) if row.binding else None,
            links=_stored_links(row.links),
            spec_note=row.spec_note,
            summary=row.summary,
            stop_reason=row.stop_reason,
            requested_by=row.requested_by,
            resolved_by=row.resolved_by,
            resolution_channel=row.resolution_channel,
            applied_at=row.applied_at,
        )

    async def create(self, approval: Decision) -> Decision:
        """Insert a decision record; project_id defaults to the owning job's project."""
        if not approval.project_id:
            project_id = await self._session.scalar(select(JobRow.project_id).where(JobRow.id == approval.job_id))
            if project_id is None:
                raise ValueError(f"Cannot create a decision for unknown job {approval.job_id}")
            approval.project_id = project_id
        row = DecisionRow(
            id=approval.id,
            job_id=approval.job_id,
            description=approval.description,
            proposed_action=approval.proposed_action,
            requested_at=approval.requested_at,
            resolved_at=approval.resolved_at,
            resolution=approval.resolution,
            requires_explicit_approval=approval.requires_explicit_approval,
            notes=approval.notes,
            kind=approval.kind.value,
            project_id=approval.project_id,
            category=approval.category.value,
            question=approval.question,
            why=approval.why,
            recommendation=approval.recommendation,
            alternatives=json.dumps(approval.alternatives),
            binding=json.dumps(approval.binding, sort_keys=True) if approval.binding is not None else None,
            links=json.dumps(approval.links),
            spec_note=approval.spec_note,
            summary=approval.summary,
            stop_reason=approval.stop_reason,
            requested_by=approval.requested_by,
            resolved_by=approval.resolved_by,
            resolution_channel=approval.resolution_channel,
            applied_at=approval.applied_at,
        )
        self._session.add(row)
        await self._session.flush()
        return approval

    async def get(self, decision_id: str) -> Decision | None:
        """Get a single approval by ID."""
        stmt = select(DecisionRow).where(DecisionRow.id == decision_id)
        result = await self._session.execute(stmt)
        row = result.scalar_one_or_none()
        return self._to_domain(row) if row else None

    async def set_summary(self, decision_id: str, summary: str, stop_reason: str | None = None) -> bool:
        """Store the sidecar summary and stop reason once; a written summary is never replaced."""
        result = await self._session.execute(
            update(DecisionRow)
            .where(DecisionRow.id == decision_id, DecisionRow.summary.is_(None))
            .values(summary=summary, stop_reason=stop_reason)
        )
        await self._session.flush()
        return bool(getattr(result, "rowcount", 0))

    async def list_unsummarized_pending(self, limit: int = 200) -> list[Decision]:
        """Unresolved decisions still waiting for a summary, newest first."""
        stmt = (
            select(DecisionRow)
            .where(DecisionRow.resolution.is_(None), DecisionRow.summary.is_(None))
            .order_by(DecisionRow.requested_at.desc())
            .limit(limit)
        )
        result = await self._session.execute(stmt)
        return [self._to_domain(row) for row in result.scalars().all()]

    async def list_for_job(self, job_id: str) -> list[Decision]:
        """List all approvals for a given job, ordered by requested_at."""
        stmt = select(DecisionRow).where(DecisionRow.job_id == job_id).order_by(DecisionRow.requested_at)
        result = await self._session.execute(stmt)
        return [self._to_domain(row) for row in result.scalars().all()]

    async def list_pending(self, job_id: str | None = None) -> list[Decision]:
        """List unresolved approvals, optionally filtered by job_id."""
        stmt = select(DecisionRow).where(DecisionRow.resolution.is_(None))
        if job_id is not None:
            stmt = stmt.where(DecisionRow.job_id == job_id)
        stmt = stmt.order_by(DecisionRow.requested_at)
        result = await self._session.execute(stmt)
        return [self._to_domain(row) for row in result.scalars().all()]

    async def open_counts(self, job_ids: list[str]) -> dict[str, int]:
        """Unresolved decision counts for the given jobs; jobs with none are omitted."""
        if not job_ids:
            return {}
        rows = await self._session.execute(
            select(DecisionRow.job_id, func.count())
            .where(DecisionRow.job_id.in_(set(job_ids)), DecisionRow.resolution.is_(None))
            .group_by(DecisionRow.job_id)
        )
        return dict(rows.tuples().all())

    async def has_blocking_approvals(self, job_id: str, *, attempt_id: str | None = None) -> bool:
        """Exclude only positively attributed sibling gates; unknown scope blocks.

        An agent's own question never blocks: the agent keeps working and the answer
        arrives as a message.
        """
        pending = [a for a in await self.list_pending(job_id) if a.kind != DecisionKind.question]
        if attempt_id is None:
            return bool(pending)
        if not pending:
            return False

        target = await self._session.scalar(
            select(RecipeAttemptRow.id)
            .join(RecipeStepInstanceRow, RecipeStepInstanceRow.id == RecipeAttemptRow.step_instance_id)
            .join(RecipeRunRow, RecipeRunRow.id == RecipeStepInstanceRow.run_id)
            .where(
                RecipeAttemptRow.id == attempt_id,
                RecipeStepInstanceRow.current_attempt_id == attempt_id,
                RecipeRunRow.job_id == job_id,
                RecipeRunRow.resolved_at.is_(None),
            )
        )
        if target is None:
            return True
        for approval in pending:
            owner = await self._attempt_owner(approval)
            if owner is None or owner == attempt_id:
                return True
        return False

    async def pending_decisions(self, job_id: str, *, after: str = "", limit: int = 20) -> JobPendingDecisionPage:
        from backend.models.api_schemas import DecisionResponse, JobPendingDecision, JobPendingDecisionPage

        if not 1 <= limit <= 100:
            raise ValueError("Pending decision page size must be between 1 and 100.")
        rows = list(
            await self._session.scalars(
                select(DecisionRow)
                .where(
                    DecisionRow.job_id == job_id,
                    DecisionRow.resolution.is_(None),
                    DecisionRow.id > after,
                )
                .order_by(DecisionRow.id)
                .limit(limit + 1)
            )
        )
        items = []
        for row in rows[:limit]:
            approval = self._to_domain(row)
            attempt_id = await self._attempt_owner(approval)
            step = (
                await self._session.scalar(
                    select(RecipeStepInstanceRow).where(
                        RecipeStepInstanceRow.current_attempt_id == attempt_id,
                    )
                )
                if attempt_id is not None
                else None
            )
            human_gate = (
                await self._session.scalar(
                    select(RecipeGateBindingRow.attempt_id).where(
                        RecipeGateBindingRow.decision_id == row.id,
                    )
                )
                if attempt_id is not None
                else None
            )
            items.append(
                JobPendingDecision(
                    approval=DecisionResponse.model_validate(approval, from_attributes=True),
                    recipe_run_id=step.run_id if step else None,
                    step_instance_id=step.id if step else None,
                    attempt_id=attempt_id,
                    human_gate=human_gate is not None,
                )
            )
        return JobPendingDecisionPage(
            items=items,
            next_cursor=rows[limit - 1].id if len(rows) > limit else None,
        )

    async def _attempt_owner(self, approval: Decision) -> str | None:
        gate = await self._session.scalar(
            select(RecipeGateBindingRow).where(RecipeGateBindingRow.decision_id == approval.id)
        )
        if gate is not None:
            owner = await self._session.scalar(
                select(RecipeAttemptRow.id)
                .join(RecipeStepInstanceRow, RecipeStepInstanceRow.id == RecipeAttemptRow.step_instance_id)
                .join(RecipeRunRow, RecipeRunRow.id == RecipeStepInstanceRow.run_id)
                .where(
                    RecipeAttemptRow.id == gate.attempt_id,
                    RecipeStepInstanceRow.current_attempt_id == gate.attempt_id,
                    RecipeRunRow.job_id == approval.job_id,
                    RecipeRunRow.resolved_at.is_(None),
                )
            )
            if owner is None:
                log.warning("approval_gate_scope_conflict", decision_id=approval.id, job_id=approval.job_id)
            return owner
        # Tool arguments in proposed_action are not authority to declare scope.
        # Older SDK requests obtain scope only from their persisted app event.
        result = await self._session.execute(
            select(EventRow)
            .where(
                EventRow.job_id == approval.job_id,
                EventRow.kind == EventKind.approval_requested.value,
                func.json_extract(EventRow.payload, "$.approval_id") == approval.id,
            )
            .limit(2)
        )
        events = result.scalars().all()
        if len(events) != 1:
            if events:
                log.warning("approval_event_scope_ambiguous", decision_id=approval.id, job_id=approval.job_id)
            return None
        try:
            metadata = EventMetadata.model_validate_json(events[0].event_metadata or "{}")
        except ValidationError:
            log.warning("approval_event_scope_invalid", decision_id=approval.id, job_id=approval.job_id)
            return None
        if (
            metadata.integration_binding_id is not None
            or bool(metadata.namespace)
            or not metadata.attempt_id
            or not metadata.step_instance_id
            or not metadata.recipe_run_id
            or not metadata.execution_epoch
            or metadata.source_framework not in {"copilot", "claude", "codeplane.recipe"}
            or json.loads(events[0].payload).get("proposed_action") != approval.proposed_action
        ):
            return None
        attempt = await self._session.scalar(
            select(RecipeAttemptRow)
            .join(RecipeStepInstanceRow, RecipeStepInstanceRow.id == RecipeAttemptRow.step_instance_id)
            .join(RecipeRunRow, RecipeRunRow.id == RecipeStepInstanceRow.run_id)
            .where(
                RecipeAttemptRow.id == metadata.attempt_id,
                RecipeStepInstanceRow.id == metadata.step_instance_id,
                RecipeStepInstanceRow.current_attempt_id == metadata.attempt_id,
                RecipeRunRow.id == metadata.recipe_run_id,
                RecipeRunRow.job_id == approval.job_id,
                RecipeRunRow.resolved_at.is_(None),
            )
        )
        if attempt is None:
            log.warning("approval_event_owner_conflict", decision_id=approval.id, job_id=approval.job_id)
            return None
        if metadata.source_framework == "codeplane.recipe":
            return attempt.id if json.loads(attempt.runner_json).get("kind") == "command" else None
        execution = await self._session.scalar(
            select(RecipeAttemptExecutionRow)
            .where(RecipeAttemptExecutionRow.attempt_id == attempt.id)
            .order_by(RecipeAttemptExecutionRow.sequence.desc())
            .limit(1)
        )
        if (
            execution is None
            or not metadata.execution_token
            or not metadata.run_id
            or execution.execution_token != metadata.execution_token
            or execution.session_id != metadata.run_id
            or execution.provider != metadata.source_framework
        ):
            return None
        return attempt.id

    async def resolve(
        self,
        decision_id: str,
        resolution: DecisionResolution,
        resolved_at: datetime,
        notes: str | None = None,
        *,
        resolved_by: str,
        resolution_channel: str | None = None,
    ) -> Decision | None:
        """Mark an approval as resolved atomically. Returns updated approval or None.

        Uses UPDATE ... WHERE resolution IS NULL to prevent double-resolve race.
        Returns None if the row doesn't exist or was already resolved.
        """
        values: dict[str, object] = {
            "resolution": resolution,
            "resolved_at": resolved_at,
            "resolved_by": resolved_by,
            "resolution_channel": resolution_channel,
        }
        if notes is not None:
            values["notes"] = notes
        stmt = (
            update(DecisionRow).where(DecisionRow.id == decision_id, DecisionRow.resolution.is_(None)).values(**values)
        )
        result = await self._session.execute(stmt)
        # CursorResult.rowcount is always present for DML but missing from the generic Result type stub
        if result.rowcount == 0:  # type: ignore[attr-defined]  # CursorResult.rowcount not in generic stub
            return None
        await self._session.flush()
        # Re-fetch the updated row
        fetch_stmt = select(DecisionRow).where(DecisionRow.id == decision_id)
        fetch_result = await self._session.execute(fetch_stmt)
        row = fetch_result.scalar_one_or_none()
        return self._to_domain(row) if row else None

    async def mark_applied(self, decision_id: str, applied_at: datetime) -> Decision | None:
        """Record that the requester acknowledged the answer; idempotent once set."""
        await self._session.execute(
            update(DecisionRow)
            .where(
                DecisionRow.id == decision_id,
                DecisionRow.resolution.is_not(None),
                DecisionRow.applied_at.is_(None),
            )
            .values(applied_at=applied_at)
        )
        await self._session.flush()
        return await self.get(decision_id)

    async def find_open(self, job_id: str, kind: str, binding: str | None) -> Decision | None:
        """Return the open decision for the same job, kind and binding, if any."""
        stmt = select(DecisionRow).where(
            DecisionRow.job_id == job_id,
            DecisionRow.kind == kind,
            DecisionRow.resolution.is_(None),
            DecisionRow.binding.is_(None) if binding is None else DecisionRow.binding == binding,
        )
        row = (await self._session.execute(stmt.limit(1))).scalar_one_or_none()
        return self._to_domain(row) if row else None
