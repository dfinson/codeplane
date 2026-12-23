"""Tests for JobRepository persistence mappings."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from sqlalchemy import event as sa_event
from sqlalchemy import text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend.models.db import JobRow
from backend.models.domain import JobState, StateConflictError
from backend.persistence.database import _set_sqlite_pragmas
from backend.persistence.job_repo import JobRepository
from backend.persistence.project_repo import ProjectRepository
from backend.tests.schema import create_schema
from backend.tests.unit.conftest import make_job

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


class TestJobRepository:
    @pytest.mark.asyncio
    async def test_create_and_get_round_trips_project_id(self, session: AsyncSession) -> None:
        project_repo = ProjectRepository(session)
        await project_repo.create("proj-1", "Payments", ["/repos/test"])

        repo = JobRepository(session)
        job = make_job(project_id="proj-1", state=JobState.preparing)
        await repo.create(job)
        await session.commit()

        fetched = await repo.get(job.id)

        assert fetched is not None
        assert fetched.project_id == "proj-1"
        assert fetched.repo == "/repos/test"

    @pytest.mark.asyncio
    async def test_active_worktree_keep_names_preparing_job_without_path(self, session: AsyncSession) -> None:
        await ProjectRepository(session).create("proj-1", "Payments", ["/repos/test"])
        repo = JobRepository(session)
        await repo.create(make_job(id="job-prep", state=JobState.preparing, worktree_name="named-wt"))
        await repo.create(make_job(id="job-run", state=JobState.running, worktree_path="/repos/test/.wt/job-run"))
        await repo.create(make_job(id="job-done", state=JobState.completed, worktree_path="/repos/test/.wt/job-done"))
        await session.commit()

        paths, names = await repo.list_active_worktree_keep()

        assert paths == ["/repos/test/.wt/job-run"]
        assert set(names) == {"named-wt", "job-prep", "job-run"}

    @pytest.mark.asyncio
    async def test_resume_claim_refuses_a_cancel_committed_after_the_state_check(self, session: AsyncSession) -> None:
        await ProjectRepository(session).create("proj-1", "Payments", ["/repos/test"])
        repo = JobRepository(session)
        await repo.create(make_job(id="job-1", state=JobState.review))
        await session.commit()
        checked = await repo.get("job-1")
        assert checked is not None and checked.state == JobState.review

        await session.execute(update(JobRow).where(JobRow.id == "job-1").values(state=JobState.canceled))
        await session.commit()

        with pytest.raises(StateConflictError):
            await repo.reset_for_resume("job-1", 2, expected_states={JobState.review})
        await session.rollback()
        after = await repo.get("job-1")
        assert after is not None and after.state == JobState.canceled

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("stored", "reset"), [(JobState.canceled, False), (JobState.running, True)])
    async def test_recovery_reset_refuses_a_cancel_committed_after_the_state_check(
        self, session: AsyncSession, stored: JobState, reset: bool
    ) -> None:
        await ProjectRepository(session).create("proj-1", "Payments", ["/repos/test"])
        repo = JobRepository(session)
        await repo.create(make_job(id="job-1", state=JobState.running))
        await session.commit()
        await session.execute(update(JobRow).where(JobRow.id == "job-1").values(state=stored))
        await session.commit()

        active = (JobState.running, JobState.waiting_for_approval)
        if reset:
            await repo.reset_for_recovery("job-1", 2, expected_states=active)
            await session.commit()
        else:
            with pytest.raises(StateConflictError):
                await repo.reset_for_recovery("job-1", 2, expected_states=active)
            await session.rollback()
        after = await repo.get("job-1")
        assert after is not None
        assert after.state == stored
        assert after.session_count == (2 if reset else 1)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("kwargs", "claimed"), [({}, False), ({"allow_terminal": False}, False), ({"allow_terminal": True}, True)]
    )
    async def test_start_claim_revives_a_canceled_job_only_when_asked(
        self, session: AsyncSession, kwargs: dict[str, bool], claimed: bool
    ) -> None:
        await ProjectRepository(session).create("proj-1", "Payments", ["/repos/test"])
        repo = JobRepository(session)
        await repo.create(make_job(id="job-1", state=JobState.canceled))
        await session.commit()

        assert await repo.claim_for_start("job-1", **kwargs) is claimed
        await session.commit()
        after = await repo.get("job-1")
        assert after is not None
        assert after.state == (JobState.running if claimed else JobState.canceled)

    @pytest.mark.asyncio
    async def test_row_update_reads_another_writers_commit_not_the_cached_row(self, session: AsyncSession) -> None:
        await ProjectRepository(session).create("proj-1", "Payments", ["/repos/test"])
        repo = JobRepository(session)
        await repo.create(make_job(id="job-1", state=JobState.review))
        await session.commit()
        await repo.update_pr_url("job-1", "https://example.test/pr/1")
        await session.commit()

        # Cache the row, then let a Core write move the PR forward without updating the cached copy.
        cached = await session.get(JobRow, "job-1")
        assert cached is not None
        await session.execute(
            text("UPDATE jobs SET pr_url = :url, pr_state = 'MERGED' WHERE id = 'job-1'"),
            {"url": "https://example.test/pr/2"},
        )

        # The stale copy still reads pr_state=None, so clearing it from that copy would flush nothing.
        assert (cached.pr_url, cached.pr_state) == ("https://example.test/pr/1", None)
        await repo.update_pr_url("job-1", "https://example.test/pr/3")
        await session.commit()
        row = (await session.execute(text("SELECT pr_url, pr_state FROM jobs WHERE id = 'job-1'"))).one()
        assert tuple(row) == ("https://example.test/pr/3", None)

    @pytest.mark.asyncio
    async def test_resume_claim_runs_a_job_still_in_an_expected_state(self, session: AsyncSession) -> None:
        await ProjectRepository(session).create("proj-1", "Payments", ["/repos/test"])
        repo = JobRepository(session)
        await repo.create(make_job(id="job-1", state=JobState.review))
        await session.commit()

        await repo.reset_for_resume("job-1", 2, expected_states={JobState.review})
        await session.commit()
        after = await repo.get("job-1")
        assert after is not None and after.state == JobState.running and after.session_count == 2
