"""Tests for TaskLinkRepository — upsert-by-natural-key and project listing (Story 4.2, AD-9)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import event as sa_event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend.models.db import JobRow
from backend.models.domain import JobState, TaskLinkState
from backend.persistence.database import _set_sqlite_pragmas
from backend.persistence.project_repo import ProjectRepository
from backend.persistence.task_link_repo import TaskLinkRepository
from backend.tests.schema import create_schema

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator


@pytest.fixture
async def session() -> AsyncGenerator[AsyncSession, None]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sa_event.listen(engine.sync_engine, "connect", _set_sqlite_pragmas)
    async with engine.begin() as conn:
        await create_schema(conn)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as sess:
        yield sess
    await engine.dispose()


async def _make_project(session: AsyncSession) -> str:
    project_repo = ProjectRepository(session)
    project = await project_repo.create("proj-1", "Test Project", ["/repo/a", "/repo/b"])
    await session.commit()
    return project.id


async def _make_job(session: AsyncSession, job_id: str, project_id: str = "proj-1") -> None:
    now = datetime.now(UTC)
    session.add(
        JobRow(
            id=job_id,
            repo="/repo/a",
            project_id=project_id,
            prompt="do the thing",
            state=JobState.completed,
            base_ref="main",
            permission_mode="full_auto",
            preset="autonomous",
            sdk="copilot",
            created_at=now,
            updated_at=now,
        )
    )
    await session.commit()


class TestTaskLinkRepoUpsert:
    @pytest.mark.asyncio
    async def test_upsert_inserts_new_rows(self, session: AsyncSession) -> None:
        project_id = await _make_project(session)
        repo = TaskLinkRepository(session)

        results = await repo.upsert_many(
            project_id,
            [
                {
                    "repo_path": "/repo/a",
                    "story_node_id": "1-1-task",
                    "depends_on": [],
                    "epic_id": "epic-1",
                },
                {
                    "repo_path": "/repo/a",
                    "story_node_id": "1-2-task",
                    "depends_on": ["/repo/a::1-1-task"],
                    "epic_id": "epic-1",
                },
            ],
        )
        await session.commit()

        assert len(results) == 2
        listed = await repo.list_by_project(project_id)
        assert {t.story_node_id for t in listed} == {"1-1-task", "1-2-task"}
        second = next(t for t in listed if t.story_node_id == "1-2-task")
        first = next(t for t in listed if t.story_node_id == "1-1-task")
        assert second.depends_on == [first.id]
        assert second.epic_id == "epic-1"
        assert second.chain_root_id == first.id
        assert first.chain_root_id == first.id

    @pytest.mark.asyncio
    async def test_upsert_matches_by_project_repo_story_node(self, session: AsyncSession) -> None:
        project_id = await _make_project(session)
        repo = TaskLinkRepository(session)

        await repo.upsert_many(
            project_id,
            [
                {
                    "repo_path": "/repo/a",
                    "story_node_id": "1-1-task",
                    "depends_on": [],
                    "epic_id": None,
                }
            ],
        )
        await session.commit()

        # Re-ingest with an updated depends_on — must update, not duplicate.
        await repo.upsert_many(
            project_id,
            [
                {
                    "repo_path": "/repo/b",
                    "story_node_id": "2-1-task",
                    "depends_on": [],
                    "epic_id": None,
                },
                {
                    "repo_path": "/repo/a",
                    "story_node_id": "1-1-task",
                    "depends_on": ["/repo/b::2-1-task"],
                    "epic_id": "epic-1",
                },
            ],
        )
        await session.commit()

        listed = await repo.list_by_project(project_id)
        assert len(listed) == 2
        updated = next(t for t in listed if t.repo_path == "/repo/a")
        predecessor = next(t for t in listed if t.repo_path == "/repo/b")
        assert updated.depends_on == [predecessor.id]
        assert updated.epic_id == "epic-1"

    @pytest.mark.asyncio
    async def test_same_story_node_id_different_repo_is_distinct(self, session: AsyncSession) -> None:
        project_id = await _make_project(session)
        repo = TaskLinkRepository(session)

        await repo.upsert_many(
            project_id,
            [
                {
                    "repo_path": "/repo/a",
                    "story_node_id": "T001",
                    "depends_on": [],
                    "epic_id": None,
                },
                {
                    "repo_path": "/repo/b",
                    "story_node_id": "T001",
                    "depends_on": [],
                    "epic_id": None,
                },
            ],
        )
        await session.commit()

        listed = await repo.list_by_project(project_id)
        assert len(listed) == 2
        assert {t.repo_path for t in listed} == {"/repo/a", "/repo/b"}

    @pytest.mark.asyncio
    async def test_list_by_project_empty(self, session: AsyncSession) -> None:
        project_id = await _make_project(session)
        repo = TaskLinkRepository(session)
        assert await repo.list_by_project(project_id) == []


class TestCreateManual:
    @pytest.mark.asyncio
    async def test_creates_manual_task_link_without_story_backing(self, session: AsyncSession) -> None:
        project_id = await _make_project(session)
        repo = TaskLinkRepository(session)

        created = await repo.create_manual(
            project_id=project_id,
            repo_path="/repo/a",
            tracker_ticket_ref="JIRA-123",
            prompt_override="Implement the ticket",
            output_routes=["tracker_write"],
        )
        await session.commit()

        assert created.project_id == project_id
        assert created.repo_path == "/repo/a"
        assert created.tracker_ticket_ref == "JIRA-123"
        assert created.prompt_override == "Implement the ticket"
        assert created.story_node_id is None
        assert created.depends_on == []
        assert created.job_id is None
        assert created.epic_id is None
        assert created.output_routes == ["tracker_write"]

    @pytest.mark.asyncio
    async def test_same_ticket_ref_creates_independent_persisted_rows(self, session: AsyncSession) -> None:
        project_id = await _make_project(session)
        repo = TaskLinkRepository(session)

        first = await repo.create_manual(
            project_id=project_id,
            repo_path="/repo/a",
            tracker_ticket_ref="JIRA-123",
            prompt_override="Implement part one",
        )
        second = await repo.create_manual(
            project_id=project_id,
            repo_path="/repo/a",
            tracker_ticket_ref="JIRA-123",
            prompt_override="Implement part two",
        )
        await session.commit()

        listed = await repo.list_by_project(project_id)
        assert first.id != second.id
        assert [task.tracker_ticket_ref for task in listed] == ["JIRA-123", "JIRA-123"]
        assert [task.prompt_override for task in listed] == [
            "Implement part one",
            "Implement part two",
        ]
        assert all(task.story_node_id is None for task in listed)
        assert first.chain_root_id == first.id
        assert second.chain_root_id == second.id


class TestSetJobIdAndGetByJobId:
    """Story 4.5: guarded job_id assignment (AC #3) and completion lookup (AC #1)."""

    @pytest.mark.asyncio
    async def test_set_job_id_persists_and_returns_updated_task_link(self, session: AsyncSession) -> None:
        project_id = await _make_project(session)
        repo = TaskLinkRepository(session)

        created = await repo.upsert_many(
            project_id,
            [{"repo_path": "/repo/a", "story_node_id": "1-1-task", "depends_on": [], "epic_id": None}],
        )
        await session.commit()
        task_link_id = created[0].id
        await _make_job(session, "job-123")

        updated = await repo.set_job_id(task_link_id, "job-123")
        await session.commit()

        assert updated is not None
        assert updated.job_id == "job-123"

        listed = await repo.list_by_project(project_id)
        assert listed[0].job_id == "job-123"

    @pytest.mark.asyncio
    async def test_set_job_id_is_a_no_op_once_already_set(self, session: AsyncSession) -> None:
        project_id = await _make_project(session)
        repo = TaskLinkRepository(session)

        created = await repo.upsert_many(
            project_id,
            [{"repo_path": "/repo/a", "story_node_id": "1-1-task", "depends_on": [], "epic_id": None}],
        )
        await session.commit()
        task_link_id = created[0].id
        await _make_job(session, "job-123")
        await _make_job(session, "job-456")

        first = await repo.set_job_id(task_link_id, "job-123")
        await session.commit()
        assert first is not None and first.job_id == "job-123"

        # Second attempt with a different job id must be rejected — a
        # TaskLink is never spawned a second time (Story 4.5, AC #3).
        second = await repo.set_job_id(task_link_id, "job-456")
        await session.commit()
        assert second is None

        listed = await repo.list_by_project(project_id)
        assert listed[0].job_id == "job-123"

    @pytest.mark.asyncio
    async def test_set_job_id_returns_none_for_missing_row(self, session: AsyncSession) -> None:
        repo = TaskLinkRepository(session)
        result = await repo.set_job_id("does-not-exist", "job-1")
        assert result is None

    @pytest.mark.asyncio
    async def test_get_by_job_id_finds_matching_row(self, session: AsyncSession) -> None:
        project_id = await _make_project(session)
        repo = TaskLinkRepository(session)

        created = await repo.upsert_many(
            project_id,
            [{"repo_path": "/repo/a", "story_node_id": "1-1-task", "depends_on": [], "epic_id": None}],
        )
        await session.commit()
        await _make_job(session, "job-123")
        await repo.set_job_id(created[0].id, "job-123")
        await session.commit()

        found = await repo.get_by_job_id("job-123")
        assert found is not None
        assert found.id == created[0].id

    @pytest.mark.asyncio
    async def test_get_by_job_id_returns_none_when_absent(self, session: AsyncSession) -> None:
        repo = TaskLinkRepository(session)
        assert await repo.get_by_job_id("does-not-exist") is None


class TestTaskLinkLifecycle:
    @pytest.mark.asyncio
    async def test_ingestion_assigns_ready_and_waiting_states(self, session: AsyncSession) -> None:
        project_id = await _make_project(session)
        repo = TaskLinkRepository(session)
        links = await repo.upsert_many(
            project_id,
            [
                {"repo_path": "/repo/a", "story_node_id": "root", "depends_on": [], "epic_id": None},
                {
                    "repo_path": "/repo/a",
                    "story_node_id": "dependent",
                    "depends_on": ["/repo/a::root"],
                    "epic_id": None,
                },
            ],
        )
        assert [link.state for link in links] == [TaskLinkState.ready, TaskLinkState.waiting]

    @pytest.mark.asyncio
    async def test_claim_precedes_job_attachment_and_only_one_claim_wins(
        self,
        session: AsyncSession,
    ) -> None:
        project_id = await _make_project(session)
        repo = TaskLinkRepository(session)
        task_link = (
            await repo.upsert_many(
                project_id,
                [{"repo_path": "/repo/a", "story_node_id": "root", "depends_on": [], "epic_id": None}],
            )
        )[0]

        claimed = await repo.claim_ready_and_commit(task_link.id)
        duplicate_claim = await repo.claim_ready_and_commit(task_link.id)
        assert claimed is not None and claimed.state == TaskLinkState.starting
        assert duplicate_claim is None

        await _make_job(session, "job-claimed")
        attached = await repo.attach_claimed_job(task_link.id, "job-claimed")
        assert attached is not None
        assert attached.job_id == "job-claimed"
        assert attached.state == TaskLinkState.running

    @pytest.mark.asyncio
    async def test_recover_claim_rolls_back_pending_job_and_restores_ready_state(
        self,
        session: AsyncSession,
    ) -> None:
        project_id = await _make_project(session)
        repo = TaskLinkRepository(session)
        task_link = (
            await repo.upsert_many(
                project_id,
                [{"repo_path": "/repo/a", "story_node_id": "root", "depends_on": [], "epic_id": None}],
            )
        )[0]
        claimed = await repo.claim_ready_and_commit(task_link.id)
        assert claimed is not None and claimed.state == TaskLinkState.starting

        now = datetime.now(UTC)
        session.add(
            JobRow(
                id="job-not-attached",
                repo="/repo/a",
                project_id=project_id,
                prompt="do the thing",
                state=JobState.preparing,
                base_ref="main",
                permission_mode="full_auto",
                preset="autonomous",
                sdk="copilot",
                created_at=now,
                updated_at=now,
            )
        )
        await session.flush()

        recovered = await repo.recover_start_claim(task_link.id)

        assert recovered is not None and recovered.state == TaskLinkState.ready
        assert await session.get(JobRow, "job-not-attached") is None


class TestTaskLinkDependencies:
    async def _graph(self, session: AsyncSession) -> tuple[str, dict[str, str]]:
        project_id = await _make_project(session)
        links = await TaskLinkRepository(session).upsert_many(
            project_id,
            [
                {"repo_path": "/repo/a", "story_node_id": "first"},
                {"repo_path": "/repo/a", "story_node_id": "second"},
                {
                    "repo_path": "/repo/a",
                    "story_node_id": "third",
                    "depends_on": ["/repo/a::second", "/repo/a::first", "/repo/a::second"],
                },
            ],
        )
        await session.commit()
        return project_id, {link.story_node_id or "": link.id for link in links}

    @pytest.mark.asyncio
    async def test_edges_are_rows_in_declared_order(self, session: AsyncSession) -> None:
        from sqlalchemy import select

        from backend.models.db import TaskLinkDependencyRow

        _, ids = await self._graph(session)

        rows = (await session.execute(select(TaskLinkDependencyRow).order_by(TaskLinkDependencyRow.position))).scalars()
        assert [(row.task_link_id, row.depends_on_task_link_id, row.position) for row in rows] == [
            (ids["third"], ids["second"], 0),
            (ids["third"], ids["first"], 1),
        ]
        third = await TaskLinkRepository(session).get(ids["third"])
        assert third is not None
        assert third.depends_on == [ids["second"], ids["first"]]
        assert third.state == TaskLinkState.waiting

    @pytest.mark.asyncio
    async def test_deleting_predecessor_cascades_its_edges(self, session: AsyncSession) -> None:
        from sqlalchemy import delete

        from backend.models.db import TaskLinkRow

        _, ids = await self._graph(session)

        await session.execute(delete(TaskLinkRow).where(TaskLinkRow.id == ids["second"]))
        await session.commit()

        third = await TaskLinkRepository(session).get(ids["third"])
        assert third is not None
        assert third.depends_on == [ids["first"]]

    @pytest.mark.asyncio
    async def test_unresolved_and_self_dependencies_are_rejected(self, session: AsyncSession) -> None:
        project_id = await _make_project(session)
        repo = TaskLinkRepository(session)

        with pytest.raises(ValueError, match="does not name a TaskLink"):
            await repo.upsert_many(
                project_id,
                [{"repo_path": "/repo/a", "story_node_id": "x", "depends_on": ["/repo/a::missing"]}],
            )
        await session.rollback()
        with pytest.raises(ValueError, match="cannot depend on itself"):
            await repo.upsert_many(
                project_id,
                [{"repo_path": "/repo/a", "story_node_id": "x", "depends_on": ["/repo/a::x"]}],
            )

    @pytest.mark.asyncio
    async def test_unknown_output_route_and_blank_identifiers_are_rejected(self, session: AsyncSession) -> None:
        project_id = await _make_project(session)
        repo = TaskLinkRepository(session)

        with pytest.raises(ValueError, match="Unknown TaskLink output routes"):
            await repo.upsert_many(
                project_id,
                [{"repo_path": "/repo/a", "story_node_id": "x", "output_routes": ["email"]}],
            )
        with pytest.raises(ValueError, match="epic_id"):
            await repo.upsert_many(project_id, [{"repo_path": "/repo/a", "story_node_id": "x", "epic_id": " "}])

    @pytest.mark.asyncio
    async def test_schema_rejects_self_and_cross_project_edges(self, session: AsyncSession) -> None:
        from sqlalchemy.exc import IntegrityError

        from backend.models.db import TaskLinkDependencyRow

        project_id, ids = await self._graph(session)
        await ProjectRepository(session).create("proj-2", "Other Project", ["/repo/c"])
        other = await TaskLinkRepository(session).upsert_many(
            "proj-2", [{"repo_path": "/repo/c", "story_node_id": "elsewhere"}]
        )
        await session.commit()

        session.add(
            TaskLinkDependencyRow(
                task_link_id=ids["first"], depends_on_task_link_id=ids["first"], project_id=project_id
            )
        )
        with pytest.raises(IntegrityError):
            await session.flush()
        await session.rollback()

        session.add(
            TaskLinkDependencyRow(task_link_id=ids["first"], depends_on_task_link_id=other[0].id, project_id=project_id)
        )
        with pytest.raises(IntegrityError):
            await session.flush()
        await session.rollback()

    @pytest.mark.asyncio
    async def test_schema_rejects_unknown_state_and_non_array_routes(self, session: AsyncSession) -> None:
        from sqlalchemy import update
        from sqlalchemy.exc import IntegrityError

        from backend.models.db import TaskLinkRow

        _, ids = await self._graph(session)

        for values in ({"state": "bogus"}, {"output_routes": '{"route": 1}'}, {"story_node_id": " "}):
            with pytest.raises(IntegrityError):
                await session.execute(update(TaskLinkRow).where(TaskLinkRow.id == ids["first"]).values(**values))
            await session.rollback()
