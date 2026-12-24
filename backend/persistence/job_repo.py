"""Job persistence."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from sqlalchemy import and_, or_, select, update
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import aliased

from backend.models.db import (
    DiffSnapshotRow,
    EventRow,
    JobRow,
    PeerMessageRow,
    RecipeRunRow,
    TaskLinkDependencyRow,
    TaskLinkRow,
)
from backend.models.domain import (
    GitMergeOutcome,
    InvalidStateTransitionError,
    Job,
    JobIdConflictError,
    JobMode,
    JobNotFoundError,
    JobState,
    Preset,
    PullRequestChecks,
    PullRequestReview,
    PullRequestState,
    Resolution,
    StateConflictError,
)
from backend.models.events import EventKind
from backend.persistence.repository import BaseRepository

if TYPE_CHECKING:
    import builtins
    from collections.abc import Collection
    from datetime import datetime

    from backend.models.execution_contracts import ExecutionAdmission


_JOB_COLUMN_KEYS = frozenset(attr.key for attr in sa_inspect(JobRow).column_attrs)


def _safe_job_state(raw: str) -> JobState:
    """Convert a raw state string to JobState, defaulting to queued for unknown values."""
    try:
        return JobState(raw) if raw else JobState.queued
    except ValueError:
        import structlog

        structlog.get_logger().warning("unknown_job_state_defaulting_to_queued", raw_state=raw)
        return JobState.queued


@dataclass(frozen=True)
class IngestCheckpointState:
    job: Job
    encoded_checkpoint: str | None

    @property
    def checkpoint(self) -> dict[str, Any] | None:
        import json

        return json.loads(self.encoded_checkpoint) if self.encoded_checkpoint is not None else None


class JobRepository(BaseRepository):
    """Database access for job records."""

    async def declare_initial_admission(self, job_id: str) -> ExecutionAdmission:
        """Join the caller's new-Job transaction without owning its commit."""
        import uuid

        from backend.models.execution_contracts import ExecutionAdmission, StartIntent
        from backend.persistence.execution_admission_repo import ExecutionAdmissionRepository

        job = await self.get(job_id)
        if job is None:
            raise JobNotFoundError(f"Job {job_id!r} is missing from its admission transaction")
        admission = ExecutionAdmission(
            id=str(uuid.uuid4()),
            job_id=job_id,
            origin="creation",
            start_intent=StartIntent(
                instruction=job.prompt,
                dispatch_prompt=job.prompt,
                target_session_number=job.session_count,
            )
            if job.state in {JobState.preparing, JobState.queued}
            else None,
        )
        return await ExecutionAdmissionRepository(self._session).declare(admission, expected_current=None)

    async def _update_row(self, job_id: str, **updates: Any) -> None:
        """Fetch a job row by ID and apply field updates.

        Increments the ``version`` column on every update but does not check it, so a
        concurrent write is overwritten. Callers that must not overwrite one use a
        compare-and-set update instead.
        """
        # A row cached by an earlier read in this session may predate another writer's commit.
        result = await self._session.execute(
            select(JobRow).where(JobRow.id == job_id).execution_options(populate_existing=True)
        )
        row = result.scalar_one_or_none()
        if row is None:
            raise JobNotFoundError(f"Job {job_id!r} not found — cannot update a deleted or non-existent row")
        if "pr_url" in updates and updates["pr_url"] != row.pr_url:
            # Observations belong to the previous PR; a MERGED state would also stop polling the new one.
            updates = {
                "pr_state": None,
                "pr_checks": None,
                "pr_review_decision": None,
                "pr_checked_at": None,
                **updates,
            }
        for field, value in updates.items():
            setattr(row, field, value)
        row.version = (row.version if row.version is not None else 0) + 1
        await self._session.flush()

    async def list_ids(self) -> set[str]:
        result = await self._session.execute(select(JobRow.id))
        return set(result.scalars().all())

    async def list_factory_refresh_candidates(self) -> list[str]:
        """Include previously observed jobs even when no agent or profile was pinned."""
        tracked = select(EventRow.job_id).where(EventRow.kind == EventKind.factory_phase)
        stmt = select(JobRow.id).where(
            JobRow.archived_at.is_(None),
            JobRow.state.in_(["preparing", "queued", "running", "waiting_for_approval", "review", "failed"])
            | (
                (JobRow.state == JobState.completed)
                & (JobRow.resolution.is_(None) | (JobRow.resolution == Resolution.unresolved))
            ),
            JobRow.agent.is_not(None) | JobRow.profile_revision_id.is_not(None) | JobRow.id.in_(tracked),
        )
        return list(await self._session.scalars(stmt))

    async def get_session_count(self, job_id: str) -> int | None:
        result = await self._session.execute(select(JobRow.session_count).where(JobRow.id == job_id))
        return result.scalar_one_or_none()

    async def get_ingest_checkpoint(self, job_id: str) -> dict[str, Any] | None:
        import json

        result = await self._session.execute(select(JobRow.ingest_checkpoint).where(JobRow.id == job_id))
        value = result.scalar_one_or_none()
        return json.loads(value) if value else None

    async def update_ingest_checkpoint(self, job_id: str, checkpoint: dict[str, Any], emitted: int) -> None:
        import json

        await self._update_row(job_id, ingest_checkpoint=json.dumps(checkpoint, sort_keys=True), tail_offset=emitted)

    async def get_ingest_state(self, job_id: str) -> IngestCheckpointState:
        result = await self._session.execute(
            select(JobRow).where(JobRow.id == job_id).execution_options(populate_existing=True)
        )
        row = result.scalar_one_or_none()
        if row is None:
            raise JobNotFoundError(f"Native Job {job_id!r} no longer exists")
        return IngestCheckpointState(self._to_domain(row), row.ingest_checkpoint)

    async def compare_and_set_ingest_checkpoint(
        self, expected: IngestCheckpointState, checkpoint: dict[str, Any], decoded: int
    ) -> IngestCheckpointState:
        """Join the caller's transaction; never overwrite another source or cursor."""
        import json

        encoded = json.dumps(checkpoint, sort_keys=True, allow_nan=False)
        result = await self._session.execute(
            update(JobRow)
            .where(
                JobRow.id == expected.job.id,
                JobRow.source == expected.job.source,
                JobRow.external_session_id == expected.job.external_session_id,
                JobRow.created_at == expected.job.created_at,
                JobRow.ingest_checkpoint == expected.encoded_checkpoint,
                JobRow.tail_offset == expected.job.tail_offset,
            )
            .values(ingest_checkpoint=encoded, tail_offset=decoded, version=JobRow.version + 1)
            .returning(JobRow.id)
            .execution_options(synchronize_session=False)
        )
        if result.scalar_one_or_none() is None:
            raise StateConflictError("Native checkpoint or source ownership changed concurrently")
        return IngestCheckpointState(replace(expected.job, tail_offset=decoded), encoded)

    @staticmethod
    def _to_domain(row: JobRow) -> Job:
        return Job(
            id=row.id,
            repo=row.repo,
            project_id=row.project_id,
            prompt=row.prompt,
            state=_safe_job_state(row.state),
            base_ref=row.base_ref,
            branch=row.branch,
            worktree_path=row.worktree_path,
            session_id=row.session_id,
            created_at=row.created_at,
            updated_at=row.updated_at,
            completed_at=row.completed_at,
            pr_url=row.pr_url,
            merge_status=GitMergeOutcome(row.merge_status) if row.merge_status else None,
            title=row.title,
            description=row.description,
            worktree_name=row.worktree_name,
            preset=Preset(row.preset) if row.preset else Preset.supervised,
            session_count=row.session_count or 1,
            sdk_session_id=row.sdk_session_id,
            copilot_credential_id=row.copilot_credential_id,
            copilot_credential_label=row.copilot_credential_label,
            model=row.model,
            resolution=Resolution(row.resolution) if row.resolution else None,
            archived_at=row.archived_at,
            failure_reason=row.failure_reason,
            sdk=row.sdk or "copilot",
            verify=row.verify,
            self_review=row.self_review,
            max_turns=row.max_turns,
            verify_prompt=row.verify_prompt,
            self_review_prompt=row.self_review_prompt,
            enable_stall_detection=row.enable_stall_detection,
            enable_plan_tracking=row.enable_plan_tracking,
            version=row.version or 1,
            parent_job_id=row.parent_job_id,
            source=row.source or "managed",
            external_session_id=row.external_session_id,
            integration_binding_id=row.integration_binding_id,
            observation_only=row.observation_only,
            tail_offset=row.tail_offset or 0,
            mode=JobMode(row.mode) if row.mode else JobMode.standard,
            artifact_collection_status=row.artifact_collection_status or "pending",
            artifact_collection_error=row.artifact_collection_error,
            artifact_collection_session_count=row.artifact_collection_session_count or 0,
            artifact_collection_updated_at=row.artifact_collection_updated_at,
            role=row.role or "worker",
            agent=row.agent,
            profile_id=row.profile_id,
            profile_revision_id=row.profile_revision_id,
            pr_state=PullRequestState(row.pr_state) if row.pr_state else None,
            pr_checks=PullRequestChecks(row.pr_checks) if row.pr_checks else None,
            pr_review_decision=PullRequestReview(row.pr_review_decision) if row.pr_review_decision else None,
            pr_checked_at=row.pr_checked_at,
            operator_paused_at=row.operator_paused_at,
        )

    async def create(self, job: Job) -> Job:
        """Insert a new job record."""
        row = JobRow(
            id=job.id,
            repo=job.repo,
            project_id=job.project_id,
            prompt=job.prompt,
            state=job.state,
            base_ref=job.base_ref,
            branch=job.branch,
            worktree_path=job.worktree_path,
            session_id=job.session_id,
            created_at=job.created_at,
            updated_at=job.updated_at,
            completed_at=job.completed_at,
            pr_url=job.pr_url,
            merge_status=job.merge_status,
            title=job.title,
            description=job.description,
            worktree_name=job.worktree_name,
            permission_mode=job.preset.value,  # column stores the preset name
            preset=job.preset,
            session_count=job.session_count,
            sdk_session_id=job.sdk_session_id,
            copilot_credential_id=job.copilot_credential_id,
            copilot_credential_label=job.copilot_credential_label,
            model=job.model,
            resolution=job.resolution,
            archived_at=job.archived_at,
            sdk=job.sdk,
            verify=job.verify,
            self_review=job.self_review,
            max_turns=job.max_turns,
            verify_prompt=job.verify_prompt,
            self_review_prompt=job.self_review_prompt,
            enable_stall_detection=job.enable_stall_detection,
            enable_plan_tracking=job.enable_plan_tracking,
            parent_job_id=job.parent_job_id,
            source=job.source,
            external_session_id=job.external_session_id,
            integration_binding_id=job.integration_binding_id,
            observation_only=job.observation_only,
            tail_offset=job.tail_offset,
            mode=job.mode,
            artifact_collection_status=job.artifact_collection_status,
            artifact_collection_error=job.artifact_collection_error,
            artifact_collection_session_count=job.artifact_collection_session_count,
            artifact_collection_updated_at=job.artifact_collection_updated_at,
            role=job.role,
            agent=job.agent,
            profile_id=job.profile_id,
            profile_revision_id=job.profile_revision_id,
        )
        values = {key: value for key, value in sa_inspect(row).dict.items() if key in _JOB_COLUMN_KEYS}
        # ON CONFLICT DO NOTHING keeps the caller's transaction usable when a concurrent create took this ID.
        inserted = await self._session.execute(
            sqlite_insert(JobRow).values(**values).on_conflict_do_nothing(index_elements=["id"]).returning(JobRow.id)
        )
        if inserted.scalar_one_or_none() is None:
            raise JobIdConflictError(f"Job {job.id!r} already exists")
        return job

    async def claim_artifact_collection(
        self,
        job_id: str,
        *,
        updated_at: datetime,
        allow_stale: bool = False,
    ) -> Job | None:
        """Claim terminal artifact collection unless this session is already complete."""
        result = await self._session.execute(select(JobRow).where(JobRow.id == job_id))
        row = result.scalar_one_or_none()
        if row is None:
            raise JobNotFoundError(f"Job {job_id!r} not found")
        if row.observation_only:
            return None
        if row.state not in {
            JobState.review.value,
            JobState.completed.value,
            JobState.failed.value,
            JobState.canceled.value,
        }:
            return None

        current_session = row.session_count or 1
        already_complete = (
            row.artifact_collection_status == "completed"
            and (row.artifact_collection_session_count or 0) >= current_session
        )
        if already_complete or (row.artifact_collection_status == "collecting" and not allow_stale):
            return None

        row.artifact_collection_status = "collecting"
        row.artifact_collection_error = None
        row.artifact_collection_updated_at = updated_at
        row.version = (row.version or 0) + 1
        await self._session.flush()
        return self._to_domain(row)

    async def finish_artifact_collection(
        self,
        job_id: str,
        *,
        status: str,
        error: str | None,
        session_count: int,
        updated_at: datetime,
    ) -> None:
        """Persist the terminal result of an artifact collection attempt."""
        await self._update_row(
            job_id,
            artifact_collection_status=status,
            artifact_collection_error=error,
            artifact_collection_session_count=session_count,
            artifact_collection_updated_at=updated_at,
        )

    async def list_artifact_collection_candidates(self) -> list[str]:
        """Return terminal jobs without a completed current-session collection."""
        stmt = (
            select(JobRow.id)
            .where(JobRow.observation_only.is_(False))
            .where(
                JobRow.state.in_(
                    [
                        JobState.review.value,
                        JobState.completed.value,
                        JobState.failed.value,
                        JobState.canceled.value,
                    ]
                )
            )
            .where(
                or_(
                    JobRow.artifact_collection_status != "completed",
                    JobRow.artifact_collection_session_count < JobRow.session_count,
                )
            )
            .order_by(JobRow.completed_at, JobRow.updated_at)
        )
        result = await self._session.execute(stmt)
        return list(result.scalars().all())

    async def get(self, job_id: str) -> Job | None:
        """Retrieve a job by ID, or None if not found."""
        result = await self._session.execute(select(JobRow).where(JobRow.id == job_id))
        row = result.scalar_one_or_none()
        if row is None:
            return None
        return self._to_domain(row)

    async def get_active_coordinator(self, project_id: str) -> Job | None:
        """The project's non-terminal coordinator, which ``ux_jobs_active_coordinator`` keeps unique."""
        result = await self._session.execute(
            select(JobRow).where(
                JobRow.project_id == project_id,
                JobRow.role == "coordinator",
                JobRow.state.not_in(["completed", "failed", "canceled"]),
            )
        )
        row = result.scalar_one_or_none()
        return self._to_domain(row) if row is not None else None

    async def list(  # noqa: A003
        self,
        state: str | None = None,
        limit: int = 50,
        cursor: str | None = None,
        include_archived: bool | None = None,
        project_id: str | None = None,
        repo: str | None = None,
    ) -> builtins.list[Job]:
        """List jobs, optionally filtered by state, with cursor-based pagination.

        Args:
            include_archived: None = all jobs, False = exclude archived, True = only archived.
            project_id: only jobs owned by this project.
            repo: only jobs targeting this repository path.
        """
        stmt = select(JobRow).order_by(JobRow.created_at.desc(), JobRow.id.desc())
        if state is not None:
            states = [s.strip() for s in state.split(",")]
            stmt = stmt.where(JobRow.state.in_(states))
        if project_id is not None:
            stmt = stmt.where(JobRow.project_id == project_id)
        if repo is not None:
            stmt = stmt.where(JobRow.repo == repo)
        if include_archived is False:
            stmt = stmt.where(JobRow.archived_at.is_(None))
        elif include_archived is True:
            stmt = stmt.where(JobRow.archived_at.is_not(None))
        if cursor is not None:
            # Keyset pagination: look up the cursor row's created_at for proper ordering
            cursor_time = select(JobRow.created_at).where(JobRow.id == cursor).scalar_subquery()
            stmt = stmt.where(
                or_(
                    JobRow.created_at < cursor_time,
                    and_(JobRow.created_at == cursor_time, JobRow.id < cursor),
                )
            )
        stmt = stmt.limit(limit)
        result = await self._session.execute(stmt)
        return [self._to_domain(row) for row in result.scalars().all()]

    async def session_relatives(
        self, job: Job, *, children: bool, offset: int = 0, limit: int = 51
    ) -> builtins.list[Job]:
        stmt = select(JobRow).where(JobRow.project_id == job.project_id)
        if children:
            stmt = stmt.where(JobRow.parent_job_id == job.id)
        else:
            stmt = stmt.where(
                JobRow.id != job.id,
                JobRow.source == "managed",
                or_(
                    JobRow.sdk == "copilot",
                    select(RecipeRunRow.id).where(RecipeRunRow.job_id == JobRow.id).exists(),
                ),
                JobRow.state == JobState.running,
            )
        result = await self._session.execute(stmt.order_by(JobRow.created_at, JobRow.id).offset(offset).limit(limit))
        return [self._to_domain(row) for row in result.scalars()]

    async def lineage_root(self, job_id: str) -> tuple[str, int]:
        """Return the topmost ancestor ID and the job's depth below it (root = 0).

        Walks ``parent_job_id`` upward with a cycle guard, so a corrupt link
        cannot loop forever.
        """
        current, depth, seen = job_id, 0, {job_id}
        while True:
            parent = (
                await self._session.execute(select(JobRow.parent_job_id).where(JobRow.id == current))
            ).scalar_one_or_none()
            if parent is None or parent in seen:
                return current, depth
            seen.add(parent)
            current, depth = parent, depth + 1

    async def canceled_ancestor(self, job_id: str) -> str | None:
        """Return the nearest canceled job in ``job_id``'s lineage (itself included), if any."""
        current: str | None = job_id
        seen: set[str] = set()
        while current is not None and current not in seen:
            seen.add(current)
            row = (
                await self._session.execute(select(JobRow.parent_job_id, JobRow.state).where(JobRow.id == current))
            ).one_or_none()
            if row is None:
                return None
            if row.state == JobState.canceled:
                return current
            current = row.parent_job_id
        return None

    async def descendants(self, job_id: str, *, limit: int | None = 500) -> builtins.list[tuple[Job, int]]:
        """Breadth-first descendants of a job with their depth below it (children = 1).

        The root itself is excluded. ``limit`` bounds the result so a
        pathological tree cannot exhaust a display payload; ``None`` walks the
        whole tree, which state-changing callers such as the cancel cascade
        need. Cycles are skipped.
        """
        found: builtins.list[tuple[Job, int]] = []
        seen = {job_id}
        frontier, depth = [job_id], 0
        while frontier and (limit is None or len(found) < limit):
            depth += 1
            rows = (
                (
                    await self._session.execute(
                        select(JobRow).where(JobRow.parent_job_id.in_(frontier)).order_by(JobRow.created_at, JobRow.id)
                    )
                )
                .scalars()
                .all()
            )
            frontier = []
            for row in rows:
                if row.id in seen:
                    continue
                seen.add(row.id)
                found.append((self._to_domain(row), depth))
                frontier.append(row.id)
                if limit is not None and len(found) >= limit:
                    break
        return found

    async def relation_edges(self, job_ids: builtins.list[str]) -> builtins.list[tuple[str, str, str, str | None]]:
        """Non-parent job-to-job edges among ``job_ids`` as (kind, source, target, ref).

        ``peer_message`` edges come from durable peer receipts (ref = message id).
        ``task_dependency`` edges point from the predecessor task's job to the
        dependent task's job (ref = dependent task link id).
        """
        if not job_ids:
            return []
        edges: builtins.list[tuple[str, str, str, str | None]] = []
        peers = await self._session.execute(
            select(PeerMessageRow.sender_job_id, PeerMessageRow.recipient_job_id, PeerMessageRow.message_id)
            .where(PeerMessageRow.sender_job_id.in_(job_ids), PeerMessageRow.recipient_job_id.in_(job_ids))
            .order_by(PeerMessageRow.created_at, PeerMessageRow.message_id)
        )
        edges.extend(("peer_message", sender, recipient, message_id) for sender, recipient, message_id in peers)
        dependent = aliased(TaskLinkRow)
        predecessor = aliased(TaskLinkRow)
        deps = await self._session.execute(
            select(predecessor.job_id, dependent.job_id, dependent.id)
            .select_from(TaskLinkDependencyRow)
            .join(
                dependent,
                and_(
                    dependent.project_id == TaskLinkDependencyRow.project_id,
                    dependent.id == TaskLinkDependencyRow.task_link_id,
                ),
            )
            .join(
                predecessor,
                and_(
                    predecessor.project_id == TaskLinkDependencyRow.project_id,
                    predecessor.id == TaskLinkDependencyRow.depends_on_task_link_id,
                ),
            )
            .where(dependent.job_id.in_(job_ids), predecessor.job_id.in_(job_ids))
            .order_by(dependent.id, TaskLinkDependencyRow.position)
        )
        edges.extend(("task_dependency", source, target, link_id) for source, target, link_id in deps)
        return edges

    async def list_all(
        self,
        state: str | None = None,
        include_archived: bool | None = None,
    ) -> builtins.list[Job]:
        """List all jobs matching filters, without an upper bound.

        Use only in internal recovery/snapshot paths — not for API responses.
        """
        stmt = select(JobRow).order_by(JobRow.created_at.desc(), JobRow.id.desc())
        if state is not None:
            states = [s.strip() for s in state.split(",")]
            stmt = stmt.where(JobRow.state.in_(states))
        if include_archived is False:
            stmt = stmt.where(JobRow.archived_at.is_(None))
        elif include_archived is True:
            stmt = stmt.where(JobRow.archived_at.is_not(None))
        result = await self._session.execute(stmt)
        return [self._to_domain(row) for row in result.scalars().all()]

    async def update_state(
        self,
        job_id: str,
        new_state: JobState,
        updated_at: datetime,
        completed_at: datetime | None = None,
        failure_reason: str | None = None,
        *,
        expected_state: JobState | None = None,
    ) -> None:
        """Update a job's state and timestamps.

        With ``expected_state`` the write is a compare-and-set, so a state committed after the
        caller validated the transition (such as a cancel) raises instead of being overwritten.
        """
        if expected_state is not None:
            claimed = await self._session.execute(
                update(JobRow)
                .where(JobRow.id == job_id, JobRow.state == expected_state)
                .values(state=new_state)
                .returning(JobRow.id)
                .execution_options(synchronize_session=False)
            )
            if claimed.scalar_one_or_none() is None:
                current = await self._session.scalar(select(JobRow.state).where(JobRow.id == job_id))
                if current is None:
                    raise JobNotFoundError(f"Job {job_id!r} not found")
                raise InvalidStateTransitionError(JobState(current), new_state)
        updates: dict[str, Any] = {"state": new_state, "updated_at": updated_at}
        if completed_at is not None:
            updates["completed_at"] = completed_at
        if failure_reason is not None:
            updates["failure_reason"] = failure_reason
        await self._update_row(job_id, **updates)

    async def update_pr_url(self, job_id: str, pr_url: str) -> None:
        """Store the PR URL on a job row."""
        await self._update_row(job_id, pr_url=pr_url)

    async def update_merge_status(self, job_id: str, merge_status: GitMergeOutcome, pr_url: str | None = None) -> None:
        """Update the merge status (and optionally PR URL) on a job row."""
        updates: dict[str, Any] = {"merge_status": merge_status}
        if pr_url is not None:
            updates["pr_url"] = pr_url
        await self._update_row(job_id, **updates)

    async def reset_for_resume(
        self,
        job_id: str,
        new_session_count: int,
        *,
        merge_status: GitMergeOutcome | None = None,
        expected_states: Collection[JobState] | None = None,
    ) -> None:
        """Reset a terminal job back to running state for resumption.

        With ``expected_states`` the claim is a compare-and-set on the stored state, so a
        state change committed after the caller's read (such as a cancel) is refused.
        """
        from datetime import UTC, datetime

        if expected_states is not None:
            claimed = await self._session.execute(
                update(JobRow)
                .where(JobRow.id == job_id, JobRow.state.in_(list(expected_states)))
                .values(state=JobState.running)
                .returning(JobRow.id)
                .execution_options(synchronize_session=False)
            )
            if claimed.scalar_one_or_none() is None:
                raise StateConflictError(f"Job {job_id} left its resumable state before it was claimed")
        await self._update_row(
            job_id,
            state=JobState.running,
            completed_at=None,
            session_id=None,
            session_count=new_session_count,
            resolution=None,
            failure_reason=None,
            archived_at=None,
            merge_status=merge_status,
            pr_url=None,
            updated_at=datetime.now(UTC),
        )

    async def reset_for_recovery(
        self,
        job_id: str,
        new_session_count: int,
        *,
        new_state: JobState = JobState.running,
        expected_states: Collection[JobState] | None = None,
    ) -> None:
        """Prepare an active job for process-restart recovery without failing it.

        With ``expected_states`` the reset is a compare-and-set on the stored state, so a
        cancel committed after the caller's read is refused instead of overwritten.
        """
        from datetime import UTC, datetime

        if expected_states is not None:
            claimed = await self._session.execute(
                update(JobRow)
                .where(JobRow.id == job_id, JobRow.state.in_(list(expected_states)))
                .values(state=new_state)
                .returning(JobRow.id)
                .execution_options(synchronize_session=False)
            )
            if claimed.scalar_one_or_none() is None:
                raise StateConflictError(f"Job {job_id} left its active state before recovery reset it")
        await self._update_row(
            job_id,
            state=new_state,
            completed_at=None,
            session_id=None,
            session_count=new_session_count,
            failure_reason=None,
            updated_at=datetime.now(UTC),
        )

    async def restore_after_failed_resume(
        self,
        job_id: str,
        *,
        previous_state: JobState,
        previous_session_count: int,
        completed_at: datetime | None,
        resolution: str | None,
        failure_reason: str | None,
        archived_at: datetime | None,
        merge_status: GitMergeOutcome | None,
        pr_url: str | None,
        expected_states: Collection[JobState] | None = None,
        expected_session_count: int | None = None,
    ) -> bool:
        """Restore the persisted job row when resume setup fails before execution starts.

        With ``expected_states`` and ``expected_session_count`` the restore only applies while the
        row still holds what the failed start left, so a concurrent cancel is kept.
        Returns whether the row was restored.
        """
        from datetime import UTC, datetime

        values: dict[str, Any] = {
            "state": previous_state,
            "completed_at": completed_at,
            "session_count": previous_session_count,
            "resolution": resolution,
            "failure_reason": failure_reason,
            "archived_at": archived_at,
            "merge_status": merge_status,
            "pr_url": pr_url,
            "updated_at": datetime.now(UTC),
        }
        if expected_states is None and expected_session_count is None:
            await self._update_row(job_id, **values)
            return True

        from sqlalchemy import update

        stmt = update(JobRow).where(JobRow.id == job_id)
        if expected_states is not None:
            stmt = stmt.where(JobRow.state.in_(list(expected_states)))
        if expected_session_count is not None:
            stmt = stmt.where(JobRow.session_count == expected_session_count)
        result = await self._session.execute(
            stmt.values(**values, version=JobRow.version + 1)
            .returning(JobRow.id)
            .execution_options(synchronize_session=False)
        )
        restored = result.scalar_one_or_none() is not None
        await self._session.flush()
        return restored

    async def update_worktree_path(self, job_id: str, worktree_path: str) -> None:
        """Update the worktree path (e.g. after re-creating a cleaned-up worktree)."""
        await self._update_row(job_id, worktree_path=worktree_path)

    async def update_worktree(self, job_id: str, worktree_path: str, branch: str) -> None:
        """Update the worktree path and branch after workspace setup."""
        await self._update_row(job_id, worktree_path=worktree_path, branch=branch)

    async def finish_workspace_setup(
        self, job_id: str, worktree_path: str, branch: str | None, updated_at: datetime
    ) -> bool:
        from sqlalchemy import update

        result = await self._session.execute(
            update(JobRow)
            .where(JobRow.id == job_id, JobRow.state == JobState.preparing)
            .values(
                worktree_path=worktree_path,
                branch=branch,
                state=JobState.queued,
                updated_at=updated_at,
                version=JobRow.version + 1,
            )
            .returning(JobRow.id)
        )
        await self._session.flush()
        return result.scalar_one_or_none() is not None

    async def update_failure_reason(self, job_id: str, reason: str) -> None:
        """Set the failure reason on a job row."""
        from datetime import UTC
        from datetime import datetime as dt

        await self._update_row(job_id, failure_reason=reason, completed_at=dt.now(UTC))

    async def update_resolution(self, job_id: str, resolution: Resolution, pr_url: str | None = None) -> None:
        """Update the resolution status (and optionally PR URL) on a job row."""
        updates: dict[str, Any] = {"resolution": resolution}
        if pr_url is not None:
            updates["pr_url"] = pr_url
        await self._update_row(job_id, **updates)

    async def update_archived_at(self, job_id: str, archived_at: datetime | None) -> None:
        """Set or clear the archived_at timestamp."""
        await self._update_row(job_id, archived_at=archived_at)

    async def update_sdk_session_id(self, job_id: str, sdk_session_id: str | None) -> None:
        """Persist or clear the Copilot SDK session ID for future resumption."""
        await self._update_row(job_id, sdk_session_id=sdk_session_id)

    async def set_operator_paused(self, job_id: str, *, paused: bool) -> None:
        """Record or clear the operator's pause so it survives the agent session."""
        from datetime import UTC, datetime

        await self._update_row(job_id, operator_paused_at=datetime.now(UTC) if paused else None)

    async def claim_for_start(self, job_id: str, *, allow_terminal: bool = False) -> bool:
        """Atomically claim a job for execution using a DB-level compare-and-swap.

        Sets state to 'running' only if the current state allows starting.
        Returns True if this call won the race, False if another caller
        already claimed the job. By default a job that reached a terminal state
        (such as a cancel) after the caller read it is refused. Pass
        ``allow_terminal=True`` only to deliberately revive a terminal job.
        """
        from datetime import UTC, datetime

        from sqlalchemy import update

        claimable = [
            JobState.queued,
            JobState.running,
            # Active review state allowed for resume
            JobState.review,
        ]
        if allow_terminal:
            # Terminal states allowed for resume
            claimable += [JobState.completed, JobState.failed, JobState.canceled]
        stmt = (
            update(JobRow)
            .where(JobRow.id == job_id, JobRow.state.in_(claimable))
            .values(
                state=JobState.running,
                updated_at=datetime.now(UTC),
                version=JobRow.version + 1,
            )
        )
        result = await self._session.execute(stmt)
        await self._session.flush()
        return int(result.rowcount) > 0  # type: ignore[attr-defined]  # CursorResult.rowcount not in generic stub

    async def update_title_and_branch(
        self,
        job_id: str,
        title: str | None = None,
        branch: str | None = None,
        description: str | None = None,
    ) -> None:
        """Update the title/branch/description of a job (used by async naming)."""
        updates: dict[str, Any] = {}
        if title is not None:
            updates["title"] = title
        if branch is not None:
            updates["branch"] = branch
        if description is not None:
            updates["description"] = description
        if updates:
            await self._update_row(job_id, **updates)

    async def update_prompt(self, job_id: str, prompt: str) -> None:
        """Update the job prompt (e.g. from first user message in imported sessions)."""
        await self._update_row(job_id, prompt=prompt)

    async def update_model(self, job_id: str, model: str) -> None:
        """Update the model field on a job."""
        await self._update_row(job_id, model=model)

    async def update_preset(self, job_id: str, preset: str) -> None:
        """Update the preset (permission policy) on a job."""
        await self._update_row(job_id, preset=preset)

    async def update_mode(self, job_id: str, mode: str) -> None:
        """Update the execution mode (e.g. plan → plan_implementing).

        Only valid JobMode values are accepted. Use 'standard' or
        'plan_implementing' — 'plan' is set at creation time only.
        """
        # Validate the mode is a known enum value
        try:
            JobMode(mode)
        except ValueError:
            valid = ", ".join(e.value for e in JobMode)
            raise ValueError(f"Invalid mode {mode!r}. Valid options: {valid}") from None
        await self._update_row(job_id, mode=mode)

    async def update_tail_offset(self, job_id: str, offset: int) -> None:
        """Persist the events.jsonl tail offset for resume-after-restart."""
        await self._update_row(job_id, tail_offset=offset)

    # ------------------------------------------------------------------
    # Retention helpers
    # ------------------------------------------------------------------

    async def list_active_worktree_keep(self) -> tuple[builtins.list[str], builtins.list[str]]:
        """Return (worktree paths, worktree directory names) owned by non-terminal jobs.

        The directory name (``worktree_name or id``) covers jobs whose worktree
        exists on disk before ``worktree_path`` is persisted (setup, resume).
        """
        from backend.models.domain import TERMINAL_STATES

        stmt = select(JobRow.id, JobRow.worktree_name, JobRow.worktree_path).where(
            JobRow.state.not_in(TERMINAL_STATES),
        )
        result = await self._session.execute(stmt)
        paths: builtins.list[str] = []
        names: builtins.list[str] = []
        for job_id, worktree_name, worktree_path in result.all():
            names.append(worktree_name or job_id)
            if job_id != (worktree_name or job_id):
                names.append(job_id)
            if worktree_path:
                paths.append(worktree_path)
        return paths, names

    async def list_terminal_before(self, cutoff: datetime) -> builtins.list[Job]:
        """Return terminal-state jobs completed before *cutoff*."""
        from backend.models.domain import TERMINAL_STATES

        stmt = select(JobRow).where(
            JobRow.state.in_(TERMINAL_STATES),
            JobRow.completed_at < cutoff,
        )
        result = await self._session.execute(stmt)
        return [self._to_domain(row) for row in result.scalars().all()]

    async def list_auto_archive_candidates(self, cutoff: datetime) -> builtins.list[Job]:
        """Return resolved jobs eligible for auto-archiving."""
        stmt = select(JobRow).where(
            JobRow.state == JobState.completed,
            JobRow.resolution.in_([Resolution.merged, Resolution.pr_created, Resolution.discarded]),
            JobRow.archived_at.is_(None),
            JobRow.completed_at < cutoff,
        )
        result = await self._session.execute(stmt)
        return [self._to_domain(row) for row in result.scalars().all()]

    async def bulk_archive(self, job_ids: builtins.list[str], archived_at: datetime) -> int:
        """Set archived_at for multiple jobs at once. Returns count updated."""
        count = 0
        for jid in job_ids:
            await self._update_row(jid, archived_at=archived_at)
            count += 1
        return count

    async def delete_diff_snapshots_for_jobs(self, job_ids: builtins.list[str]) -> int:
        """Delete all diff snapshots belonging to the given jobs. Returns count deleted."""
        from sqlalchemy import delete

        del_result = await self._session.execute(delete(DiffSnapshotRow).where(DiffSnapshotRow.job_id.in_(job_ids)))
        await self._session.flush()
        return int(del_result.rowcount)  # type: ignore[attr-defined]  # CursorResult.rowcount not in generic stub
