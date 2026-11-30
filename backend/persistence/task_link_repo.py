"""TaskLink persistence — the sole store for ingested/assigned task nodes (Story 4.2, AD-9)."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime

from sqlalchemy import delete, literal, select, update

from backend.models.db import ApprovalRow, JobRow, TaskLinkDependencyRow, TaskLinkRow
from backend.models.domain import ApprovalResolution, TaskLink, TaskLinkState
from backend.persistence.repository import BaseRepository

TASK_LINK_OUTPUT_ROUTES = frozenset({"tracker_write"})


class TaskLinkRepository(BaseRepository):
    """Database access for TaskLink records.

    Upserts are matched by ``(project_id, repo_path, story_node_id)`` — never
    a bare ``story_node_id``, since that is only unique within one repo
    (AD-9). Manually-assigned TaskLinks (``story_node_id`` null,
    ``tracker_ticket_ref`` set — Story 4.3, not yet implemented) are always
    inserted fresh since there is no natural upsert key for them here.
    """

    @staticmethod
    def _to_domain(row: TaskLinkRow, depends_on: list[str] | None = None) -> TaskLink:
        return TaskLink(
            id=row.id,
            project_id=row.project_id,
            repo_path=row.repo_path,
            story_node_id=row.story_node_id,
            depends_on=list(depends_on or []),
            chain_root_id=row.chain_root_id or row.id,
            state=TaskLinkState(row.state),
            job_id=row.job_id,
            tracker_link_id=row.tracker_link_id,
            tracker_ticket_ref=row.tracker_ticket_ref,
            prompt_override=row.prompt_override,
            epic_id=row.epic_id,
            output_routes=json.loads(row.output_routes or "[]"),
            created_at=row.created_at,
            updated_at=row.updated_at,
        )

    async def _dependencies(self, task_link_ids: list[str]) -> dict[str, list[str]]:
        """Predecessor IDs per TaskLink, in declared order."""
        edges: dict[str, list[str]] = {task_link_id: [] for task_link_id in task_link_ids}
        if not task_link_ids:
            return edges
        result = await self._session.execute(
            select(TaskLinkDependencyRow.task_link_id, TaskLinkDependencyRow.depends_on_task_link_id)
            .where(TaskLinkDependencyRow.task_link_id.in_(task_link_ids))
            .order_by(TaskLinkDependencyRow.task_link_id, TaskLinkDependencyRow.position)
        )
        for task_link_id, depends_on_id in result.all():
            edges[task_link_id].append(depends_on_id)
        return edges

    async def _hydrate(self, rows: list[TaskLinkRow]) -> list[TaskLink]:
        edges = await self._dependencies([row.id for row in rows])
        return [self._to_domain(row, edges[row.id]) for row in rows]

    async def _hydrate_one(self, row: TaskLinkRow | None) -> TaskLink | None:
        if row is None:
            return None
        return (await self._hydrate([row]))[0]

    @staticmethod
    def _validated_output_routes(raw: object) -> list[str]:
        if raw is None:
            return []
        if not isinstance(raw, list):
            raise ValueError("TaskLink output_routes must be a list.")
        routes = [str(route) for route in raw]
        unknown = sorted(set(routes) - TASK_LINK_OUTPUT_ROUTES)
        if unknown:
            raise ValueError(f"Unknown TaskLink output routes: {unknown}. Allowed: {sorted(TASK_LINK_OUTPUT_ROUTES)}")
        return list(dict.fromkeys(routes))

    @staticmethod
    def _optional_identifier(raw: object, field: str) -> str | None:
        if raw is None:
            return None
        value = str(raw).strip()
        if not value:
            raise ValueError(f"TaskLink {field} must be a non-empty string when set.")
        return value

    async def create_manual(
        self,
        *,
        project_id: str,
        repo_path: str,
        tracker_link_id: str | None = None,
        tracker_ticket_ref: str,
        prompt_override: str,
        output_routes: list[str] | None = None,
    ) -> TaskLink:
        """Insert a fresh manually-assigned TaskLink without story backing."""
        if not tracker_ticket_ref.strip():
            raise ValueError("A manual TaskLink requires a tracker ticket reference.")
        now = datetime.now(UTC)
        row = TaskLinkRow(
            id=str(uuid.uuid4()),
            project_id=project_id,
            repo_path=repo_path,
            story_node_id=None,
            chain_root_id="",
            state=TaskLinkState.ready,
            job_id=None,
            tracker_link_id=tracker_link_id,
            tracker_ticket_ref=tracker_ticket_ref,
            prompt_override=prompt_override,
            epic_id=None,
            output_routes=json.dumps(self._validated_output_routes(output_routes)),
            created_at=now,
            updated_at=now,
        )
        row.chain_root_id = row.id
        self._session.add(row)
        await self._session.flush()
        return self._to_domain(row)

    async def upsert_many(
        self,
        project_id: str,
        entries: list[dict[str, object]],
    ) -> list[TaskLink]:
        """Upsert a batch of story-backed TaskLinks for a Project.

        Each entry must contain ``repo_path`` and ``story_node_id`` and may
        contain ``depends_on``, ``epic_id`` and ``output_routes``. A
        dependency is either a predecessor TaskLink ID or a
        ``"{repo_path}::{story_node_id}"`` key naming a TaskLink of the same
        Project (in this batch or already stored). Unresolvable or
        self-referencing dependencies raise ``ValueError``: every stored edge
        references a real TaskLink. Matched by
        ``(project_id, repo_path, story_node_id)``; re-ingestion never creates
        duplicate rows and replaces each entry's dependency edges.
        """
        now = datetime.now(UTC)
        prepared: list[tuple[TaskLinkRow, list[str]]] = []
        for entry in entries:
            repo_path = str(entry["repo_path"])
            story_node_id = self._optional_identifier(entry.get("story_node_id"), "story_node_id")
            if story_node_id is None:
                raise ValueError("Upserted TaskLinks require a story_node_id.")
            raw_depends_on = entry.get("depends_on") or []
            if not isinstance(raw_depends_on, list):
                raise ValueError("TaskLink depends_on must be a list.")
            depends_on = [str(dependency) for dependency in raw_depends_on]
            epic_id = self._optional_identifier(entry.get("epic_id"), "epic_id")
            output_routes = self._validated_output_routes(entry.get("output_routes", []))

            stmt = select(TaskLinkRow).where(
                TaskLinkRow.project_id == project_id,
                TaskLinkRow.repo_path == repo_path,
                TaskLinkRow.story_node_id == story_node_id,
            )
            result = await self._session.execute(stmt)
            row = result.scalar_one_or_none()

            if row is None:
                row = TaskLinkRow(
                    id=str(uuid.uuid4()),
                    project_id=project_id,
                    repo_path=repo_path,
                    story_node_id=story_node_id,
                    chain_root_id="",
                    state=TaskLinkState.ready if not depends_on else TaskLinkState.waiting,
                    epic_id=epic_id,
                    output_routes=json.dumps(output_routes),
                    created_at=now,
                    updated_at=now,
                )
                row.chain_root_id = row.id
                self._session.add(row)
            else:
                row.epic_id = epic_id
                row.output_routes = json.dumps(output_routes)
                if row.job_id is None and row.state in {
                    TaskLinkState.waiting,
                    TaskLinkState.ready,
                }:
                    row.state = TaskLinkState.ready if not depends_on else TaskLinkState.waiting
                row.updated_at = now
            prepared.append((row, depends_on))
        await self._session.flush()

        all_result = await self._session.execute(select(TaskLinkRow).where(TaskLinkRow.project_id == project_id))
        all_rows = list(all_result.scalars().all())
        by_id = {row.id: row for row in all_rows}
        by_key = {f"{row.repo_path}::{row.story_node_id}": row for row in all_rows if row.story_node_id is not None}
        for row, depends_on in prepared:
            resolved: list[str] = []
            for dependency in depends_on:
                target = by_id.get(dependency) or by_key.get(dependency)
                if target is None:
                    raise ValueError(f"TaskLink dependency {dependency!r} does not name a TaskLink in this Project.")
                if target.id == row.id:
                    raise ValueError(f"TaskLink {row.id!r} cannot depend on itself.")
                if target.id not in resolved:
                    resolved.append(target.id)
            await self._session.execute(
                delete(TaskLinkDependencyRow).where(TaskLinkDependencyRow.task_link_id == row.id)
            )
            for position, depends_on_id in enumerate(resolved):
                self._session.add(
                    TaskLinkDependencyRow(
                        task_link_id=row.id,
                        depends_on_task_link_id=depends_on_id,
                        project_id=project_id,
                        position=position,
                    )
                )
        await self._session.flush()

        # A chain is the connected component formed by dependency edges. Use
        # the earliest root node's persisted ID as a stable identity shared by
        # every branch and successor in that component.
        edges = await self._dependencies(list(by_id))
        adjacency: dict[str, set[str]] = {row_id: set() for row_id in by_id}
        for row_id, predecessors in edges.items():
            for predecessor in predecessors:
                adjacency[row_id].add(predecessor)
                adjacency[predecessor].add(row_id)

        visited: set[str] = set()
        for row in all_rows:
            if row.id in visited:
                continue
            stack = [row.id]
            component: list[TaskLinkRow] = []
            while stack:
                current_id = stack.pop()
                if current_id in visited:
                    continue
                visited.add(current_id)
                component.append(by_id[current_id])
                stack.extend(adjacency[current_id] - visited)
            roots = [item for item in component if not edges[item.id]]
            chain_root_id = min(item.id for item in roots or component)
            for item in component:
                item.chain_root_id = chain_root_id
        await self._session.flush()

        return [self._to_domain(row, edges[row.id]) for row, _ in prepared]

    async def list_by_project(self, project_id: str) -> list[TaskLink]:
        """List every TaskLink for a Project, ordered by creation time."""
        stmt = select(TaskLinkRow).where(TaskLinkRow.project_id == project_id).order_by(TaskLinkRow.created_at)
        result = await self._session.execute(stmt)
        return await self._hydrate(list(result.scalars().all()))

    async def get(self, task_link_id: str) -> TaskLink | None:
        """Retrieve a single TaskLink by ID, or ``None`` if not found (Story 5.3)."""
        stmt = select(TaskLinkRow).where(TaskLinkRow.id == task_link_id).execution_options(populate_existing=True)
        result = await self._session.execute(stmt)
        return await self._hydrate_one(result.scalar_one_or_none())

    async def get_by_job_id(self, job_id: str) -> TaskLink | None:
        """Find the TaskLink whose ``job_id`` matches, or ``None`` if none does."""
        stmt = select(TaskLinkRow).where(TaskLinkRow.job_id == job_id)
        result = await self._session.execute(stmt)
        return await self._hydrate_one(result.scalar_one_or_none())

    async def list_legacy_unlinked_starting(self) -> list[TaskLink]:
        """Startup-only repair candidates; never release these during admission."""
        result = await self._session.execute(
            select(TaskLinkRow)
            .where(
                TaskLinkRow.job_id.is_(None),
                TaskLinkRow.state == TaskLinkState.starting,
            )
            .order_by(TaskLinkRow.created_at, TaskLinkRow.id)
        )
        return await self._hydrate(list(result.scalars().all()))

    async def list_linked(self) -> list[TaskLink]:
        """Startup recovery inputs, including historical completed predecessors."""
        result = await self._session.execute(
            select(TaskLinkRow)
            .where(TaskLinkRow.job_id.is_not(None))
            .order_by(
                TaskLinkRow.created_at,
                TaskLinkRow.id,
            )
        )
        return await self._hydrate(list(result.scalars().all()))

    async def list_approved_legacy_starts(self) -> list[tuple[TaskLink, str]]:
        """Find retained legacy start associations even when the owner Job has no task."""
        result = await self._session.execute(
            select(TaskLinkRow, ApprovalRow.job_id)
            .join(ApprovalRow, ApprovalRow.proposed_action == literal("spawn_task:") + TaskLinkRow.id)
            .join(
                JobRow,
                (JobRow.id == ApprovalRow.job_id) & (JobRow.project_id == TaskLinkRow.project_id),
            )
            .where(TaskLinkRow.job_id.is_(None), ApprovalRow.resolution == ApprovalResolution.approved)
            .order_by(ApprovalRow.requested_at, ApprovalRow.id)
        )
        pairs = list(result.all())
        links = await self._hydrate([row for row, _ in pairs])
        return [(link, owner_job_id) for link, (_, owner_job_id) in zip(links, pairs, strict=True)]

    async def compare_and_set_state(
        self,
        task_link_id: str,
        state: TaskLinkState,
        *,
        expected_state: TaskLinkState,
        expected_job_id: str | None,
    ) -> TaskLink | None:
        """Project only the state/link version read by the caller; never steal a start."""
        stmt = (
            update(TaskLinkRow)
            .where(
                TaskLinkRow.id == task_link_id,
                TaskLinkRow.state == expected_state,
                TaskLinkRow.job_id == expected_job_id,
            )
            .values(state=state, updated_at=datetime.now(UTC))
        )
        result = await self._session.execute(stmt)
        await self._session.flush()
        if result.rowcount == 0:  # type: ignore[attr-defined]
            return None
        return await self.get(task_link_id)

    async def set_job_id(self, task_link_id: str, job_id: str) -> TaskLink | None:
        """Legacy link assignment, guarded against double-spawn and live claims."""
        stmt = (
            update(TaskLinkRow)
            .where(
                TaskLinkRow.id == task_link_id,
                TaskLinkRow.job_id.is_(None),
                TaskLinkRow.state != TaskLinkState.starting,
            )
            .values(job_id=job_id, updated_at=datetime.now(UTC))
        )
        result = await self._session.execute(stmt)
        await self._session.flush()
        if result.rowcount == 0:  # type: ignore[attr-defined]
            return None
        return await self.get(task_link_id)

    async def claim_ready(self, task_link_id: str) -> TaskLink | None:
        """Claim within the caller's Job/attachment transaction; do not commit alone."""
        stmt = (
            update(TaskLinkRow)
            .where(
                TaskLinkRow.id == task_link_id,
                TaskLinkRow.state == TaskLinkState.ready,
                TaskLinkRow.job_id.is_(None),
            )
            .values(state=TaskLinkState.starting, updated_at=datetime.now(UTC))
        )
        result = await self._session.execute(stmt)
        await self._session.flush()
        if result.rowcount == 0:  # type: ignore[attr-defined]
            return None
        return await self.get(task_link_id)

    async def claim_ready_and_commit(self, task_link_id: str) -> TaskLink | None:
        """Legacy compatibility only; production starts must use TaskExecutionService.

        Retained for old callers and recovery fixtures that reproduce an
        abandoned pre-upgrade claim. New starts never commit a jobless claim.
        """
        claimed = await self.claim_ready(task_link_id)
        await self._session.commit()
        return claimed

    async def recover_start_claim(self, task_link_id: str) -> TaskLink | None:
        """Legacy failed-insert rollback; not used by application task execution."""
        await self._session.rollback()
        stmt = (
            update(TaskLinkRow)
            .where(
                TaskLinkRow.id == task_link_id,
                TaskLinkRow.state == TaskLinkState.starting,
                TaskLinkRow.job_id.is_(None),
            )
            .values(state=TaskLinkState.ready, updated_at=datetime.now(UTC))
        )
        await self._session.execute(stmt)
        await self._session.commit()
        return await self.get(task_link_id)

    async def attach_claimed_job(
        self,
        task_link_id: str,
        job_id: str,
        *,
        state: TaskLinkState = TaskLinkState.running,
    ) -> TaskLink | None:
        """Attach a Job inside the same transaction that claimed the TaskLink."""
        stmt = (
            update(TaskLinkRow)
            .where(
                TaskLinkRow.id == task_link_id,
                TaskLinkRow.state == TaskLinkState.starting,
                TaskLinkRow.job_id.is_(None),
            )
            .values(job_id=job_id, state=state, updated_at=datetime.now(UTC))
        )
        result = await self._session.execute(stmt)
        await self._session.flush()
        if result.rowcount == 0:  # type: ignore[attr-defined]
            return None
        return await self.get(task_link_id)

    async def set_state(self, task_link_id: str, state: TaskLinkState) -> TaskLink | None:
        """Compatibility transition; protect an unlinked start from stale projections."""
        current = await self.get(task_link_id)
        if current is None or (current.job_id is None and current.state == TaskLinkState.starting):
            return None
        if state in {TaskLinkState.ready, TaskLinkState.waiting} and current.job_id is not None:
            return None
        return await self.compare_and_set_state(
            task_link_id,
            state,
            expected_state=current.state,
            expected_job_id=current.job_id,
        )
