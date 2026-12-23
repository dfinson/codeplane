"""Approval request persistence and routing."""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import structlog

from backend.models.domain import (
    Decision,
    DecisionAlreadyResolvedError,
    DecisionCategory,
    DecisionKind,
    DecisionNotFoundError,
    DecisionNotResolvedError,
    DecisionResolution,
)
from backend.services.runtime.execution_control import ExecutionControl

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from backend.persistence.decision_repo import DecisionRepository

log = structlog.get_logger()


class DecisionService:
    """Persists approval requests and routes operator decisions to the adapter.

    Holds in-memory asyncio.Future objects keyed by approval_id so the
    runtime can await the operator's decision while the SDK blocks on
    its permission callback.
    """

    def __init__(
        self, session_factory: async_sessionmaker[AsyncSession], execution_control: ExecutionControl | None = None
    ) -> None:
        self._session_factory = session_factory
        self.execution_control = execution_control or ExecutionControl()
        self._lock = asyncio.Lock()
        self._pending_futures: dict[str, asyncio.Future[DecisionResolution]] = {}
        self._approval_to_job: dict[str, str] = {}  # approval_id → job_id
        # approval_ids that require explicit operator approval and must not be
        # auto-resolved by a blanket trust grant (e.g. git reset --hard).
        self._explicit_approval_ids: set[str] = set()
        # Trust state is intentionally ephemeral (in-memory only). A server
        # restart resets all trust grants, which is the safer default: the
        # operator must re-trust after a restart rather than having stale
        # blanket approvals persist across sessions.
        self._trusted_jobs: set[str] = set()

    def _make_repo(self, session: AsyncSession) -> DecisionRepository:
        from backend.persistence.decision_repo import DecisionRepository

        return DecisionRepository(session)

    async def create_request(
        self,
        job_id: str,
        description: str,
        proposed_action: str | None = None,
        *,
        requires_explicit_approval: bool = False,
        kind: DecisionKind = DecisionKind.tool_approval,
        category: DecisionCategory = DecisionCategory.authorization,
        requested_by: str = "runtime",
        question: str | None = None,
        why: str | None = None,
        recommendation: str | None = None,
        alternatives: list[str] | None = None,
        binding: dict[str, Any] | None = None,
        links: list[dict[str, str]] | None = None,
        spec_note: str | None = None,
    ) -> Decision:
        async with self.execution_control.hold(job_id):
            return await self._create_request(
                job_id,
                description,
                proposed_action,
                requires_explicit_approval=requires_explicit_approval,
                kind=kind,
                category=category,
                requested_by=requested_by,
                question=question,
                why=why,
                recommendation=recommendation,
                alternatives=alternatives,
                binding=binding,
                links=links,
                spec_note=spec_note,
            )

    async def _create_request(
        self,
        job_id: str,
        description: str,
        proposed_action: str | None = None,
        *,
        requires_explicit_approval: bool = False,
        kind: DecisionKind = DecisionKind.tool_approval,
        category: DecisionCategory = DecisionCategory.authorization,
        requested_by: str = "runtime",
        question: str | None = None,
        why: str | None = None,
        recommendation: str | None = None,
        alternatives: list[str] | None = None,
        binding: dict[str, Any] | None = None,
        links: list[dict[str, str]] | None = None,
        spec_note: str | None = None,
    ) -> Decision:
        """Persist a new approval request and create an in-memory future for it.

        When *requires_explicit_approval* is True the approval will never be
        auto-resolved by a blanket trust grant — the operator must explicitly
        click Approve for each occurrence.  Use this for hard-blocked operations
        such as ``git reset --hard``.
        """
        decision_id = str(uuid.uuid4())
        now = datetime.now(UTC)
        approval = Decision(
            id=decision_id,
            job_id=job_id,
            description=description,
            proposed_action=proposed_action,
            requested_at=now,
            requires_explicit_approval=requires_explicit_approval,
            kind=kind,
            category=category,
            requested_by=requested_by,
            question=question,
            why=why,
            recommendation=recommendation,
            alternatives=list(alternatives or []),
            binding=binding,
            links=list(links or []),
            spec_note=spec_note,
        )
        from backend.persistence.database import serialized_write

        async with serialized_write(self._session_factory) as session:
            repo = self._make_repo(session)
            await repo.create(approval)

        # Create a future the runtime can await
        loop = asyncio.get_running_loop()
        future: asyncio.Future[DecisionResolution] = loop.create_future()
        async with self._lock:
            self._pending_futures[decision_id] = future
            self._approval_to_job[decision_id] = job_id
            if requires_explicit_approval:
                self._explicit_approval_ids.add(decision_id)

        log.info(
            "approval_created",
            decision_id=decision_id,
            job_id=job_id,
            kind=kind,
            category=category,
            requested_by=requested_by,
            requires_explicit_approval=requires_explicit_approval,
        )
        return approval

    async def resolve(
        self,
        decision_id: str,
        resolution: DecisionResolution,
        notes: str | None = None,
        *,
        resolved_by: str = "runtime",
        channel: str | None = None,
    ) -> Decision:
        """Resolve a decision and unblock the waiting runtime future.

        *resolved_by* names the principal (``user:<id>``, ``policy:<rule>``,
        ``trust:<grant>``, ``mcp-operator`` or ``runtime`` for internal retirement).
        """
        existing = await self.get(decision_id)
        if existing is None:
            raise DecisionNotFoundError(f"Decision {decision_id} not found")
        async with self.execution_control.hold(existing.job_id):
            return await self._resolve(decision_id, resolution, notes, resolved_by=resolved_by, channel=channel)

    async def _resolve(
        self,
        decision_id: str,
        resolution: DecisionResolution,
        notes: str | None,
        *,
        resolved_by: str = "runtime",
        channel: str | None = None,
    ) -> Decision:
        now = datetime.now(UTC)
        async with self._session_factory() as session:
            repo = self._make_repo(session)
            # Atomic update: only succeeds if resolution IS NULL
            updated = await repo.resolve(
                decision_id, resolution, now, notes=notes, resolved_by=resolved_by, resolution_channel=channel
            )
            if updated is None:
                # Either not found or already resolved — check which
                existing = await repo.get(decision_id)
                if existing is None:
                    raise DecisionNotFoundError(f"Approval {decision_id} not found")
                raise DecisionAlreadyResolvedError(f"Approval {decision_id} already resolved as {existing.resolution}")
            await session.commit()

        # Resolve the in-memory future so the runtime unblocks
        async with self._lock:
            future = self._pending_futures.pop(decision_id, None)
            self._approval_to_job.pop(decision_id, None)
            self._explicit_approval_ids.discard(decision_id)
        if future is not None and not future.done():
            future.set_result(resolution)

        log.info(
            "approval_resolved",
            decision_id=decision_id,
            resolution=resolution,
            resolved_by=resolved_by,
        )
        return updated

    async def find_open(self, job_id: str, kind: DecisionKind, binding: dict[str, Any] | None) -> Decision | None:
        key = json.dumps(binding, sort_keys=True) if binding is not None else None
        async with self._session_factory() as session:
            return await self._make_repo(session).find_open(job_id, kind.value, key)

    async def mark_applied(self, decision_id: str) -> Decision:
        """Record the requester's acknowledgement that it applied the answer."""
        from backend.persistence.database import serialized_write

        async with serialized_write(self._session_factory) as session:
            updated = await self._make_repo(session).mark_applied(decision_id, datetime.now(UTC))
        if updated is None:
            raise DecisionNotFoundError(f"Decision {decision_id} not found")
        if updated.resolution is None:
            raise DecisionNotResolvedError(f"Decision {decision_id} is not resolved yet")
        return updated

    async def wait_for_resolution(self, decision_id: str) -> DecisionResolution:
        """Block until the operator resolves the approval. Returns resolution."""
        async with self._lock:
            future = self._pending_futures.get(decision_id)
        if future is None:
            approval = await self.get(decision_id)
            if approval is not None and approval.resolution is not None:
                return approval.resolution
            raise DecisionNotFoundError(f"No pending future for approval {decision_id}")
        return await asyncio.shield(future)

    async def get(self, decision_id: str) -> Decision | None:
        """Fetch a single approval by ID."""
        async with self._session_factory() as session:
            repo = self._make_repo(session)
            return await repo.get(decision_id)

    async def list_for_job(self, job_id: str) -> list[Decision]:
        """List all approvals for a job."""
        async with self._session_factory() as session:
            repo = self._make_repo(session)
            return await repo.list_for_job(job_id)

    async def list_pending(self, job_id: str | None = None) -> list[Decision]:
        """List unresolved approvals."""
        async with self._session_factory() as session:
            repo = self._make_repo(session)
            return await repo.list_pending(job_id)

    async def has_blocking_approvals(self, job_id: str, *, attempt_id: str | None = None) -> bool:
        async with self._session_factory() as session:
            return await self._make_repo(session).has_blocking_approvals(job_id, attempt_id=attempt_id)

    async def cleanup_job(self, job_id: str, *, preserve_pending: bool = False) -> None:
        """Cancel any pending futures for a job (e.g. on job cancel/fail).

        Also marks orphaned DB approvals as denied so they don't accumulate
        as unresolved rows across restarts.
        """
        async with self.execution_control.hold(job_id):
            if not preserve_pending:
                await self.retire_execution_requests(job_id, "Execution ended before approval was consumed")
            async with self._lock:
                self._trusted_jobs.discard(job_id)
                to_remove = [aid for aid, jid in self._approval_to_job.items() if jid == job_id]
                for aid in to_remove:
                    fut = self._pending_futures.pop(aid, None)
                    self._approval_to_job.pop(aid, None)
                    self._explicit_approval_ids.discard(aid)
                    if fut is not None and not fut.done():
                        fut.cancel()

    @staticmethod
    def _is_orchestration_request(approval: Decision) -> bool:
        # An agent's question waits for a person, not for the turn that asked it.
        if approval.kind == DecisionKind.question:
            return True
        action = approval.proposed_action or ""
        try:
            data = json.loads(action)
        except (ValueError, TypeError):
            return False
        return isinstance(data, dict) and (
            data.get("kind") in ("spawn_task", "recipe_gate")
            or data.get("action") in ("comment", "transition")
            or "operationId" in data
        )

    async def retire_execution_requests(self, job_id: str, reason: str) -> int:
        retired = 0
        async with self.execution_control.hold(job_id):
            for approval in await self.list_pending(job_id):
                if self._is_orchestration_request(approval):
                    continue
                try:
                    await self._resolve(approval.id, DecisionResolution.rejected, reason, resolved_by="runtime")
                except DecisionAlreadyResolvedError:
                    continue
                retired += 1
        return retired

    async def retire_questions(self, job_id: str, reason: str) -> list[Decision]:
        """Close a job's open agent questions once nobody can act on the answer."""
        retired: list[Decision] = []
        async with self.execution_control.hold(job_id):
            for approval in await self.list_pending(job_id):
                if approval.kind != DecisionKind.question:
                    continue
                try:
                    retired.append(
                        await self._resolve(approval.id, DecisionResolution.rejected, reason, resolved_by="runtime")
                    )
                except DecisionAlreadyResolvedError:
                    continue
        return retired

    def is_trusted(self, job_id: str) -> bool:
        """Return True if the operator has approved all for this job."""
        return job_id in self._trusted_jobs

    async def recover_pending_approvals(self, *, job_id: str | None = None) -> int:
        """Recreate in-memory futures for approvals that survived a server restart.

        Called during ``recover_on_startup()`` so that any job still in
        ``waiting_for_approval`` state can be unblocked when the operator
        resolves the approval through the API.

        Returns the number of futures recreated.
        """
        async with self._session_factory() as session:
            repo = self._make_repo(session)
            pending = await repo.list_pending(job_id) if job_id is not None else await repo.list_pending()

        loop = asyncio.get_running_loop()
        recovered = 0
        for approval in pending:
            async with self.execution_control.hold(approval.job_id):
                current = await self.get(approval.id)
                if current is None or current.resolution is not None:
                    continue
                async with self._lock:
                    if approval.id in self._pending_futures:
                        continue
                    future: asyncio.Future[DecisionResolution] = loop.create_future()
                    self._pending_futures[approval.id] = future
                    self._approval_to_job[approval.id] = approval.job_id
                    if current.requires_explicit_approval:
                        self._explicit_approval_ids.add(approval.id)
                    recovered += 1

        if recovered:
            log.info("approvals_recovered", count=recovered)
        return recovered

    async def trust_job(self, job_id: str) -> int:
        """Mark a job as trusted and approve all its pending requests.

        Approvals that were created with *requires_explicit_approval=True*
        (e.g. ``git reset --hard``) are intentionally skipped — those must
        always be resolved by the operator individually.

        Returns the number of approvals that were auto-resolved.
        """
        async with self._lock:
            self._trusted_jobs.add(job_id)

            # Resolve all pending futures for this job, skipping explicit ones.
            pending_ids = [
                aid
                for aid, jid in self._approval_to_job.items()
                if jid == job_id
                and aid in self._pending_futures
                and not self._pending_futures[aid].done()
                and aid not in self._explicit_approval_ids
            ]
        resolved_count = 0
        for aid in pending_ids:
            try:
                await self.resolve(aid, DecisionResolution.approved, resolved_by="trust:job", channel="policy")
                resolved_count += 1
            except (DecisionNotFoundError, DecisionAlreadyResolvedError):
                log.debug("trust_job_resolve_skipped", job_id=job_id, decision_id=aid)
                pass

        log.info("job_trusted", job_id=job_id, resolved=resolved_count)
        return resolved_count
