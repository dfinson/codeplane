"""Tests for the JobService and state machine."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import event as sa_event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

from backend.config import CPLConfig
from backend.models.domain import (
    ACTIVE_STATES,
    TERMINAL_STATES,
    InvalidStateTransitionError,
    JobSpec,
    JobState,
    validate_state_transition,
)
from backend.persistence.database import _set_sqlite_pragmas
from backend.persistence.job_repo import JobRepository
from backend.persistence.project_repo import ProjectRepository
from backend.services.git.git_service import GitService
from backend.services.job.job_service import (
    JobNotFoundError,
    JobService,
    RepoNotAllowedError,
    StateConflictError,
)
from backend.tests.schema import create_schema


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


@pytest.fixture
def config(tmp_path: object) -> CPLConfig:
    return CPLConfig(repos=["/repos/test"])


@pytest.fixture
def git_service(config: CPLConfig) -> GitService:
    return GitService(config)


@pytest.fixture
async def job_service(
    session: AsyncSession,
    config: CPLConfig,
    git_service: GitService,
) -> JobService:
    # A Job can never exist without an owning Project (AD-5) — seed a default
    # Project owning "/repos/test" so existing tests that don't care about
    # Project-resolution specifics keep working.
    await ProjectRepository(session).create("proj-default", "Default", ["/repos/test"])
    await session.commit()
    return JobService(
        job_repo=JobRepository(session),
        git_service=git_service,
        config=config,
        project_repo=ProjectRepository(session),
    )


# --- State Machine Unit Tests ---


class TestRuntimeContract:
    @pytest.mark.parametrize("recipe_admission", [False, True])
    async def test_prepared_creation_uses_explicit_admission_owner(
        self,
        job_service,
        session,
        recipe_admission,
    ):
        from backend.persistence.execution_admission_repo import ExecutionAdmissionRepository
        from backend.tests.unit.conftest import make_job

        prepared = make_job(project_id="proj-default", repo="/repos/test")
        job = await job_service.persist_prepared_job(
            prepared,
            revalidate_project=False,
            recipe_admission=recipe_admission,
        )
        await session.commit()
        admission = await ExecutionAdmissionRepository(session).current(job.id)
        if recipe_admission:
            assert admission is None, "A recipe run not yet inserted is not a legacy admission"
        else:
            assert admission is not None and admission.job_id == job.id and admission.origin == "creation"

    async def test_creation_rollback_retains_neither_job_nor_admission(self, job_service, session):
        from backend.persistence.event_repo import EventRepository
        from backend.tests.unit.conftest import make_job

        prepared = make_job(project_id="proj-default", repo="/repos/test")
        await job_service.persist_prepared_job(prepared, revalidate_project=False)
        await session.rollback()
        assert await JobRepository(session).get(prepared.id) is None
        assert await EventRepository(session).list_after(0, job_id=prepared.id) == []

    async def test_naming_returns_event_for_post_commit_publication(self):
        from backend.tests.unit.conftest import make_job

        repo = AsyncMock()
        repo.get.return_value = make_job(title=None)
        git = AsyncMock()
        git.list_branches.return_value = set()
        git.list_worktree_names.return_value = set()
        naming = AsyncMock()
        naming.generate.return_value = ("Fixture title", "Fixture description", "branch", "worktree")
        bus = AsyncMock()
        service = JobService(repo, git, CPLConfig(), naming_service=naming, event_bus=bus)
        event = await service.enrich_naming_async("job-1", JobSpec(repo="fixture", prompt="fixture"), "fixture")
        assert event is not None, "Naming must return an event for post-commit publication"
        assert event.kind == "job.title_updated"
        repo.update_title_and_branch.assert_awaited_once()
        bus.publish.assert_not_awaited()

    async def test_cancel_during_setup_cannot_revive_job(self):
        from backend.tests.unit.conftest import make_job

        job = make_job(state=JobState.preparing, repo="fixture", worktree_name="fixture")
        canceled = make_job(state=JobState.canceled, repo="fixture", worktree_name="fixture")
        repo = AsyncMock()
        repo.get.side_effect = [job, canceled, canceled]
        git = AsyncMock()
        git.create_worktree.return_value = ("fixture-worktree", "fixture-branch")
        service = JobService(repo, git, CPLConfig())
        result = await service.setup_workspace(job.id)
        assert result.state == JobState.canceled
        assert not any(call.args[1] == JobState.queued for call in repo.update_state.call_args_list)


class TestStateMachine:
    def test_valid_initial_transitions(self) -> None:
        validate_state_transition(None, JobState.queued)
        validate_state_transition(None, JobState.running)

    def test_invalid_initial_transition(self) -> None:
        with pytest.raises(InvalidStateTransitionError):
            validate_state_transition(None, JobState.review)

    def test_queued_to_running(self) -> None:
        validate_state_transition(JobState.queued, JobState.running)

    def test_queued_to_canceled(self) -> None:
        validate_state_transition(JobState.queued, JobState.canceled)

    def test_queued_to_failed(self) -> None:
        validate_state_transition(JobState.queued, JobState.failed)

    def test_queued_to_review_invalid(self) -> None:
        with pytest.raises(InvalidStateTransitionError):
            validate_state_transition(JobState.queued, JobState.review)

    def test_running_to_review(self) -> None:
        validate_state_transition(JobState.running, JobState.review)

    def test_running_to_failed(self) -> None:
        validate_state_transition(JobState.running, JobState.failed)

    def test_running_to_canceled(self) -> None:
        validate_state_transition(JobState.running, JobState.canceled)

    def test_running_to_waiting(self) -> None:
        validate_state_transition(JobState.running, JobState.waiting_for_approval)

    def test_waiting_to_running(self) -> None:
        validate_state_transition(JobState.waiting_for_approval, JobState.running)

    def test_waiting_to_canceled(self) -> None:
        validate_state_transition(JobState.waiting_for_approval, JobState.canceled)

    def test_waiting_to_failed(self) -> None:
        validate_state_transition(JobState.waiting_for_approval, JobState.failed)

    def test_terminal_states_can_resume_to_running(self) -> None:
        """Terminal states allow transition to running for job resumption."""
        for terminal in TERMINAL_STATES:
            # Should NOT raise — terminal → running is valid for resume
            validate_state_transition(terminal, JobState.running)

    def test_terminal_states_cannot_transition_to_non_running(self) -> None:
        """Terminal states cannot transition to queued or waiting_for_approval."""
        for terminal in TERMINAL_STATES:
            for invalid in (JobState.queued, JobState.waiting_for_approval):
                with pytest.raises(InvalidStateTransitionError):
                    validate_state_transition(terminal, invalid)

    def test_terminal_states_values(self) -> None:
        assert JobState.completed in TERMINAL_STATES
        assert JobState.failed in TERMINAL_STATES
        assert JobState.canceled in TERMINAL_STATES

    def test_active_states_values(self) -> None:
        assert JobState.queued in ACTIVE_STATES
        assert JobState.running in ACTIVE_STATES
        assert JobState.waiting_for_approval in ACTIVE_STATES
        assert JobState.review in ACTIVE_STATES


# --- JobService Tests ---


class TestJobService:
    @pytest.mark.asyncio
    async def test_create_job_succeeds(
        self,
        job_service: JobService,
        session: AsyncSession,
    ) -> None:
        with (
            patch.object(
                job_service._git,
                "create_worktree",
                new_callable=AsyncMock,
                return_value=("/repos/test", "cpl/job-1"),
            ),
            patch.object(
                job_service._git,
                "get_default_branch",
                new_callable=AsyncMock,
                return_value="main",
            ),
        ):
            job = await job_service.create_job(
                JobSpec(
                    repo="/repos/test",
                    prompt="Fix the bug",
                )
            )
            await session.commit()

        assert job.id != ""
        assert not job.id.startswith("job-")  # no more sequential job-N IDs
        assert job.state == JobState.preparing
        assert job.repo == str(Path("/repos/test").resolve())
        assert job.prompt == "Fix the bug"
        # Branch is stored but worktree is not created yet (background task)

    @pytest.mark.asyncio
    async def test_create_job_repo_not_allowed(
        self,
        job_service: JobService,
    ) -> None:
        """A repo that belongs to zero Projects is never job-eligible —
        there is no legacy allowlist fallback (AD-5)."""
        with pytest.raises(RepoNotAllowedError):
            await job_service.create_job(
                JobSpec(
                    repo="/repos/not-allowed",
                    prompt="Fix it",
                )
            )

    @pytest.mark.asyncio
    async def test_create_job_with_explicit_project_id_round_trips(
        self,
        job_service: JobService,
        session: AsyncSession,
    ) -> None:
        await ProjectRepository(session).create("proj-1", "Payments", ["/repos/test"])
        await session.commit()

        with patch.object(
            job_service._git,
            "get_default_branch",
            new_callable=AsyncMock,
            return_value="main",
        ):
            job = await job_service.create_job(
                JobSpec(
                    repo="/repos/test",
                    prompt="Fix the bug",
                    project_id="proj-1",
                )
            )
            await session.commit()

        assert job.project_id == "proj-1"
        fetched = await job_service.get_job(job.id)
        assert fetched is not None
        assert fetched.project_id == "proj-1"

    @pytest.mark.asyncio
    async def test_resolve_launch_target_uses_single_repo_project(
        self, job_service: JobService, session: AsyncSession
    ) -> None:
        await ProjectRepository(session).create("proj-1", "Payments", ["/repos/test"])
        await session.commit()

        assert await job_service.resolve_launch_target("proj-1", None) == ("/repos/test", "proj-1")

    @pytest.mark.asyncio
    async def test_resolve_launch_target_requires_repo_for_multi_repo_project(
        self, job_service: JobService, session: AsyncSession
    ) -> None:
        await ProjectRepository(session).create("proj-1", "Payments", ["/repos/a", "/repos/b"])
        await session.commit()

        with pytest.raises(RepoNotAllowedError, match="2 repositories"):
            await job_service.resolve_launch_target("proj-1", None)
        assert await job_service.resolve_launch_target("proj-1", "/repos/b") == ("/repos/b", "proj-1")

    @pytest.mark.asyncio
    async def test_resolve_launch_target_requires_an_existing_project_even_with_repo(
        self, job_service: JobService
    ) -> None:
        from backend.models.domain import ProjectNotFoundError

        with pytest.raises(ProjectNotFoundError):
            await job_service.resolve_launch_target("nope", None)
        with pytest.raises(ProjectNotFoundError):
            await job_service.resolve_launch_target("nope", "/repos/test")

    @pytest.mark.asyncio
    async def test_create_job_rejects_explicit_project_id_for_non_member_repo(
        self,
        job_service: JobService,
        session: AsyncSession,
    ) -> None:
        await ProjectRepository(session).create("proj-1", "Payments", ["/repos/other"])
        await session.commit()

        with pytest.raises(RepoNotAllowedError, match="is not a member"):
            await job_service.create_job(
                JobSpec(
                    repo="/repos/test",
                    prompt="Fix the bug",
                    project_id="proj-1",
                )
            )

    @pytest.mark.asyncio
    async def test_create_job_resolves_project_id_when_repo_has_single_match(
        self,
        job_service: JobService,
        session: AsyncSession,
    ) -> None:
        await ProjectRepository(session).create("proj-solo", "Payments", ["/repos/solo"])
        await session.commit()

        with patch.object(
            job_service._git,
            "get_default_branch",
            new_callable=AsyncMock,
            return_value="main",
        ):
            job = await job_service.create_job(JobSpec(repo="/repos/solo", prompt="Fix the bug"))
            await session.commit()

        assert job.project_id == "proj-solo"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("projects", "label"),
        [
            ([], "no-match"),
            ([("proj-a", ["/repos/ambiguous"]), ("proj-b", ["/repos/ambiguous"])], "multi-match"),
        ],
    )
    async def test_create_job_rejects_zero_or_multiple_matches(
        self,
        job_service: JobService,
        session: AsyncSession,
        projects: list[tuple[str, list[str]]],
        label: str,
    ) -> None:
        """A repo with zero or ambiguous (>1) owning Projects is never
        job-eligible — the atomic unit is a Project, and a Job can never
        exist without exactly one resolvable owner (AD-5)."""
        project_repo = ProjectRepository(session)
        for project_id, repo_paths in projects:
            await project_repo.create(project_id, label, repo_paths)
        await session.commit()

        with pytest.raises(RepoNotAllowedError):
            await job_service.create_job(JobSpec(repo="/repos/ambiguous", prompt="Fix the bug"))

    async def test_create_job_allowed_via_project_membership(
        self,
        session: AsyncSession,
        config: CPLConfig,
        git_service: GitService,
    ) -> None:
        """A repo that belongs to exactly one Project is job-eligible even if
        it was never added to the legacy ``config.repos`` — Project
        membership is the sole authorization source (AD-5)."""
        from backend.persistence.project_repo import ProjectRepository

        project_repo = ProjectRepository(session)
        await project_repo.create("proj-1", "Project One", ["/repos/project-only"])
        await session.commit()

        svc = JobService(
            job_repo=JobRepository(session),
            git_service=git_service,
            config=config,
            project_repo=project_repo,
        )

        with (
            patch.object(
                git_service,
                "create_worktree",
                new_callable=AsyncMock,
                return_value=("/repos/project-only", "cpl/job-1"),
            ),
            patch.object(
                git_service,
                "get_default_branch",
                new_callable=AsyncMock,
                return_value="main",
            ),
        ):
            job = await svc.create_job(JobSpec(repo="/repos/project-only", prompt="Fix it"))
            await session.commit()

        assert job.state == JobState.preparing

    @pytest.mark.asyncio
    async def test_create_job_still_rejects_repo_in_no_project(
        self,
        session: AsyncSession,
        config: CPLConfig,
        git_service: GitService,
    ) -> None:
        """A repo absent from all Project repo_paths must remain rejected —
        there is no legacy allowlist to fall back to (AD-5)."""
        from backend.persistence.project_repo import ProjectRepository

        project_repo = ProjectRepository(session)
        await project_repo.create("proj-1", "Project One", ["/repos/project-only"])
        await session.commit()

        svc = JobService(
            job_repo=JobRepository(session),
            git_service=git_service,
            config=config,
            project_repo=project_repo,
        )

        with pytest.raises(RepoNotAllowedError):
            await svc.create_job(JobSpec(repo="/repos/totally-unrelated", prompt="Fix it"))

    @pytest.mark.asyncio
    async def test_get_job_found(
        self,
        job_service: JobService,
        session: AsyncSession,
    ) -> None:
        with (
            patch.object(
                job_service._git,
                "create_worktree",
                new_callable=AsyncMock,
                return_value=("/repos/test", "cpl/job-1"),
            ),
            patch.object(
                job_service._git,
                "get_default_branch",
                new_callable=AsyncMock,
                return_value="main",
            ),
        ):
            created = await job_service.create_job(JobSpec(repo="/repos/test", prompt="Fix it"))
            await session.commit()

        job = await job_service.get_job(created.id)
        assert job.id == created.id

    @pytest.mark.asyncio
    async def test_get_job_not_found(self, job_service: JobService) -> None:
        with pytest.raises(JobNotFoundError):
            await job_service.get_job("job-999")

    @pytest.mark.asyncio
    async def test_list_jobs_empty(self, job_service: JobService) -> None:
        jobs, cursor, has_more = await job_service.list_jobs()
        assert jobs == []
        assert cursor is None
        assert has_more is False

    @pytest.mark.asyncio
    async def test_list_jobs_with_items(
        self,
        job_service: JobService,
        session: AsyncSession,
    ) -> None:
        with (
            patch.object(
                job_service._git,
                "create_worktree",
                new_callable=AsyncMock,
                return_value=("/repos/test", "cpl/job-1"),
            ),
            patch.object(
                job_service._git,
                "get_default_branch",
                new_callable=AsyncMock,
                return_value="main",
            ),
        ):
            await job_service.create_job(JobSpec(repo="/repos/test", prompt="Fix 1"))
            await session.commit()

        with (
            patch.object(
                job_service._git,
                "create_worktree",
                new_callable=AsyncMock,
                return_value=("/repos/test", "cpl/job-2"),
            ),
            patch.object(
                job_service._git,
                "get_default_branch",
                new_callable=AsyncMock,
                return_value="main",
            ),
        ):
            await job_service.create_job(JobSpec(repo="/repos/test", prompt="Fix 2"))
            await session.commit()

        jobs, cursor, has_more = await job_service.list_jobs()
        assert len(jobs) == 2

    @pytest.mark.asyncio
    async def test_check_child_depth_enforces_configured_cap(
        self,
        job_service: JobService,
        session: AsyncSession,
    ) -> None:
        from backend.models.domain import ChildDepthExceededError
        from backend.tests.unit.conftest import make_job

        repo = JobRepository(session)
        parent: str | None = None
        for index in range(3):
            await repo.create(make_job(id=f"depth-{index}", project_id="proj-default", parent_job_id=parent))
            parent = f"depth-{index}"
        await session.commit()
        job_service._config.runtime.max_child_depth = 3

        assert await job_service.check_child_depth("depth-1") == 2
        assert await job_service.check_child_depth("depth-2") == 3
        job_service._config.runtime.max_child_depth = 2
        with pytest.raises(ChildDepthExceededError):
            await job_service.check_child_depth("depth-2")

    @pytest.mark.parametrize("value", [0, True, "3"])
    def test_max_child_depth_config_validation(self, value: object) -> None:
        from backend.config import RuntimeConfig

        with pytest.raises(ValueError, match="max_child_depth"):
            RuntimeConfig(max_child_depth=value)  # type: ignore[arg-type]

    @pytest.mark.asyncio
    async def test_cancel_running_job(
        self,
        job_service: JobService,
        session: AsyncSession,
    ) -> None:
        with (
            patch.object(
                job_service._git,
                "create_worktree",
                new_callable=AsyncMock,
                return_value=("/repos/test", "cpl/job-1"),
            ),
            patch.object(
                job_service._git,
                "get_default_branch",
                new_callable=AsyncMock,
                return_value="main",
            ),
        ):
            created = await job_service.create_job(JobSpec(repo="/repos/test", prompt="Fix it"))
            await session.commit()

        job = await job_service.cancel_job(created.id)
        assert job.state == JobState.canceled
        assert job.completed_at is not None

    @pytest.mark.asyncio
    async def test_cancel_terminal_job_raises_conflict(
        self,
        job_service: JobService,
        session: AsyncSession,
    ) -> None:
        with (
            patch.object(
                job_service._git,
                "create_worktree",
                new_callable=AsyncMock,
                return_value=("/repos/test", "cpl/job-1"),
            ),
            patch.object(
                job_service._git,
                "get_default_branch",
                new_callable=AsyncMock,
                return_value="main",
            ),
        ):
            created = await job_service.create_job(JobSpec(repo="/repos/test", prompt="Fix it"))
            await session.commit()

        # First cancel succeeds
        await job_service.cancel_job(created.id)
        await session.commit()

        # Second cancel fails
        with pytest.raises(StateConflictError):
            await job_service.cancel_job(created.id)

    @pytest.mark.asyncio
    async def test_cancel_retries_when_job_moves_to_review_concurrently(
        self,
        job_service: JobService,
        session: AsyncSession,
    ) -> None:
        with (
            patch.object(
                job_service._git,
                "create_worktree",
                new_callable=AsyncMock,
                return_value=("/repos/test", "cpl/job-1"),
            ),
            patch.object(
                job_service._git,
                "get_default_branch",
                new_callable=AsyncMock,
                return_value="main",
            ),
        ):
            created = await job_service.create_job(JobSpec(repo="/repos/test", prompt="Fix it"))
            await session.commit()

        repo = job_service._job_repo
        original_update_state = repo.update_state
        raced = False

        async def agent_finishes_first(job_id: str, new_state: JobState, *args: Any, **kwargs: Any) -> None:
            nonlocal raced
            if not raced:
                raced = True
                await repo._update_row(job_id, state=JobState.review)
            await original_update_state(job_id, new_state, *args, **kwargs)

        with patch.object(repo, "update_state", side_effect=agent_finishes_first):
            job = await job_service.cancel_job(created.id)

        assert raced
        assert job.state == JobState.canceled
        assert job.archived_at is not None

    @pytest.mark.asyncio
    async def test_rerun_creates_new_job(
        self,
        job_service: JobService,
        session: AsyncSession,
    ) -> None:
        with (
            patch.object(
                job_service._git,
                "create_worktree",
                new_callable=AsyncMock,
                return_value=("/repos/test", "cpl/job-1"),
            ),
            patch.object(
                job_service._git,
                "get_default_branch",
                new_callable=AsyncMock,
                return_value="main",
            ),
        ):
            original = await job_service.create_job(
                JobSpec(
                    repo="/repos/test",
                    prompt="Fix it",
                )
            )
            await session.commit()

        with (
            patch.object(
                job_service._git,
                "create_worktree",
                new_callable=AsyncMock,
                return_value=("/repos/test", "cpl/job-2"),
            ),
            patch.object(
                job_service._git,
                "get_default_branch",
                new_callable=AsyncMock,
                return_value="main",
            ),
        ):
            new_job = await job_service.rerun_job(original.id)
            await session.commit()

        assert new_job.id != original.id  # distinct jobs get distinct IDs
        assert not new_job.id.startswith("job-")
        assert new_job.prompt == original.prompt
        assert new_job.repo == original.repo

    @pytest.mark.asyncio
    async def test_rerun_nonexistent_job(self, job_service: JobService) -> None:
        with pytest.raises(JobNotFoundError):
            await job_service.rerun_job("job-999")

    @pytest.mark.asyncio
    async def test_job_ids_derived_from_naming(
        self,
        job_service: JobService,
        session: AsyncSession,
    ) -> None:
        """Job IDs must come from worktree naming, never from sequential counters."""
        prompts = ["Task one", "Task two", "Task three"]
        ids: list[str] = []
        for i, prompt in enumerate(prompts, start=1):
            with (
                patch.object(
                    job_service._git,
                    "create_worktree",
                    new_callable=AsyncMock,
                    return_value=("/repos/test", f"cpl/task-{i}"),
                ),
                patch.object(
                    job_service._git,
                    "get_default_branch",
                    new_callable=AsyncMock,
                    return_value="main",
                ),
            ):
                job = await job_service.create_job(
                    JobSpec(
                        repo="/repos/test",
                        prompt=prompt,
                    )
                )
                await session.commit()
            assert not job.id.startswith("job-"), f"Expected no 'job-N' ID, got: {job.id}"
            assert job.id not in ids, "Duplicate job ID"
            ids.append(job.id)

    @pytest.mark.asyncio
    async def test_worktree_failure_creates_failed_job(
        self,
        job_service: JobService,
        session: AsyncSession,
    ) -> None:
        """Worktree failure during setup_workspace transitions job to failed."""
        from backend.services.git.git_service import GitError

        with patch.object(
            job_service._git,
            "get_default_branch",
            new_callable=AsyncMock,
            return_value="main",
        ):
            job = await job_service.create_job(
                JobSpec(
                    repo="/repos/test",
                    prompt="Fix it",
                )
            )
            await session.commit()

        assert job.state == JobState.preparing

        # Now simulate worktree failure during setup
        with patch.object(
            job_service._git,
            "create_worktree",
            new_callable=AsyncMock,
            side_effect=GitError("worktree failed"),
        ):
            updated = await job_service.setup_workspace(job.id)
            await session.commit()

        assert updated.state == JobState.failed

    @pytest.mark.asyncio
    async def test_transition_state_running_to_review(
        self,
        job_service: JobService,
        session: AsyncSession,
    ) -> None:
        with (
            patch.object(
                job_service._git,
                "create_worktree",
                new_callable=AsyncMock,
                return_value=("/repos/test", "cpl/job-1"),
            ),
            patch.object(
                job_service._git,
                "get_default_branch",
                new_callable=AsyncMock,
                return_value="main",
            ),
        ):
            created = await job_service.create_job(JobSpec(repo="/repos/test", prompt="Fix it"))
            await session.commit()

        # Phase 4: jobs start as preparing, must transition through queued → running first
        await job_service.transition_state(created.id, JobState.queued)
        await job_service.transition_state(created.id, JobState.running)
        job = await job_service.transition_state(created.id, JobState.review)
        assert job.state == JobState.review
        # review is active, not terminal — completed_at should be None
        assert job.completed_at is None

    @pytest.mark.asyncio
    async def test_transition_state_invalid(
        self,
        job_service: JobService,
        session: AsyncSession,
    ) -> None:
        with (
            patch.object(
                job_service._git,
                "create_worktree",
                new_callable=AsyncMock,
                return_value=("/repos/test", "cpl/job-1"),
            ),
            patch.object(
                job_service._git,
                "get_default_branch",
                new_callable=AsyncMock,
                return_value="main",
            ),
        ):
            created = await job_service.create_job(JobSpec(repo="/repos/test", prompt="Fix it"))
            await session.commit()

        with pytest.raises(InvalidStateTransitionError):
            # preparing → running is invalid (must go through queued first)
            await job_service.transition_state(created.id, JobState.running)

    @pytest.mark.asyncio
    async def test_transition_state_does_not_overwrite_a_concurrent_cancel(
        self,
        job_service: JobService,
        session: AsyncSession,
    ) -> None:
        with patch.object(job_service._git, "get_default_branch", new_callable=AsyncMock, return_value="main"):
            created = await job_service.create_job(JobSpec(repo="/repos/test", prompt="Fix it"))
            await session.commit()
        await job_service.transition_state(created.id, JobState.queued)
        stale = await job_service.get_job(created.id)
        # The cancel commits after the caller read and validated the queued state.
        await job_service._job_repo.update_state(created.id, JobState.canceled, datetime.now(UTC))

        with (
            patch.object(job_service, "get_job", new_callable=AsyncMock, return_value=stale),
            pytest.raises(InvalidStateTransitionError),
        ):
            await job_service.transition_state(created.id, JobState.running)

        assert (await job_service._job_repo.get(created.id)).state == JobState.canceled

    @pytest.mark.asyncio
    async def test_worktree_failure_does_not_overwrite_a_concurrent_cancel(
        self,
        job_service: JobService,
        session: AsyncSession,
    ) -> None:
        from backend.services.git.git_service import GitError

        with patch.object(job_service._git, "get_default_branch", new_callable=AsyncMock, return_value="main"):
            job = await job_service.create_job(JobSpec(repo="/repos/test", prompt="Fix it"))
            await session.commit()

        async def cancel_then_fail(**_: object) -> tuple[str, str]:
            await job_service._job_repo.update_state(job.id, JobState.canceled, datetime.now(UTC))
            raise GitError("worktree failed")

        with patch.object(job_service._git, "create_worktree", side_effect=cancel_then_fail):
            updated = await job_service.setup_workspace(job.id)

        assert updated.state == JobState.canceled
        assert updated.failure_reason is None


class TestCreationPhasePreservation:
    @pytest.mark.asyncio
    async def test_non_task_creation_preserves_named_configuration_and_caller_rollback(self, job_service, session):
        from unittest.mock import MagicMock

        spec = JobSpec(
            repo="/repos/test",
            project_id="proj-default",
            prompt="Preserve explicit configuration",
            base_ref="release/base",
            title="Explicit title",
            description="Explicit description",
            worktree_name="explicit-job",
            branch="custom/topic",
            model=None,
            verify=True,
            self_review=False,
            max_turns=7,
            verify_prompt="Run the targeted checks",
            self_review_prompt="Inspect the requested changes",
            enable_stall_detection=False,
            enable_plan_tracking=True,
        )
        with (
            patch.object(job_service._git, "get_default_branch", new_callable=AsyncMock) as default_branch,
            patch.object(job_service._git, "create_worktree", new_callable=AsyncMock) as create_worktree,
            patch.object(job_service._git, "list_branches", new_callable=AsyncMock, return_value=set()),
            patch.object(job_service._git, "list_worktree_names", MagicMock(return_value=set())),
        ):
            created = await job_service.create_job(spec)
            persisted = await JobRepository(session).get(created.id)
            assert persisted is not None
            assert persisted.id == "explicit-job"
            assert persisted.branch == "custom/topic"
            assert persisted.base_ref == "release/base"
            assert persisted.title == "Explicit title"
            assert persisted.description == "Explicit description"
            assert persisted.project_id == "proj-default"
            assert persisted.state == JobState.preparing
            assert persisted.worktree_path is None
            for name in (
                "prompt",
                "verify",
                "self_review",
                "max_turns",
                "verify_prompt",
                "self_review_prompt",
                "enable_stall_detection",
                "enable_plan_tracking",
            ):
                assert getattr(persisted, name) == getattr(spec, name)
            default_branch.assert_not_awaited()
            create_worktree.assert_not_awaited()
            await session.rollback()

        assert await JobRepository(session).get(created.id) is None
        assert await ProjectRepository(session).get("proj-default") is not None

    @pytest.mark.asyncio
    async def test_read_only_preparation_does_not_accept_a_job_until_persisted(self, job_service, session):
        from unittest.mock import MagicMock

        with (
            patch.object(job_service._git, "get_default_branch", new_callable=AsyncMock, return_value="main"),
            patch.object(job_service._git, "create_worktree", new_callable=AsyncMock) as create_worktree,
            patch.object(job_service._git, "list_worktree_names", MagicMock(return_value=set())),
        ):
            prepared = await job_service.prepare_job(JobSpec(repo="/repos/test", prompt="Read-only preparation"))
            assert await JobRepository(session).get(prepared.id) is None
            assert await JobRepository(session).list_ids() == set()
            created = await job_service.persist_prepared_job(prepared)
            assert await JobRepository(session).get(created.id) is not None
            create_worktree.assert_not_awaited()
            await session.rollback()

        assert await JobRepository(session).list_ids() == set()

    @pytest.mark.asyncio
    async def test_final_persistence_collision_preserves_explicit_non_task_branch(self, job_service, session):
        spec = JobSpec(
            repo="/repos/test",
            prompt="Preserve final collision semantics",
            base_ref="main",
            title="Named task",
            worktree_name="same-name",
            branch="explicit/topic",
        )
        first = await job_service.prepare_job(spec)
        second = await job_service.prepare_job(spec)
        with (
            patch.object(job_service._git, "get_default_branch", new_callable=AsyncMock) as default_branch,
            patch.object(job_service._git, "create_worktree", new_callable=AsyncMock) as create_worktree,
        ):
            original = await job_service.persist_prepared_job(first)
            collided = await job_service.persist_prepared_job(second)
            await session.commit()

        assert original.id == "same-name"
        assert collided.id == collided.worktree_name == "same-name-2"
        assert collided.branch == "explicit/topic"
        assert second.id == "same-name"
        assert await JobRepository(session).list_ids() == {"same-name", "same-name-2"}
        default_branch.assert_not_awaited()
        create_worktree.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_final_persistence_suffixes_an_id_inserted_after_its_check(self, job_service, session):
        spec = JobSpec(
            repo="/repos/test",
            prompt="Concurrent create race",
            base_ref="main",
            title="Named task",
            worktree_name="raced-name",
        )
        first = await job_service.prepare_job(spec)
        second = await job_service.prepare_job(spec)
        await job_service.persist_prepared_job(first)
        # The other create lands between this create's existence check and its insert.
        real_get = job_service._job_repo.get

        async def stale_first_get(job_id):
            return None if job_id == "raced-name" else await real_get(job_id)

        with patch.object(job_service._job_repo, "get", side_effect=stale_first_get):
            collided = await job_service.persist_prepared_job(second)
        await session.commit()

        assert collided.id == collided.worktree_name == "raced-name-2"
        assert await JobRepository(session).list_ids() == {"raced-name", "raced-name-2"}


class TestStartCoordinator:
    @pytest.fixture(autouse=True)
    def _agents_installed(self):
        # Profile availability depends on host agent files; these tests exercise coordinator logic only.
        with patch(
            "backend.services.profiles.profile_service.agent_file",
            side_effect=lambda sdk, name: Path(f"/agents/{name}.agent.md"),
        ):
            yield

    @staticmethod
    async def _foreman(session):
        from backend.persistence.execution_profile_repo import ExecutionProfileRepository
        from backend.services.profiles.profile_service import ExecutionProfileService

        service = ExecutionProfileService(ExecutionProfileRepository(session), CPLConfig())
        await service.ensure_builtins()
        return await service.resolve("foreman")

    async def test_creates_foreman_in_first_project_repo(self, job_service, session):
        pin = await self._foreman(session)
        project = await ProjectRepository(session).get("proj-default")
        with patch.object(job_service, "create_job", new=AsyncMock(side_effect=lambda spec: spec)) as create:
            spec, existing = await job_service.start_coordinator(project, pin, None)
        assert existing is False
        create.assert_awaited_once()
        assert (spec.repo, spec.project_id, spec.role, spec.agent) == (
            "/repos/test",
            "proj-default",
            "coordinator",
            "foreman",
        )
        assert spec.profile_revision_id == pin.revision_id and spec.worktree_name
        assert spec.title == f"{project.name} orchestrator"

    async def test_returns_running_coordinator_instead_of_starting_another(self, job_service, session):
        from backend.tests.unit.conftest import make_job

        pin = await self._foreman(session)
        project = await ProjectRepository(session).get("proj-default")
        running = await job_service.persist_prepared_job(
            make_job(project_id="proj-default", repo="/repos/test", role="coordinator", state=JobState.running),
            revalidate_project=False,
        )
        await session.commit()
        with patch.object(job_service, "create_job", new=AsyncMock()) as create:
            job, existing = await job_service.start_coordinator(project, pin, "status?")
        assert existing is True and job.id == running.id
        create.assert_not_awaited()

    async def test_rejects_worker_profile(self, job_service, session):
        from backend.persistence.execution_profile_repo import ExecutionProfileRepository
        from backend.services.profiles.profile_service import ExecutionProfileService

        profiles = ExecutionProfileService(ExecutionProfileRepository(session), CPLConfig())
        await profiles.ensure_builtins()
        pin = await profiles.resolve("factory")
        project = await ProjectRepository(session).get("proj-default")
        with pytest.raises(StateConflictError):
            await job_service.start_coordinator(project, pin, None)


class TestRerunProfile:
    async def test_rerun_keeps_the_original_profile_revision(self, job_service):
        from backend.tests.unit.conftest import make_job

        original = make_job(agent="factory", profile_id="factory", profile_revision_id="factory-r2")
        with (
            patch.object(job_service, "get_job", new=AsyncMock(return_value=original)),
            patch.object(job_service, "create_job", new=AsyncMock(side_effect=lambda spec: spec)),
        ):
            spec = await job_service.rerun_job(original.id)
        assert (spec.agent, spec.profile_id, spec.profile_revision_id, spec.role) == (
            "factory",
            "factory",
            "factory-r2",
            "worker",
        )

    async def test_rerun_refuses_a_coordinator(self, job_service):
        from backend.tests.unit.conftest import make_job

        original = make_job(role="coordinator", agent="foreman", profile_id="foreman")
        with (
            patch.object(job_service, "get_job", new=AsyncMock(return_value=original)),
            patch.object(job_service, "create_job", new=AsyncMock()) as create,
            pytest.raises(StateConflictError),
        ):
            await job_service.rerun_job(original.id)
        create.assert_not_awaited()
