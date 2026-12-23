"""Tests for RuntimeService — capacity, queueing, heartbeat, MCP discovery, event translation."""

from __future__ import annotations

import asyncio
import inspect
import json
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock

import pytest
import yaml
from sqlalchemy import event as sa_event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Awaitable, Callable
    from pathlib import Path

    from sqlalchemy.ext.asyncio import AsyncEngine

import structlog

from backend.config import (
    CPLConfig,
    build_session_config,
    discover_mcp_servers,
    resolve_protected_paths,
)
from backend.models.domain import (
    Job,
    JobSpec,
    JobState,
    Preset,
    Resolution,
    SessionConfig,
    StartDeclinedError,
    StateConflictError,
)
from backend.models.events import TRANSCRIPT_KINDS, EventKind, SessionEvent, new_event
from backend.persistence import database
from backend.persistence.database import create_engine
from backend.services.adapters.adapter_registry import AdapterRegistry
from backend.services.adapters.agent_adapter import AgentAdapterInterface, CompletionResult
from backend.services.adapters.integration_policy import IntegrationDisabledError
from backend.services.events.event_bus import EventBus
from backend.services.runtime import (
    AgentSession,
    EventAction,
    RuntimeService,
)
from backend.tests.schema import create_schema

log = structlog.get_logger()


class TestRuntimeContract:
    async def test_cancel_stops_scout_start_task(self, runtime):
        waiting = asyncio.create_task(asyncio.Event().wait())
        runtime._starting_tasks = {"job-1": waiting}
        try:
            await runtime.cancel("job-1")
            await asyncio.sleep(0)
            assert waiting.cancelled(), "Cancellation must stop preflight before primary launch"
        finally:
            waiting.cancel()
            await asyncio.gather(waiting, return_exceptions=True)

    async def test_followup_is_the_controllable_live_session(self, monkeypatch):
        from backend.services.runtime.verify import run_followup_turn

        observed = []
        host = SimpleNamespace(
            _agent_sessions={},
            _echo_suppress={},
            _session_ids={},
            _resolve_adapter=lambda sdk: object(),
            _event_bus=EventBus(),
            _event_processor=None,
        )

        async def execute(session, config, adapter):
            yield new_event("job-1", EventKind.message_assistant, {"content": "verified"})

        async def process(job_id, event, session, rejection):
            observed.append(host._agent_sessions.get(job_id) is session)
            return EventAction.skip, None

        host._process_agent_event = process
        monkeypatch.setattr(AgentSession, "execute", execute)
        await run_followup_turn(host, "job-1", "verify", SessionConfig(".", "fixture"), None, None, None)
        assert observed == [True]

    async def test_followup_turn_keeps_an_operator_pause(self, monkeypatch):
        from backend.services.runtime.execution_control import ExecutionControl
        from backend.services.runtime.verify import run_followup_turn

        seeded = []
        host = SimpleNamespace(
            _agent_sessions={},
            _echo_suppress={},
            _session_ids={},
            _resolve_adapter=lambda sdk: object(),
            _event_bus=EventBus(),
            _event_processor=None,
            _execution_control=ExecutionControl(),
            _holds_tools=AsyncMock(return_value=True),
        )

        async def execute(session, config, adapter):
            seeded.append(session.tools_paused)
            if False:
                yield

        monkeypatch.setattr(AgentSession, "execute", execute)
        await run_followup_turn(host, "job-1", "verify", SessionConfig(".", "fixture"), None, None, None)
        assert seeded == [True], "A paused job's verification turn must start with tools paused"

    async def test_resume_fallback_session_keeps_an_operator_pause(self, monkeypatch):
        from backend.services.runtime import resume

        replacement = AgentSession()
        replacement.tools_paused = True
        execute_attempt = AsyncMock(return_value="result")
        host = SimpleNamespace(
            _clear_sdk_session_id=AsyncMock(),
            _register_replacement_session=AsyncMock(return_value=replacement),
            _execute_session_attempt=execute_attempt,
        )
        monkeypatch.setattr(resume, "_build_resume_handoff_prompt", AsyncMock(return_value="HANDOFF"))

        result = await resume.attempt_resume_fallback(
            host, "job-1", SessionConfig(".", "continue", resume_sdk_session_id="stale"), None, None
        )

        assert result == "result"
        host._register_replacement_session.assert_awaited_once_with("job-1")
        session, fallback_config = execute_attempt.await_args.args[1:3]
        assert session is replacement
        assert fallback_config.start_tools_paused is True
        assert fallback_config.resume_sdk_session_id is None


def _make_runtime(**kwargs: Any) -> RuntimeService:
    """Isolate lifecycle tests from policy setup, which has real-root tests."""
    service = RuntimeService(**kwargs)
    service._setup_action_policy = AsyncMock()  # type: ignore[method-assign]
    return service


# ---------------------------------------------------------------------------
# Test double — lives here, not in production code
# ---------------------------------------------------------------------------


class FakeAgentAdapter(AgentAdapterInterface):
    """Test double that emits scripted events with realistic event sequences."""

    def __init__(self, delay: float = 0.1) -> None:
        self._delay = delay
        self._aborted: set[str] = set()
        self._interrupted: set[str] = set()
        self._messages: list[tuple[str, str]] = []  # (session_id, message)
        self._paused: set[str] = set()

    async def create_session(self, config: SessionConfig) -> str:
        import uuid

        return f"fake-{uuid.uuid4().hex[:8]}"

    async def stream_events(self, session_id: str) -> AsyncGenerator[SessionEvent, None]:
        scripted: list[SessionEvent] = [
            new_event(
                session_id=session_id,
                kind=EventKind.log_line_emitted,
                payload={"level": "info", "message": "Agent session started"},
            ),
            new_event(
                session_id=session_id,
                kind=EventKind.message_assistant,
                payload={"content": "I'll analyze the codebase and implement the requested changes."},
            ),
            new_event(session_id=session_id, kind=EventKind.file_edited, payload={"path": "src/example.py"}),
            new_event(
                session_id=session_id,
                kind=EventKind.message_assistant,
                payload={"content": "Changes complete. All tests pass."},
            ),
        ]
        for event in scripted:
            if session_id in self._aborted:
                return
            await asyncio.sleep(self._delay)
            yield event

    async def send_message(self, session_id: str, message: str, *, admission: Any = None) -> None:
        if admission is not None:
            async with admission():
                self._messages.append((session_id, message))
        else:
            self._messages.append((session_id, message))
        log.debug("fake_adapter_message", session_id=session_id, message=message)

    async def interrupt_session(self, session_id: str) -> None:
        self._interrupted.add(session_id)

    def pause_tools(self, session_id: str) -> None:
        self._paused.add(session_id)

    def resume_tools(self, session_id: str) -> None:
        self._paused.discard(session_id)

    async def abort_session(self, session_id: str) -> None:
        self._aborted.add(session_id)

    async def complete(self, prompt: str) -> CompletionResult:
        return CompletionResult(text="{}")

    def set_policy_router(self, router: object, policy: object, job_id: str, cwd: str) -> None:
        pass

    def update_repo_policy(self, job_id: str, policy: object) -> None:
        pass

    def set_job_id(self, session_id: str, job_id: str) -> None:
        pass


class FakeAdapterRegistry(AdapterRegistry):
    """Test registry that returns a pre-built adapter for any SDK."""

    def __init__(self, adapter: AgentAdapterInterface) -> None:
        super().__init__()
        self._fake = adapter

    def get_adapter(self, sdk=None) -> AgentAdapterInterface:  # noqa: ANN001
        return self._fake


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
async def engine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncGenerator[AsyncEngine, None]:
    # A file database gives each session its own connection, as in production.
    # In-memory aiosqlite shares one connection, so a concurrent session's
    # rollback can discard another session's uncommitted state transition.
    # The process-wide write lock is reset so a lock bound to an earlier test's
    # event loop cannot leak into this one.
    monkeypatch.setattr(database, "_write_lock", None)
    eng = create_engine(tmp_path / "runtime.db")
    async with eng.begin() as conn:
        await create_schema(conn)
    yield eng
    await eng.dispose()


@pytest.fixture
def session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


@pytest.fixture
def config(tmp_path: Path) -> CPLConfig:
    return CPLConfig(repos=[str(tmp_path)])


@pytest.fixture
def event_bus() -> EventBus:
    return EventBus()


@pytest.fixture
def adapter() -> FakeAgentAdapter:
    return FakeAgentAdapter(delay=0.0)


@pytest.fixture
async def runtime(
    session_factory: async_sessionmaker[AsyncSession],
    event_bus: EventBus,
    adapter: FakeAgentAdapter,
    config: CPLConfig,
) -> AsyncGenerator[RuntimeService, None]:
    service = _make_runtime(
        session_factory=session_factory,
        event_bus=event_bus,
        adapter_registry=FakeAdapterRegistry(adapter),
        config=config,
    )
    yield service
    # Fence dequeueing before cancellation so cleanup cannot start another job.
    await service.shutdown()
    # Allow aiosqlite background threads to drain so they don't
    # encounter a closed event-loop after the engine is disposed.
    await asyncio.sleep(0.05)


def _make_job(
    *,
    job_id: str = "job-1",
    repo: str = "/repos/test",
    state: str = JobState.queued,
) -> Job:
    now = datetime.now(UTC)
    return Job(
        id=job_id,
        project_id="proj-1",
        repo=repo,
        prompt="Fix the bug",
        state=state,
        base_ref="main",
        branch=None,
        worktree_path=None,
        session_id=None,
        created_at=now,
        updated_at=now,
    )


async def _create_db_job(
    session_factory: async_sessionmaker[AsyncSession],
    job: Job,
) -> None:
    """Insert a minimal job row so state transitions work."""
    from backend.models.db import JobRow
    from backend.persistence.project_repo import ProjectRepository

    async with session_factory() as session:
        project_repo = ProjectRepository(session)
        existing = await project_repo.get(job.project_id)
        if existing is None:
            await project_repo.create(job.project_id, "Test Project", [job.execution_repo])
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
            title=job.title,
            worktree_name=job.worktree_name,
            preset=job.preset,
            session_count=job.session_count,
            sdk_session_id=job.sdk_session_id,
            model=job.model,
            resolution=job.resolution,
            archived_at=job.archived_at,
            failure_reason=job.failure_reason,
            sdk=job.sdk,
            verify=job.verify,
            self_review=job.self_review,
            max_turns=job.max_turns,
            verify_prompt=job.verify_prompt,
            self_review_prompt=job.self_review_prompt,
            profile_id=job.profile_id,
            profile_revision_id=job.profile_revision_id,
            created_at=job.created_at,
            updated_at=job.updated_at,
            completed_at=job.completed_at,
            pr_url=job.pr_url,
            merge_status=job.merge_status,
        )
        session.add(row)
        await session.commit()


async def _wait_until(
    predicate: Callable[[], bool | Awaitable[bool]],
    *,
    timeout: float = 15.0,
    interval: float = 0.05,
    msg: str = "",
) -> None:
    """Poll *predicate* every *interval* seconds; raise if *timeout* expires.

    Async predicates are awaited. Without that, the returned coroutine is
    truthy and the wait passes before the condition holds.
    """
    deadline = asyncio.get_event_loop().time() + timeout

    async def _met() -> bool:
        result = predicate()
        if inspect.isawaitable(result):
            result = await result
        return bool(result)

    while not await _met():
        if asyncio.get_event_loop().time() >= deadline:
            raise AssertionError(msg or f"Condition not met within {timeout}s")
        await asyncio.sleep(interval)


async def _prepare_scout_job(
    runtime: RuntimeService,
    session_factory: async_sessionmaker[AsyncSession],
    config: CPLConfig,
) -> Job:
    from pathlib import Path

    job = _make_job(repo=config.repos[0])
    job.worktree_path = str(Path(config.repos[0]) / "job-worktree")
    Path(job.worktree_path).mkdir(exist_ok=True)
    job.model = "primary-heavy-model"
    await _create_db_job(session_factory, job)
    runtime._setup_action_policy = AsyncMock()  # type: ignore[method-assign]
    # Capture the configuration at the primary execution boundary; leave Scout
    # orchestration, terminal-state checks and persistence on their real paths.
    runtime._run_job_guarded = AsyncMock()  # type: ignore[method-assign]
    return job


@pytest.mark.asyncio
@pytest.mark.parametrize(("utility_sdk", "primary_sdk"), [("copilot", "claude"), ("claude", "copilot")])
async def test_scout_uses_job_policy_when_utility_and_primary_sdks_differ(
    runtime: RuntimeService,
    session_factory: async_sessionmaker[AsyncSession],
    config: CPLConfig,
    utility_sdk: str,
    primary_sdk: str,
) -> None:
    from backend.services.adapters.base_adapter import BaseAgentAdapter, PermissionDecision
    from backend.services.auth.permission_policy import PermissionRequest
    from backend.services.tools.preflight_curator import PreflightCurator

    class PolicyAdapter(BaseAgentAdapter, FakeAgentAdapter):
        pass

    job = await _prepare_scout_job(runtime, session_factory, config)
    primary = PolicyAdapter()
    utility = PolicyAdapter()
    config.runtime.default_sdk = utility_sdk
    runtime._adapter_registry = MagicMock()
    runtime._adapter_registry.get_adapter.side_effect = lambda sdk: {
        utility_sdk: utility,
        primary_sdk: primary,
    }[sdk]
    runtime._git_service = MagicMock()
    runtime.set_preflight_curator(PreflightCurator(utility, model="utility-model"))
    router = SimpleNamespace(execution_epoch="fixture-epoch", authorize_permission=AsyncMock(return_value=True))
    runtime._standalone_governance = SimpleNamespace(
        prepare_monitor_baseline=AsyncMock(return_value=None),
        for_job=lambda pin, policy, *, monitor_baseline: router,
    )
    runtime._job_contract_pins[job.id] = MagicMock()
    await RuntimeService._setup_action_policy(
        runtime,
        job.id,
        SessionConfig(workspace_path=job.worktree_path, prompt=job.prompt, sdk=primary_sdk),
        job.worktree_path,
        job_preset="locked",
    )
    router = runtime._policy_routers[job.id]
    utility.set_job_id("scout", job.id)
    utility.set_session_metadata("scout", SessionConfig(workspace_path=job.worktree_path, prompt="", job_id=job.id))
    result = await utility._evaluate_permission(
        "scout",
        job.id,
        PermissionRequest(kind="read", workspace_path=job.worktree_path, path="src.py"),
        tool_name="view",
    )
    assert result == PermissionDecision.allow
    router.authorize_permission.assert_awaited_once()
    assert primary._policy_router[job.id] is utility._policy_router[job.id]


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["configuring_policy", "starting_agent"])
@pytest.mark.parametrize("action", ["cancel", "shutdown"])
async def test_scout_startup_cannot_dispatch_after_cancel_or_shutdown(
    runtime: RuntimeService,
    session_factory: async_sessionmaker[AsyncSession],
    config: CPLConfig,
    event_bus: EventBus,
    stage: str,
    action: str,
) -> None:
    from backend.services.tools.preflight_curator import PreflightReport

    job = await _prepare_scout_job(runtime, session_factory, config)
    runtime.set_preflight_curator(MagicMock(curate=AsyncMock(return_value=PreflightReport(brief="Context"))))
    blocked = asyncio.Event()
    release = asyncio.Event()

    async def pause_start(event: SessionEvent) -> None:
        if event.kind == EventKind.job_setup_progress and event.payload["step"] == stage:
            blocked.set()
            await release.wait()

    event_bus.subscribe(pause_start)
    startup = asyncio.create_task(runtime._start_job(job))
    await asyncio.wait_for(blocked.wait(), timeout=2)
    if action == "cancel":
        await runtime.cancel(job.id)
    else:
        await runtime.shutdown()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await startup
    runtime._run_job_guarded.assert_not_awaited()
    assert job.id not in runtime._tasks
    assert job.id not in runtime._agent_sessions


@pytest.mark.asyncio
async def test_cancellation_after_startup_completion_still_stops_primary(runtime: RuntimeService) -> None:
    startup = asyncio.create_task(asyncio.sleep(0))
    await startup
    primary = asyncio.create_task(asyncio.sleep(60))
    runtime._starting_tasks["job-1"] = startup
    runtime._tasks["job-1"] = primary
    await runtime.cancel("job-1")
    with pytest.raises(asyncio.CancelledError):
        await primary


@pytest.mark.asyncio
async def test_scout_brief_reaches_primary_without_structural_service(
    runtime: RuntimeService,
    session_factory: async_sessionmaker[AsyncSession],
    config: CPLConfig,
    event_bus: EventBus,
) -> None:
    from backend.persistence.secondary_session_repo import SecondarySessionRepository
    from backend.services.tools.preflight_curator import PreflightReport, PreflightToolCall

    job = await _prepare_scout_job(runtime, session_factory, config)
    brief = "  src.py: target() uses the shared parser.\nRisk: callers expect None.\n"
    tool_call = PreflightToolCall(
        tool_name="view", tool_args='{"path":"src.py"}', result_text="def target(): pass", duration_ms=12.0
    )
    curator = MagicMock()

    async def curate(**kwargs: Any) -> PreflightReport:
        await kwargs["on_reasoning"]("Inspecting the task's entry point")
        await kwargs["on_tool_call"](tool_call)
        return PreflightReport(brief=brief, tool_calls=[tool_call])

    curator.curate = AsyncMock(side_effect=curate)
    runtime.set_preflight_curator(curator)
    published: list[SessionEvent] = []

    async def capture(event: SessionEvent) -> None:
        published.append(event)

    event_bus.subscribe(capture)
    await runtime._start_job(job)
    await runtime._tasks[job.id]

    primary = runtime._run_job_guarded.call_args.args[2]
    assert primary.memory_context == brief, "An absent structural service must not suppress the Scout handoff"
    assert primary.model == job.model
    assert primary.workspace_path == job.worktree_path
    curator.curate.assert_awaited_once()
    assert curator.curate.call_args.kwargs["repo"] == job.repo
    assert curator.curate.call_args.kwargs["worktree"] == job.worktree_path
    handoffs = [e for e in published if e.kind == EventKind.context_handoff]
    assert len(handoffs) == 1
    assert handoffs[0].payload["content"] == brief
    assert handoffs[0].payload["source"] == "preflight"
    assert any(e.kind == EventKind.secondary_session_started for e in published)
    assert any(e.kind == EventKind.job_setup_progress and e.payload["step"] == "exploring_codebase" for e in published)

    repository = SecondarySessionRepository(session_factory)
    sessions = await repository.get_by_job(job.id)
    assert len(sessions) == 1
    assert sessions[0].kind == "preflight"
    assert sessions[0].status == "completed"
    assert sessions[0].output == brief
    assert handoffs[0].payload["source_session_id"] == sessions[0].id
    entries = await repository.get_entries(sessions[0].id)
    assert [entry.seq for entry in entries] == [1, 2]
    assert entries[0].content == "Inspecting the task's entry point"
    assert entries[1].tool_name == "view"
    assert entries[1].tool_args == tool_call.tool_args
    assert entries[1].content == tool_call.result_text
    assert entries[1].duration_ms == 12.0
    assert entries[1].tool_success is True
    streamed_entries = [e.payload["entry"] for e in published if e.kind == EventKind.secondary_session_entry]
    assert [entry["seq"] for entry in streamed_entries] == [1, 2]
    assert streamed_entries[1]["tool_name"] == entries[1].tool_name


@pytest.mark.asyncio
@pytest.mark.parametrize("continuation", ["sdk_resume", "later_session"])
async def test_scout_only_briefs_a_jobs_first_session(
    runtime: RuntimeService,
    session_factory: async_sessionmaker[AsyncSession],
    config: CPLConfig,
    continuation: str,
) -> None:
    job = await _prepare_scout_job(runtime, session_factory, config)
    curator = MagicMock(curate=AsyncMock())
    runtime.set_preflight_curator(curator)
    if continuation == "sdk_resume":
        await runtime._start_job(job, override_prompt="Continue", resume_sdk_session_id="sdk-1")
    else:
        job.session_count = 2
        await runtime._start_job(job, override_prompt="Continue")
    await runtime._tasks[job.id]

    curator.curate.assert_not_called()
    runtime._run_job_guarded.assert_awaited_once()


@pytest.mark.asyncio
async def test_scout_missing_worktree_fails_visibly_without_repo_fallback(
    runtime: RuntimeService,
    session_factory: async_sessionmaker[AsyncSession],
    config: CPLConfig,
    event_bus: EventBus,
) -> None:
    from backend.persistence.secondary_session_repo import SecondarySessionRepository

    job = await _prepare_scout_job(runtime, session_factory, config)
    job.worktree_path = None
    curator = MagicMock()
    curator.curate = AsyncMock()
    runtime.set_preflight_curator(curator)
    published: list[SessionEvent] = []

    async def capture(event: SessionEvent) -> None:
        published.append(event)

    event_bus.subscribe(capture)
    session_config = SessionConfig(workspace_path=job.repo, prompt="Inspect the task", job_id=job.id)
    result = await runtime._run_preflight_curator(job, session_config)

    assert result is session_config
    curator.curate.assert_not_awaited()
    sessions = await SecondarySessionRepository(session_factory).get_by_job(job.id)
    assert len(sessions) == 1
    assert sessions[0].status == "failed"
    assert sessions[0].output is None
    assert any(
        event.kind == EventKind.secondary_session_completed and event.payload["status"] == "failed"
        for event in published
    )
    assert not any(event.kind == EventKind.context_handoff for event in published)


@pytest.mark.asyncio
async def test_scout_accounting_is_persisted_without_changing_primary_model(
    runtime: RuntimeService,
    session_factory: async_sessionmaker[AsyncSession],
    config: CPLConfig,
) -> None:
    from backend.persistence.job_repo import JobRepository
    from backend.persistence.secondary_session_repo import SecondarySessionRepository

    job = await _prepare_scout_job(runtime, session_factory, config)
    report = SimpleNamespace(
        brief="src.py contains the shared parser.",
        tool_calls=[],
        elapsed_ms=15.0,
        input_tokens=200,
        output_tokens=50,
        cost_usd=0.002,
        model="utility-observed",
    )
    curator = MagicMock()
    curator.curate = AsyncMock(return_value=report)
    runtime.set_preflight_curator(curator)

    await runtime._start_job(job)
    await runtime._tasks[job.id]

    sessions = await SecondarySessionRepository(session_factory).get_by_job(job.id)
    assert len(sessions) == 1
    assert sessions[0].input_tokens == report.input_tokens
    assert sessions[0].output_tokens == report.output_tokens
    assert sessions[0].cost_usd == pytest.approx(report.cost_usd)
    assert json.loads(sessions[0].metadata_json)["model"] == report.model
    assert sessions[0].status == "completed"
    assert sessions[0].output == report.brief
    primary = runtime._run_job_guarded.call_args.args[2]
    assert primary.model == job.model
    assert primary.memory_context == report.brief
    async with session_factory() as session:
        persisted_job = await JobRepository(session).get(job.id)
    assert persisted_job is not None
    assert persisted_job.model == job.model


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [RuntimeError("Scout failed"), TimeoutError("Scout timed out")])
async def test_scout_failure_remains_visible_without_fabricated_handoff(
    runtime: RuntimeService,
    session_factory: async_sessionmaker[AsyncSession],
    config: CPLConfig,
    event_bus: EventBus,
    error: Exception,
) -> None:
    from backend.persistence.secondary_session_repo import SecondarySessionRepository

    job = await _prepare_scout_job(runtime, session_factory, config)
    curator = MagicMock()
    curator.curate = AsyncMock(side_effect=error)
    runtime.set_preflight_curator(curator)
    published: list[SessionEvent] = []

    async def capture(event: SessionEvent) -> None:
        published.append(event)

    event_bus.subscribe(capture)
    await runtime._start_job(job)
    await runtime._tasks[job.id]

    primary = runtime._run_job_guarded.call_args.args[2]
    assert not primary.memory_context
    assert primary.model == job.model
    assert not any(e.kind == EventKind.context_handoff for e in published)
    sessions = await SecondarySessionRepository(session_factory).get_by_job(job.id)
    assert len(sessions) == 1
    assert sessions[0].status in {"failed", "timeout"}
    assert sessions[0].output is None
    completed = [e for e in published if e.kind == EventKind.secondary_session_completed]
    assert len(completed) == 1
    assert completed[0].payload["status"] == sessions[0].status


@pytest.mark.asyncio
async def test_empty_scout_result_does_not_emit_handoff(
    runtime: RuntimeService,
    session_factory: async_sessionmaker[AsyncSession],
    config: CPLConfig,
    event_bus: EventBus,
) -> None:
    from backend.persistence.secondary_session_repo import SecondarySessionRepository
    from backend.services.tools.preflight_curator import PreflightReport

    job = await _prepare_scout_job(runtime, session_factory, config)
    curator = MagicMock()
    curator.curate = AsyncMock(return_value=PreflightReport())
    runtime.set_preflight_curator(curator)
    published: list[SessionEvent] = []

    async def capture(event: SessionEvent) -> None:
        published.append(event)

    event_bus.subscribe(capture)
    await runtime._start_job(job)
    await runtime._tasks[job.id]

    assert not runtime._run_job_guarded.call_args.args[2].memory_context
    assert not any(e.kind == EventKind.context_handoff for e in published)
    sessions = await SecondarySessionRepository(session_factory).get_by_job(job.id)
    assert len(sessions) == 1
    assert sessions[0].status == "completed"
    assert sessions[0].output is None


@pytest.mark.asyncio
async def test_cancel_during_scout_stops_scout_and_never_launches_primary(
    runtime: RuntimeService,
    session_factory: async_sessionmaker[AsyncSession],
    config: CPLConfig,
    event_bus: EventBus,
) -> None:
    from backend.persistence.job_repo import JobRepository
    from backend.services.tools.preflight_curator import PreflightReport

    job = await _prepare_scout_job(runtime, session_factory, config)
    entered = asyncio.Event()
    stopped = asyncio.Event()
    curator = MagicMock()

    async def curate(**kwargs: Any) -> PreflightReport:
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()
        return PreflightReport()

    curator.curate = AsyncMock(side_effect=curate)
    runtime.set_preflight_curator(curator)
    published: list[SessionEvent] = []

    async def capture(event: SessionEvent) -> None:
        published.append(event)

    event_bus.subscribe(capture)
    start = asyncio.create_task(runtime._start_job(job))
    try:
        await asyncio.wait_for(entered.wait(), timeout=2)
        async with session_factory() as session:
            await JobRepository(session).update_state(job.id, JobState.canceled, datetime.now(UTC))
            await session.commit()
        await runtime.cancel(job.id)
        # A bounded yield distinguishes a real interruption from merely waiting
        # for the Scout's normal (potentially two-minute) deadline.
        for _ in range(20):
            if stopped.is_set():
                break
            await asyncio.sleep(0.01)
        assert stopped.is_set(), "Canceling a job must interrupt its active Scout"
        await asyncio.gather(start, return_exceptions=True)
        runtime._run_job_guarded.assert_not_awaited()
        assert not any(e.kind == EventKind.context_handoff for e in published)
        assert not any(
            e.kind == EventKind.job_setup_progress and e.payload["step"] == "starting_agent" for e in published
        )
    finally:
        start.cancel()
        await asyncio.gather(start, return_exceptions=True)


@pytest.mark.asyncio
async def test_http_cancel_order_preserves_scout_terminal_history(
    runtime: RuntimeService, config: CPLConfig, tmp_path: Path
) -> None:
    from contextlib import asynccontextmanager

    from backend.api.jobs import cancel_job
    from backend.di import RequestProvider
    from backend.persistence.secondary_session_repo import SecondarySessionRepository

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'cancel.db'}")

    @sa_event.listens_for(engine.sync_engine, "connect")
    def configure(connection, _record):
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA busy_timeout=1000")

    async with engine.begin() as connection:
        await create_schema(connection)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    runtime._session_factory = factory
    job = await _prepare_scout_job(runtime, factory, config)
    entered = asyncio.Event()
    curator = MagicMock()

    async def curate(**kwargs: Any) -> None:
        entered.set()
        await asyncio.Event().wait()

    curator.curate = AsyncMock(side_effect=curate)
    runtime.set_preflight_curator(curator)
    start = asyncio.create_task(runtime._start_job(job))
    try:
        await asyncio.wait_for(entered.wait(), timeout=2)
        request_scope = asynccontextmanager(RequestProvider().session)
        async with request_scope(factory) as request_session:
            response = await cancel_job(job.id, runtime._make_job_service(request_session), runtime, AsyncMock())
            assert response.state == "canceled"
            # Response transmission can yield before the real provider commits.
            await asyncio.sleep(0.05)
        await asyncio.gather(start, return_exceptions=True)
        sessions = await SecondarySessionRepository(factory).get_by_job(job.id)
        assert len(sessions) == 1
        assert sessions[0].status == "failed"
        assert sessions[0].completed_at is not None
        runtime._run_job_guarded.assert_not_awaited()
    finally:
        start.cancel()
        await asyncio.gather(start, return_exceptions=True)
        await engine.dispose()


@pytest.mark.asyncio
async def test_scout_timeout_retains_observed_accounting(
    runtime: RuntimeService,
    session_factory: async_sessionmaker[AsyncSession],
    config: CPLConfig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from backend.persistence.secondary_session_repo import SecondarySessionRepository
    from backend.services.tools import preflight_curator

    job = await _prepare_scout_job(runtime, session_factory, config)
    adapter = AsyncMock()
    adapter.create_session.return_value = "timed-scout"

    async def stream(session_id: str):
        yield new_event(
            job.id,
            EventKind.telemetry_usage,
            {"model": "utility-observed", "input_tokens": 100, "output_tokens": 20, "cost_usd": 0.003},
        )
        await asyncio.Event().wait()

    adapter.stream_events = MagicMock(side_effect=stream)
    monkeypatch.setattr(preflight_curator, "_SESSION_TIMEOUT_S", 0.02)
    runtime.set_preflight_curator(preflight_curator.PreflightCurator(adapter, model=config.runtime.utility_model))
    await runtime._start_job(job)
    await runtime._tasks[job.id]
    sessions = await SecondarySessionRepository(session_factory).get_by_job(job.id)
    assert len(sessions) == 1
    assert sessions[0].status == "timeout"
    assert sessions[0].output is None
    assert sessions[0].input_tokens == 100
    assert sessions[0].output_tokens == 20
    assert sessions[0].cost_usd == pytest.approx(0.003)
    assert json.loads(sessions[0].metadata_json)["model"] == "utility-observed"
    assert not runtime._run_job_guarded.call_args.args[2].memory_context


@pytest.mark.asyncio
async def test_shutdown_stops_scout_before_primary_launch(
    runtime: RuntimeService,
    session_factory: async_sessionmaker[AsyncSession],
    config: CPLConfig,
) -> None:
    job = await _prepare_scout_job(runtime, session_factory, config)
    entered = asyncio.Event()
    stopped = asyncio.Event()
    curator = MagicMock()

    async def curate(**kwargs: Any) -> None:
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    curator.curate = AsyncMock(side_effect=curate)
    runtime.set_preflight_curator(curator)
    start = asyncio.create_task(runtime._start_job(job))
    try:
        await asyncio.wait_for(entered.wait(), timeout=2)
        await runtime.shutdown()
        await asyncio.gather(start, return_exceptions=True)
        assert stopped.is_set()
        runtime._run_job_guarded.assert_not_awaited()
    finally:
        start.cancel()
        await asyncio.gather(start, return_exceptions=True)


@pytest.mark.asyncio
async def test_create_followup_job_uses_parent_handoff_context(runtime: RuntimeService) -> None:
    parent = _make_job(job_id="parent", state=JobState.review)
    parent.preset = Preset.locked
    parent.model = "gpt-5.4"
    parent.sdk = "claude"
    parent.verify = True
    parent.self_review = True
    parent.max_turns = 4
    parent.verify_prompt = "Verify this carefully"
    parent.self_review_prompt = "Review your work"
    parent.agent = "factory"
    parent.profile_id = "factory"
    parent.profile_revision_id = "factory-r2"

    child = _make_job(job_id="child", state=JobState.preparing)
    child.prompt = "Add regression coverage"

    fake_service = SimpleNamespace(
        get_job=AsyncMock(side_effect=[parent, child]),
        create_job=AsyncMock(return_value=child),
    )
    runtime._make_job_service = lambda session: fake_service  # type: ignore[assignment, return-value]
    runtime._build_followup_handoff_prompt_for_job = AsyncMock(return_value="FOLLOWUP HANDOFF")  # type: ignore[method-assign]
    runtime.setup_and_start = AsyncMock(return_value=child)  # type: ignore[method-assign]
    runtime.start_or_enqueue = AsyncMock(return_value=None)  # type: ignore[method-assign]

    result = await runtime.create_followup_job("parent", "  Add regression coverage  ")

    assert result is child
    assert fake_service.get_job.await_args_list[0].args == ("parent",)
    fake_service.create_job.assert_awaited_once_with(
        JobSpec(
            repo=parent.repo,
            prompt="Add regression coverage",
            base_ref=parent.base_ref,
            preset=Preset.locked,
            model="gpt-5.4",
            sdk="claude",
            verify=True,
            self_review=True,
            max_turns=4,
            verify_prompt="Verify this carefully",
            self_review_prompt="Review your work",
            parent_job_id="parent",
            parent_job_context="This is a follow-up task continuing work from 'parent' (parent job: parent).",
            agent="factory",
            profile_id="factory",
            profile_revision_id="factory-r2",
        )
    )
    # The follow-up is created in ``preparing``, so it needs workspace setup; going straight to the
    # scheduler would lose the start claim.
    runtime.setup_and_start.assert_awaited_once_with(child, override_prompt="FOLLOWUP HANDOFF")
    runtime.start_or_enqueue.assert_not_awaited()
    assert fake_service.get_job.await_args_list[1].args == ("child",)


@pytest.mark.asyncio
async def test_create_followup_job_announces_nothing_when_setup_failed(runtime: RuntimeService) -> None:
    parent = _make_job(job_id="parent", state=JobState.review)
    child = _make_job(job_id="child", state=JobState.preparing)
    failed_child = _make_job(job_id="child", state=JobState.failed)
    fake_service = SimpleNamespace(
        get_job=AsyncMock(side_effect=[parent, failed_child]),
        create_job=AsyncMock(return_value=child),
    )
    runtime._make_job_service = lambda session: fake_service  # type: ignore[assignment, return-value]
    runtime._build_followup_handoff_prompt_for_job = AsyncMock(return_value="HANDOFF")  # type: ignore[method-assign]
    runtime.setup_and_start = AsyncMock(return_value=failed_child)  # type: ignore[method-assign]
    published: list[str] = []

    async def publish(event: Any) -> None:
        published.append(event.kind)

    runtime._event_bus.publish = publish  # type: ignore[method-assign]

    result = await runtime.create_followup_job("parent", "Add regression coverage")

    assert result.state == JobState.failed
    assert EventKind.context_handoff not in published
    assert EventKind.job_child_created not in published


class ResumeFallbackAdapter(AgentAdapterInterface):
    def __init__(self, *, first_attempt_progress: bool = False) -> None:
        self.configs: list[SessionConfig] = []
        self._first_attempt_progress = first_attempt_progress

    async def create_session(self, config: SessionConfig) -> str:
        self.configs.append(config)
        return f"resume-{len(self.configs)}"

    async def stream_events(self, session_id: str) -> AsyncGenerator[SessionEvent, None]:
        attempt = int(session_id.rsplit("-", 1)[1])
        if attempt == 1:
            if self._first_attempt_progress:
                yield new_event(
                    session_id=session_id,
                    kind=EventKind.message_assistant,
                    payload={"content": "I resumed and started working."},
                )
            yield new_event(
                session_id=session_id,
                kind=EventKind.job_failed,
                payload={"message": "Execution failed: CAPIError: 400 400 Bad Request\n"},
            )
            return

        yield new_event(
            session_id=session_id,
            kind=EventKind.message_assistant,
            payload={"content": "Recovered via opaque handoff."},
        )

    async def send_message(self, session_id: str, message: str, *, admission: Any = None) -> None:
        return None

    async def abort_session(self, session_id: str) -> None:
        return None

    async def complete(self, prompt: str) -> CompletionResult:
        return CompletionResult(text="{}")

    def set_policy_router(self, router: object, policy: object, job_id: str, cwd: str) -> None:
        pass

    def update_repo_policy(self, job_id: str, policy: object) -> None:
        pass

    def set_job_id(self, session_id: str, job_id: str) -> None:
        pass


# ---------------------------------------------------------------------------
# RuntimeService — capacity & queueing
# ---------------------------------------------------------------------------


class TestCapacityAndQueueing:
    async def test_start_job_within_capacity(
        self, runtime: RuntimeService, session_factory: async_sessionmaker[AsyncSession], config: CPLConfig
    ) -> None:
        job = _make_job(repo=config.repos[0])
        await _create_db_job(session_factory, job)

        await runtime.start_or_enqueue(job)
        # The FakeAgentAdapter finishes fast (delay=0), so the job should complete
        await _wait_until(lambda: runtime.running_count == 0, msg="job did not complete")

    async def test_enqueue_when_at_capacity(
        self, runtime: RuntimeService, session_factory: async_sessionmaker[AsyncSession], config: CPLConfig
    ) -> None:
        """When max_concurrent_jobs is reached, new jobs get enqueued."""
        # Create a slow adapter so jobs stay in-flight
        slow_adapter = FakeAgentAdapter(delay=2.0)
        runtime._adapter_registry._fake = slow_adapter

        jobs = []
        for i in range(3):
            job = _make_job(job_id=f"job-{i}", repo=config.repos[0])
            await _create_db_job(session_factory, job)
            jobs.append(job)

        # Start first two (within default capacity of 2)
        await runtime.start_or_enqueue(jobs[0])
        await runtime.start_or_enqueue(jobs[1])
        assert runtime.running_count == 2

        # Third should be enqueued
        await runtime.start_or_enqueue(jobs[2])
        # running_count shouldn't increase (still 2 running tasks)
        assert runtime.running_count == 2

        # Verify job-2 was transitioned to queued state in DB
        async with session_factory() as session:
            from backend.persistence.job_repo import JobRepository

            repo = JobRepository(session)
            row = await repo.get("job-2")
            assert row is not None
            assert row.state == JobState.queued

    async def test_running_count_property(self, runtime: RuntimeService) -> None:
        assert runtime.running_count == 0
        assert runtime.max_concurrent == 2  # default


# ---------------------------------------------------------------------------
# RuntimeService — TF-native managed pre-step
# ---------------------------------------------------------------------------


class TestProcessAgentEvent:
    async def test_log_event_publishes(self, runtime: RuntimeService) -> None:
        event = new_event("job-1", EventKind.log_line_emitted, {"level": "info", "message": "test"})
        action, error = await runtime._process_agent_event("job-1", event, None, "rejected")
        assert action == EventAction.publish
        assert error is None

    async def test_transcript_event_publishes(self, runtime: RuntimeService) -> None:
        event = new_event("job-1", EventKind.message_assistant, {"content": "hello"})
        action, error = await runtime._process_agent_event("job-1", event, None, "rejected")
        assert action == EventAction.publish
        assert error is None

    async def test_file_edited_publishes_to_processor_funnel(self, runtime: RuntimeService) -> None:
        event = new_event("job-1", EventKind.file_edited, {"path": "foo.py"})
        action, error = await runtime._process_agent_event("job-1", event, None, "rejected")
        assert action == EventAction.publish
        assert error is None

    async def test_tool_events_track_active_tool(self, runtime: RuntimeService) -> None:
        started = new_event("job-1", EventKind.tool_call_started, {"tool_name": "bash", "arguments": {"command": "ls"}})
        action, error = await runtime._process_agent_event("job-1", started, None, "rejected")
        assert action == EventAction.publish
        assert error is None
        assert runtime._active_tool["job-1"][0] == "bash"
        assert runtime._active_tool["job-1"][2] == '{"command": "ls"}'

        completed = new_event("job-1", EventKind.tool_call_completed, {"tool_name": "bash"})
        action, error = await runtime._process_agent_event("job-1", completed, None, "rejected")
        assert action == EventAction.publish
        assert error is None
        assert "job-1" not in runtime._active_tool

    async def test_error_event_reports_error_reason(self, runtime: RuntimeService) -> None:
        event = new_event("job-1", EventKind.job_failed, {"message": "boom"})
        action, error = await runtime._process_agent_event("job-1", event, None, "rejected")
        assert action == EventAction.publish
        assert error == "boom"


# ---------------------------------------------------------------------------
# RuntimeService — job lifecycle
# ---------------------------------------------------------------------------


class TestJobLifecycle:
    async def test_successful_job_publishes_events(
        self,
        runtime: RuntimeService,
        event_bus: EventBus,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
    ) -> None:
        published: list[SessionEvent] = []

        async def _collect(e: SessionEvent) -> None:
            published.append(e)

        event_bus.subscribe(_collect)

        job = _make_job(repo=config.repos[0])
        await _create_db_job(session_factory, job)

        await runtime.start_or_enqueue(job)
        await _wait_until(
            lambda: any(e.kind == EventKind.job_review for e in published),
            msg="job_review event not published",
        )

        # Should have log, transcript events + job_review
        # (diff_updated events now come from DiffService which requires a real git worktree)
        kinds = [e.kind for e in published]
        assert EventKind.log_line_emitted in kinds
        assert any(k in TRANSCRIPT_KINDS for k in kinds)
        assert EventKind.job_review in kinds

    async def test_cancel_running_job(
        self, runtime: RuntimeService, session_factory: async_sessionmaker[AsyncSession], config: CPLConfig
    ) -> None:
        # Use slow adapter to keep job running
        slow_adapter = FakeAgentAdapter(delay=0.3)
        runtime._adapter_registry._fake = slow_adapter

        job = _make_job(repo=config.repos[0])
        await _create_db_job(session_factory, job)

        await runtime.start_or_enqueue(job)
        await _wait_until(lambda: runtime.running_count == 1, msg="job did not start")
        await asyncio.sleep(0.2)  # let task progress past setup

        await runtime.cancel(job.id)
        await _wait_until(lambda: runtime.running_count == 0, msg="job did not stop after cancel")

    async def test_cancel_queued_job(
        self, runtime: RuntimeService, session_factory: async_sessionmaker[AsyncSession], config: CPLConfig
    ) -> None:
        """cancel() for a non-running job is a no-op (state change is the API layer's job)."""
        slow_adapter = FakeAgentAdapter(delay=0.3)
        runtime._adapter_registry._fake = slow_adapter

        # Fill capacity
        j1 = _make_job(job_id="j1", repo=config.repos[0])
        j2 = _make_job(job_id="j2", repo=config.repos[0])
        j3 = _make_job(job_id="j3", repo=config.repos[0])
        await _create_db_job(session_factory, j1)
        await _create_db_job(session_factory, j2)
        await _create_db_job(session_factory, j3)

        await runtime.start_or_enqueue(j1)
        await runtime.start_or_enqueue(j2)
        await runtime.start_or_enqueue(j3)  # queued
        await asyncio.sleep(0.1)

        # cancel() should be a no-op for queued jobs (no task to cancel)
        await runtime.cancel("j3")
        async with session_factory() as session:
            from backend.persistence.job_repo import JobRepository

            repo = JobRepository(session)
            row = await repo.get("j3")
            assert row is not None
            # State remains queued — API layer handles the transition
            assert row.state == JobState.queued

    async def test_send_message_delegates_to_session(
        self, runtime: RuntimeService, session_factory: async_sessionmaker[AsyncSession], config: CPLConfig
    ) -> None:
        slow_adapter = FakeAgentAdapter(delay=0.3)
        runtime._adapter_registry._fake = slow_adapter

        job = _make_job(repo=config.repos[0])
        await _create_db_job(session_factory, job)

        await runtime.start_or_enqueue(job)
        # Messages are refused until the SDK session exists, so wait for it rather than a fixed delay.
        for _ in range(100):
            live = runtime._agent_sessions.get(job.id)
            if live is not None and live.session_id:
                break
            await asyncio.sleep(0.01)
        else:
            pytest.fail("the SDK session never started")

        # Should not raise
        await runtime.send_message(job.id, "hello")
        # Non-existent job should also not raise
        await runtime.send_message("no-such-job", "hello")

    async def test_send_message_auto_resumes_terminal_job(
        self,
        runtime: RuntimeService,
        event_bus: EventBus,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
    ) -> None:
        """send_message on a job with no live session but a terminal DB state auto-resumes it."""
        published: list[SessionEvent] = []

        async def _collect(e: SessionEvent) -> None:
            published.append(e)

        event_bus.subscribe(_collect)

        # Insert a review job with no in-memory session
        job = _make_job(repo=config.repos[0], state=JobState.review)
        await _create_db_job(session_factory, job)

        result = await runtime.send_message(job.id, "please continue")
        assert result is True

        # Give the resumed task time to run to completion
        await asyncio.sleep(0.5)

        # The auto-resume should have published a session_resumed event
        kinds = [e.kind for e in published]
        assert EventKind.session_resumed in kinds

        # The operator message should appear as a transcript entry
        transcript_events = [e for e in published if e.kind in TRANSCRIPT_KINDS]
        operator_msgs = [e for e in transcript_events if e.kind == EventKind.message_user]
        assert any("please continue" in e.payload.get("content", "") for e in operator_msgs)

    async def test_send_message_auto_resumes_orphaned_running_job(
        self,
        runtime: RuntimeService,
        event_bus: EventBus,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
    ) -> None:
        """send_message on a job in 'running' state with no live session recovers it in place."""
        published: list[SessionEvent] = []

        async def _collect(e: SessionEvent) -> None:
            published.append(e)

        event_bus.subscribe(_collect)

        # Simulate an orphaned running job (e.g. server was killed mid-run)
        job = _make_job(repo=config.repos[0], state=JobState.running)
        await _create_db_job(session_factory, job)

        result = await runtime.send_message(job.id, "retry please")
        assert result is True

        # Wait for the resumed task to finish
        await _wait_until(
            lambda: any(e.kind == EventKind.session_resumed for e in published),
            msg="session_resumed event not published",
        )
        await _wait_until(lambda: runtime.running_count == 0, msg="resumed job did not finish")

        kinds = [e.kind for e in published]
        assert EventKind.job_failed not in kinds
        assert EventKind.session_resumed in kinds

        # DB should end in review/failed/canceled after the resumed run
        async with session_factory() as session:
            from backend.persistence.job_repo import JobRepository

            repo = JobRepository(session)
            row = await repo.get(job.id)
            assert row is not None
            assert row.state in (JobState.review, JobState.failed, JobState.canceled)

    async def test_send_message_returns_false_for_nonexistent_job(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
    ) -> None:
        """send_message returns False (not an error) for a job that doesn't exist."""
        result = await runtime.send_message("nonexistent-job", "hello")
        assert result is False

    async def test_pause_job_no_session_returns_false(
        self,
        runtime: RuntimeService,
    ) -> None:
        """pause_job returns False when no agent session is running."""
        result = await runtime.pause_job("nonexistent-job")
        assert result is False

    async def test_pause_job_blocks_tools_and_interrupts(
        self,
        runtime: RuntimeService,
        adapter: FakeAgentAdapter,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
    ) -> None:
        """pause_job blocks tools, interrupts the session, and sends the pause message."""
        slow_adapter = FakeAgentAdapter(delay=2.0)
        runtime._adapter_registry._fake = slow_adapter

        job = _make_job(repo=config.repos[0])
        await _create_db_job(session_factory, job)

        await runtime.start_or_enqueue(job)
        await _wait_until(lambda: runtime.running_count == 1, msg="job did not start")
        await asyncio.sleep(0.5)  # let task progress past setup

        result = await runtime.pause_job(job.id)
        assert result is True

        # Adapter should have been interrupted
        assert len(slow_adapter._interrupted) == 1
        # Adapter should have been told to pause tools
        assert len(slow_adapter._paused) == 1
        # A pause message should have been sent
        assert any("stop what you are doing" in msg for _, msg in slow_adapter._messages)

    async def test_send_message_clears_pause(
        self,
        runtime: RuntimeService,
        adapter: FakeAgentAdapter,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
    ) -> None:
        """Sending a follow-up message after pause lifts the tool block."""
        slow_adapter = FakeAgentAdapter(delay=0.3)
        runtime._adapter_registry._fake = slow_adapter

        job = _make_job(repo=config.repos[0])
        await _create_db_job(session_factory, job)

        await runtime.start_or_enqueue(job)
        await _wait_until(lambda: runtime.running_count == 1, msg="job did not start")
        await asyncio.sleep(0.2)  # let task progress past setup

        await runtime.pause_job(job.id)
        assert len(slow_adapter._paused) == 1

        await runtime.send_message(job.id, "continue working")
        # Tool block should be cleared
        assert len(slow_adapter._paused) == 0

    async def test_send_message_lifts_pause_under_the_execution_hold(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
    ) -> None:
        """A resume cannot interleave with a pause that holds the job."""
        job = _make_job(repo=config.repos[0], state=JobState.running)
        await _create_db_job(session_factory, job)
        await runtime.pause_job(job.id)
        live = MagicMock()
        live.send_message = AsyncMock()
        runtime._agent_sessions[job.id] = live

        async with runtime._execution_control.hold(job.id):
            resume = asyncio.create_task(runtime.send_message(job.id, "carry on"))
            await asyncio.sleep(0.05)
            live.resume_tools.assert_not_called()
            assert await self._operator_paused_at(session_factory, job.id) is not None
        await resume

        live.resume_tools.assert_called_once()
        assert await self._operator_paused_at(session_factory, job.id) is None

    async def test_orphan_resume_lifts_pause_under_the_execution_hold(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
    ) -> None:
        """Without a live session, the pause clear still waits for a concurrent pause."""
        job = _make_job(repo=config.repos[0], state=JobState.running)
        await _create_db_job(session_factory, job)
        await runtime.pause_job(job.id)
        runtime._resume_orphaned = AsyncMock(return_value=True)  # type: ignore[method-assign]

        async with runtime._execution_control.hold(job.id):
            resume = asyncio.create_task(runtime.send_message(job.id, "carry on"))
            await asyncio.sleep(0.05)
            assert await self._operator_paused_at(session_factory, job.id) is not None
        assert await resume is True

        assert await self._operator_paused_at(session_factory, job.id) is None
        runtime._resume_orphaned.assert_awaited_once()

    @staticmethod
    async def _operator_paused_at(session_factory: async_sessionmaker[AsyncSession], job_id: str) -> object:
        from backend.persistence.job_repo import JobRepository

        async with session_factory() as session:
            job = await JobRepository(session).get(job_id)
        assert job is not None
        return job.operator_paused_at

    async def test_pause_without_session_persists_and_holds_the_job(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
    ) -> None:
        job = _make_job(repo=config.repos[0], state=JobState.running)
        await _create_db_job(session_factory, job)

        assert await runtime.pause_job(job.id) is True
        assert await self._operator_paused_at(session_factory, job.id) is not None

        # An answer must not restart the job without the pause.
        with pytest.raises(StateConflictError, match="held"):
            await runtime.send_message(job.id, "answer", resume_tools=False)

    async def test_operator_message_lifts_a_persisted_pause(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        job = _make_job(repo=config.repos[0], state=JobState.running)
        await _create_db_job(session_factory, job)
        await runtime.pause_job(job.id)
        monkeypatch.setattr(runtime, "_resume_orphaned", AsyncMock(return_value=True))

        assert await runtime.send_message(job.id, "carry on") is True
        assert await self._operator_paused_at(session_factory, job.id) is None

    async def test_restarted_session_starts_with_a_persisted_pause(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
    ) -> None:
        slow_adapter = FakeAgentAdapter(delay=0.5)
        runtime._adapter_registry._fake = slow_adapter
        configs: list[SessionConfig] = []
        create_session = slow_adapter.create_session

        async def record(config: SessionConfig) -> str:
            configs.append(config)
            return await create_session(config)

        slow_adapter.create_session = record  # type: ignore[method-assign]
        job = _make_job(repo=config.repos[0])
        await _create_db_job(session_factory, job)
        await runtime.pause_job(job.id)

        await runtime.start_or_enqueue(job)
        await _wait_until(lambda: bool(configs), msg="session was not created")

        assert configs[0].start_tools_paused is True
        assert runtime._agent_sessions[job.id].tools_paused is True

    async def test_pending_approval_holds_the_job_but_not_its_tools(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
    ) -> None:
        job = _make_job(repo=config.repos[0], state=JobState.running)
        await _create_db_job(session_factory, job)
        runtime._waiting_for_approval.add(job.id)

        assert await runtime._holds_tools(job.id) is False
        assert await runtime._is_held(job.id) is True

    @pytest.mark.parametrize("message", [None, "carry on"])
    async def test_gate_approval_keeps_an_operator_pause(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
        message: str | None,
    ) -> None:
        slow_adapter = FakeAgentAdapter(delay=2.0)
        runtime._adapter_registry._fake = slow_adapter
        job = _make_job(repo=config.repos[0])
        await _create_db_job(session_factory, job)
        await runtime.start_or_enqueue(job)
        await _wait_until(lambda: runtime.running_count == 1, msg="job did not start")
        await _wait_until(lambda: runtime._agent_sessions[job.id].session_id is not None, msg="no session")

        await runtime.pause_job(job.id)
        await runtime.handle_sidecar_gate(job.id, "arbiter", "hold", "check")
        await runtime.resolve_sidecar_gate(job.id, "approve", message)

        assert job.id not in runtime._active_gates
        assert runtime._agent_sessions[job.id].tools_paused is True
        assert len(slow_adapter._paused) == 1
        assert await self._operator_paused_at(session_factory, job.id) is not None

    @pytest.mark.parametrize("lift", [False, True])
    async def test_explicit_resume_lifts_the_operator_pause_only_when_asked(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
        lift: bool,
    ) -> None:
        job = _make_job(repo=config.repos[0], state=JobState.review)
        await _create_db_job(session_factory, job)
        await runtime._set_operator_paused(job.id, paused=True)
        runtime.start_or_enqueue = AsyncMock()  # type: ignore[method-assign]

        await runtime.resume_job(job.id, "again", lift_operator_pause=lift)

        runtime.start_or_enqueue.assert_awaited_once()
        assert (await self._operator_paused_at(session_factory, job.id) is None) is lift

    async def test_refused_explicit_resume_keeps_the_operator_pause(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
    ) -> None:
        job = _make_job(repo=config.repos[0], state=JobState.running)
        await _create_db_job(session_factory, job)
        await runtime.pause_job(job.id)

        with pytest.raises(StateConflictError, match="resumable"):
            await runtime.resume_job(job.id, "again", lift_operator_pause=True)
        assert await self._operator_paused_at(session_factory, job.id) is not None

    async def test_explicit_resume_whose_start_fails_restores_the_operator_pause(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
    ) -> None:
        job = _make_job(repo=config.repos[0], state=JobState.review)
        await _create_db_job(session_factory, job)
        await runtime._set_operator_paused(job.id, paused=True)
        runtime.start_or_enqueue = AsyncMock(side_effect=RuntimeError("start failed"))  # type: ignore[method-assign]

        with pytest.raises(RuntimeError, match="start failed"):
            await runtime.resume_job(job.id, "again", lift_operator_pause=True)

        assert await self._operator_paused_at(session_factory, job.id) is not None
        restored = await runtime._get_job(job.id)
        assert restored is not None and restored.state == JobState.review

    async def test_failed_explicit_resume_keeps_a_newer_operator_decision(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
    ) -> None:
        job = _make_job(repo=config.repos[0], state=JobState.review)
        await _create_db_job(session_factory, job)
        await runtime._set_operator_paused(job.id, paused=True)

        async def paused_and_resumed_then_failed(*_args: object, **_kwargs: object) -> None:
            # The operator pauses and resumes again while the start is in flight, then it fails.
            await runtime._set_operator_paused(job.id, paused=True)
            await runtime._set_operator_paused(job.id, paused=False)
            raise RuntimeError("start failed")

        runtime.start_or_enqueue = AsyncMock(side_effect=paused_and_resumed_then_failed)  # type: ignore[method-assign]

        with pytest.raises(RuntimeError, match="start failed"):
            await runtime.resume_job(job.id, "again", lift_operator_pause=True)
        assert await self._operator_paused_at(session_factory, job.id) is None

    @pytest.mark.parametrize("state", [JobState.running, JobState.review])
    async def test_answer_does_not_restart_a_job_paused_after_its_hold_check(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
        state: JobState,
    ) -> None:
        """A pause landing between the answer's hold check and the claim must still refuse the restart."""
        job = _make_job(repo=config.repos[0], state=state)
        await _create_db_job(session_factory, job)
        runtime.start_or_enqueue = AsyncMock()  # type: ignore[method-assign]
        resume_orphaned = runtime._resume_orphaned

        async def paused_first(*args: object, **kwargs: object) -> bool:
            await runtime._set_operator_paused(job.id, paused=True)
            return await resume_orphaned(*args, **kwargs)  # type: ignore[arg-type]

        runtime._resume_orphaned = paused_first  # type: ignore[method-assign]

        with pytest.raises(StateConflictError, match="held"):
            await runtime.send_message(job.id, "the answer", resume_tools=False, resume_canceled=False)

        runtime.start_or_enqueue.assert_not_called()
        current = await runtime._get_job(job.id)
        assert current is not None and current.state == state
        assert current.operator_paused_at is not None

    async def test_answer_does_not_restart_a_review_job_that_completed_before_the_claim(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import backend.services.runtime.resume as resume_module
        from backend.persistence.job_repo import JobRepository

        job = _make_job(repo=config.repos[0], state=JobState.review)
        await _create_db_job(session_factory, job)
        runtime.start_or_enqueue = AsyncMock()  # type: ignore[method-assign]

        async def completes_first(_host: object, job_id: str) -> None:
            # The operator completes the job after the answer read it as in review.
            async with session_factory() as session:
                await JobRepository(session).update_state(job_id, JobState.completed, datetime.now(UTC))
                await session.commit()

        monkeypatch.setattr(resume_module, "_await_execution_released", completes_first)

        with pytest.raises(StateConflictError, match="resumable"):
            await runtime.send_message(job.id, "the answer", resume_tools=False, resume_canceled=False)

        runtime.start_or_enqueue.assert_not_called()
        current = await runtime._get_job(job.id)
        assert current is not None and current.state == JobState.completed

    async def test_failed_orphan_resume_keeps_the_operator_pause(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
    ) -> None:
        job = _make_job(repo=config.repos[0], state=JobState.running)
        await _create_db_job(session_factory, job)
        await runtime.pause_job(job.id)
        runtime._resume_orphaned = AsyncMock(side_effect=StateConflictError("refused"))  # type: ignore[method-assign]

        with pytest.raises(StateConflictError):
            await runtime.send_message(job.id, "carry on")
        assert await self._operator_paused_at(session_factory, job.id) is not None

    async def test_orphan_resume_that_gives_up_keeps_the_operator_pause(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A recovery error is reported as not resumed, and the pause must survive it too."""
        import backend.services.runtime.resume as resume_module

        job = _make_job(repo=config.repos[0], state=JobState.running)
        await _create_db_job(session_factory, job)
        await runtime.pause_job(job.id)
        monkeypatch.setattr(resume_module, "recover_active_job", AsyncMock(side_effect=RuntimeError("boom")))

        assert await runtime.send_message(job.id, "carry on") is False
        assert await self._operator_paused_at(session_factory, job.id) is not None

    async def test_failed_orphan_resume_does_not_turn_a_gate_into_a_pause(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
    ) -> None:
        job = _make_job(repo=config.repos[0], state=JobState.running)
        await _create_db_job(session_factory, job)
        runtime._active_gates[job.id] = {"arbiter": "hold"}  # type: ignore[assignment]
        runtime._resume_orphaned = AsyncMock(return_value=False)  # type: ignore[method-assign]

        assert await runtime.send_message(job.id, "carry on") is False
        assert await self._operator_paused_at(session_factory, job.id) is None

    async def test_failed_live_send_keeps_the_operator_pause(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
    ) -> None:
        job = _make_job(repo=config.repos[0], state=JobState.running)
        await _create_db_job(session_factory, job)
        await runtime.pause_job(job.id)
        live = MagicMock()
        live.send_message = AsyncMock(side_effect=RuntimeError("transport closed"))
        runtime._agent_sessions[job.id] = live

        with pytest.raises(RuntimeError):
            await runtime.send_message(job.id, "carry on")
        assert await self._operator_paused_at(session_factory, job.id) is not None
        live.pause_tools.assert_called_once()

    async def test_failed_live_send_does_not_override_a_newer_resume(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
    ) -> None:
        job = _make_job(repo=config.repos[0], state=JobState.running)
        await _create_db_job(session_factory, job)
        await runtime.pause_job(job.id)
        live = MagicMock()

        async def resumed_then_failed(_message: str) -> None:
            # The operator resumes the job while this send is in flight, and then the send fails.
            await runtime._set_operator_paused(job.id, paused=False)
            raise RuntimeError("transport closed")

        live.send_message = AsyncMock(side_effect=resumed_then_failed)
        runtime._agent_sessions[job.id] = live

        with pytest.raises(RuntimeError):
            await runtime.send_message(job.id, "carry on")
        assert await self._operator_paused_at(session_factory, job.id) is None
        live.pause_tools.assert_not_called()

    async def test_failing_a_dequeued_job_spares_one_that_already_left_the_queue(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
    ) -> None:
        job = _make_job(repo=config.repos[0], state=JobState.running)
        await _create_db_job(session_factory, job)

        await runtime._fail_job(job.id, "integration disabled", expected_state=JobState.queued)

        current = await runtime._get_job(job.id)
        assert current is not None and current.state == JobState.running

    async def test_gate_approval_with_a_refused_message_keeps_the_gate(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
    ) -> None:
        job = _make_job(repo=config.repos[0], state=JobState.running)
        await _create_db_job(session_factory, job)
        live = MagicMock()
        live.session_id = None
        runtime._agent_sessions[job.id] = live
        gates = {"arbiter": "hold"}
        runtime._active_gates[job.id] = gates  # type: ignore[assignment]

        with pytest.raises(StateConflictError, match="still starting"):
            await runtime.resolve_sidecar_gate(job.id, "approve", "carry on")
        assert runtime._active_gates[job.id] is gates
        live.resume_tools.assert_not_called()

    async def test_gate_approval_whose_send_fails_holds_the_tools_again(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
    ) -> None:
        job = _make_job(repo=config.repos[0], state=JobState.running)
        await _create_db_job(session_factory, job)
        live = MagicMock()
        live.session_id = "sdk-1"
        live.send_message = AsyncMock(side_effect=RuntimeError("transport closed"))
        runtime._agent_sessions[job.id] = live
        gates = {"arbiter": "hold"}
        runtime._active_gates[job.id] = gates  # type: ignore[assignment]

        with pytest.raises(RuntimeError):
            await runtime.resolve_sidecar_gate(job.id, "approve", "carry on")
        assert runtime._active_gates[job.id] is gates
        live.resume_tools.assert_not_called()

    async def test_gate_approval_with_a_delivered_message_lifts_the_gate(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
    ) -> None:
        job = _make_job(repo=config.repos[0], state=JobState.running)
        await _create_db_job(session_factory, job)
        live = MagicMock()
        live.session_id = "sdk-1"
        live.send_message = AsyncMock()
        runtime._agent_sessions[job.id] = live
        runtime._active_gates[job.id] = {"arbiter": "hold"}  # type: ignore[assignment]

        await runtime.resolve_sidecar_gate(job.id, "approve", "carry on")

        live.send_message.assert_awaited_once_with("carry on")
        assert job.id not in runtime._active_gates
        live.resume_tools.assert_called_once()

    async def test_gate_approval_keeps_a_pause_clicked_while_its_message_is_sent(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
    ) -> None:
        job = _make_job(repo=config.repos[0], state=JobState.running)
        await _create_db_job(session_factory, job)
        live = MagicMock()
        live.session_id = "sdk-1"

        async def paused_meanwhile(message: str) -> None:
            if message == "carry on":
                await runtime.pause_job(job.id)

        live.send_message = AsyncMock(side_effect=paused_meanwhile)
        runtime._agent_sessions[job.id] = live
        runtime._active_gates[job.id] = {"arbiter": "hold"}  # type: ignore[assignment]

        await runtime.resolve_sidecar_gate(job.id, "approve", "carry on")

        assert job.id not in runtime._active_gates
        live.resume_tools.assert_not_called()
        assert await self._operator_paused_at(session_factory, job.id) is not None

    async def test_gate_approval_does_not_release_a_newer_hold_from_another_sidecar(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
    ) -> None:
        job = _make_job(repo=config.repos[0], state=JobState.running)
        await _create_db_job(session_factory, job)
        live = MagicMock()
        live.session_id = "sdk-1"

        async def second_sidecar_holds_meanwhile(message: str) -> None:
            await runtime.handle_sidecar_gate(job.id, "reviewer", "hold", "second look")

        live.send_message = AsyncMock(side_effect=second_sidecar_holds_meanwhile)
        runtime._agent_sessions[job.id] = live
        runtime._active_gates[job.id] = {"arbiter": "hold"}  # type: ignore[assignment]

        await runtime.resolve_sidecar_gate(job.id, "approve", "carry on")

        assert runtime._active_gates[job.id] == {"arbiter": "hold", "reviewer": "second look"}
        live.resume_tools.assert_not_called()

    async def test_explicit_resume_bumps_the_pause_generation_only_after_commit(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
    ) -> None:
        job = _make_job(repo=config.repos[0], state=JobState.review)
        await _create_db_job(session_factory, job)
        await runtime._set_operator_paused(job.id, paused=True)
        before = runtime._pause_generation(job.id)
        clear = runtime._clear_operator_pause_in
        seen: list[int] = []

        async def observing_clear(session: AsyncSession, job_id: str) -> bool:
            cleared = await clear(session, job_id)
            seen.append(runtime._pause_generation(job_id))
            return cleared

        runtime._clear_operator_pause_in = observing_clear  # type: ignore[method-assign]
        runtime.start_or_enqueue = AsyncMock()  # type: ignore[method-assign]

        await runtime.resume_job(job.id, "again", lift_operator_pause=True)

        assert seen == [before]
        assert runtime._pause_generation(job.id) == before + 1
        assert await self._operator_paused_at(session_factory, job.id) is None

    async def test_gate_approval_whose_restart_is_declined_keeps_the_gate(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
    ) -> None:
        job = _make_job(repo=config.repos[0], state=JobState.running)
        await _create_db_job(session_factory, job)
        gates = {"arbiter": "hold"}
        runtime._active_gates[job.id] = gates  # type: ignore[assignment]
        runtime._resume_orphaned = AsyncMock(return_value=False)  # type: ignore[method-assign]

        with pytest.raises(StateConflictError, match="did not accept"):
            await runtime.resolve_sidecar_gate(job.id, "approve", "carry on")
        assert runtime._active_gates[job.id] is gates

    async def test_gate_approval_does_not_restart_an_operator_paused_job(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
    ) -> None:
        job = _make_job(repo=config.repos[0], state=JobState.running)
        await _create_db_job(session_factory, job)
        await runtime.pause_job(job.id)
        gates = {"arbiter": "hold"}
        runtime._active_gates[job.id] = gates  # type: ignore[assignment]
        runtime._resume_orphaned = AsyncMock(return_value=True)  # type: ignore[method-assign]

        with pytest.raises(StateConflictError, match="held"):
            await runtime.resolve_sidecar_gate(job.id, "approve", "carry on")
        assert runtime._active_gates[job.id] is gates
        runtime._resume_orphaned.assert_not_called()
        assert await self._operator_paused_at(session_factory, job.id) is not None

    async def test_message_to_a_session_still_starting_is_refused(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
    ) -> None:
        job = _make_job(repo=config.repos[0], state=JobState.running)
        await _create_db_job(session_factory, job)
        live = MagicMock()
        live.session_id = None
        live.send_message = AsyncMock()
        runtime._agent_sessions[job.id] = live

        with pytest.raises(StateConflictError, match="still starting"):
            await runtime.send_message(job.id, "hello")
        live.send_message.assert_not_called()

    async def test_attempt_admission_refuses_a_paused_job(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
    ) -> None:
        from backend.services.runtime.attempt_bindings import AttemptBindingConflictError

        job = _make_job(repo=config.repos[0], state=JobState.running)
        await _create_db_job(session_factory, job)
        await runtime.pause_job(job.id)

        with pytest.raises(AttemptBindingConflictError, match="paused"):
            await runtime._require_attempt_job(job.id, "attempt-1")

    @pytest.mark.parametrize(
        ("resolution", "recommendation", "notes", "expected"),
        [
            ("approved", "Keep it", None, "Go with your recommendation: Keep it"),
            ("approved", None, None, "Approved as proposed."),
            ("rejected", "Keep it", None, "Do not proceed with your recommendation."),
            ("rejected", None, "Use v2", "Use v2"),
            ("rejected", None, None, "The operator declined to answer."),
        ],
    )
    async def test_question_answer_states_the_verdict(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
        resolution: str,
        recommendation: str | None,
        notes: str | None,
        expected: str,
    ) -> None:
        from backend.models.domain import Decision, DecisionKind, DecisionResolution

        job = _make_job(repo=config.repos[0], state=JobState.running)
        await _create_db_job(session_factory, job)
        runtime.send_operator_message = AsyncMock(return_value=True)  # type: ignore[method-assign]
        decision = Decision(
            id="q-1",
            job_id=job.id,
            description="Keep the legacy endpoint?",
            proposed_action=None,
            requested_at=datetime.now(UTC),
            kind=DecisionKind.question,
            recommendation=recommendation,
            resolution=DecisionResolution(resolution),
            notes=notes,
        )

        assert await runtime.deliver_question_answer(decision) is None
        sent = runtime.send_operator_message.await_args.args[1]
        assert expected in sent
        if expected != "Go with your recommendation: Keep it":
            assert "Go with your recommendation" not in sent

    async def test_question_answer_does_not_revive_a_finished_session(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
    ) -> None:
        from backend.models.domain import Decision, DecisionKind, DecisionResolution

        job = _make_job(repo=config.repos[0], state=JobState.canceled)
        await _create_db_job(session_factory, job)
        runtime.send_operator_message = AsyncMock(return_value=True)  # type: ignore[method-assign]
        decision = Decision(
            id="q-1",
            job_id=job.id,
            description="Keep the legacy endpoint?",
            proposed_action=None,
            requested_at=datetime.now(UTC),
            kind=DecisionKind.question,
            resolution=DecisionResolution.approved,
        )

        message = await runtime.deliver_question_answer(decision)
        assert message is not None and "session was canceled" in message
        runtime.send_operator_message.assert_not_called()


class TestResumeFallback:
    async def test_conflict_resume_auto_merges_back_after_agent_success(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        event_bus: EventBus,
        config: CPLConfig,
    ) -> None:
        merge_service = AsyncMock()

        async def _resolve_job(*args: object, **kwargs: object):
            from types import SimpleNamespace

            from backend.persistence.job_repo import JobRepository

            async with session_factory() as session:
                repo = JobRepository(session)
                await repo.update_merge_status("job-1", Resolution.merged)
                await session.commit()

            return SimpleNamespace(status="merged", pr_url=None, conflict_files=None, error=None)

        merge_service.resolve_job.side_effect = _resolve_job

        runtime = _make_runtime(
            session_factory=session_factory,
            event_bus=event_bus,
            adapter_registry=FakeAdapterRegistry(FakeAgentAdapter(delay=0.0)),
            config=config,
            merge_service=merge_service,
        )

        published: list[SessionEvent] = []

        async def _collect(event: SessionEvent) -> None:
            published.append(event)

        event_bus.subscribe(_collect)

        job = _make_job(repo=config.repos[0], state=JobState.review)
        job.branch = "cpl/job-1"
        job.completed_at = datetime.now(UTC)
        job.resolution = Resolution.conflict
        job.merge_status = Resolution.conflict
        await _create_db_job(session_factory, job)

        resumed = await runtime.resume_job(job.id, "resolve the merge conflict")
        assert resumed.state == JobState.running

        await _wait_until(
            lambda: any(e.kind == EventKind.job_completed for e in published),
            msg="job_completed event not published",
        )

        merge_service.resolve_job.assert_awaited_once()

        async with session_factory() as session:
            from backend.persistence.job_repo import JobRepository

            repo = JobRepository(session)
            row = await repo.get(job.id)
            assert row is not None
            assert row.state == JobState.completed
            assert row.resolution == Resolution.merged
            assert row.merge_status == Resolution.merged

        completed_events = [event for event in published if event.kind == EventKind.job_completed]
        assert completed_events
        assert completed_events[-1].payload["resolution"] == Resolution.merged
        assert completed_events[-1].payload["merge_status"] == Resolution.merged

        await runtime.shutdown()

    async def test_resume_restores_terminal_state_when_startup_fails(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        event_bus: EventBus,
        config: CPLConfig,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from backend.persistence.execution_admission_repo import ExecutionAdmissionRepository
        from backend.persistence.job_repo import JobRepository

        runtime = _make_runtime(
            session_factory=session_factory,
            event_bus=event_bus,
            adapter_registry=FakeAdapterRegistry(FakeAgentAdapter()),
            config=config,
        )

        published: list[SessionEvent] = []

        async def _collect(event: SessionEvent) -> None:
            published.append(event)

        event_bus.subscribe(_collect)

        job = _make_job(repo=config.repos[0], state=JobState.review)
        job.completed_at = datetime.now(UTC)
        job.session_count = 4
        job.resolution = Resolution.unresolved
        await _create_db_job(session_factory, job)
        async with session_factory() as session:
            initial = await JobRepository(session).declare_initial_admission(job.id)
            await session.commit()

        async def _boom(*args: object, **kwargs: object) -> None:
            async with session_factory() as session:
                current = await ExecutionAdmissionRepository(session).current(job.id)
                assert current is not None and current.id != initial.id
                assert current.previous_admission_id == initial.id
            raise RuntimeError("startup failed")

        monkeypatch.setattr(runtime, "start_or_enqueue", _boom)

        with pytest.raises(RuntimeError, match="startup failed"):
            await runtime.resume_job(job.id, "continue")

        async with session_factory() as session:
            from backend.persistence.job_repo import JobRepository

            repo = JobRepository(session)
            row = await repo.get(job.id)
            assert row is not None
            assert row.state == JobState.review
            assert row.session_count == 4
            assert row.resolution == Resolution.unresolved
            assert row.completed_at is not None
            assert await ExecutionAdmissionRepository(session).current(job.id) == initial

        assert [event.kind for event in published] == []

        await runtime.shutdown()

    async def test_resume_uses_default_instruction_when_none_is_provided(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        event_bus: EventBus,
        config: CPLConfig,
    ) -> None:
        adapter = ResumeFallbackAdapter()
        runtime = _make_runtime(
            session_factory=session_factory,
            event_bus=event_bus,
            adapter_registry=FakeAdapterRegistry(adapter),
            config=config,
        )

        job = _make_job(repo=config.repos[0], state=JobState.failed)
        job.prompt = "Fix session pool scaling for naming service"
        job.session_count = 2
        job.sdk_session_id = "stale-sdk-session"
        job.completed_at = datetime.now(UTC)
        await _create_db_job(session_factory, job)

        await runtime.resume_job(job.id, None)
        await _wait_until(lambda: len(adapter.configs) >= 2, msg="adapter did not receive 2 configs")

        assert len(adapter.configs) == 2
        assert adapter.configs[0].prompt == "Continue the current task from where you left off and finish it."
        assert "Continue the current task from where you left off and finish it." in adapter.configs[1].prompt

        await runtime.shutdown()

    async def test_resume_rejects_when_missing_worktree_cannot_be_restored(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        event_bus: EventBus,
        config: CPLConfig,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from pathlib import Path

        from backend.services.git.git_service import GitError, GitService

        runtime = _make_runtime(
            session_factory=session_factory,
            event_bus=event_bus,
            adapter_registry=FakeAdapterRegistry(FakeAgentAdapter()),
            config=config,
        )

        job = _make_job(repo=config.repos[0], state=JobState.failed)
        job.completed_at = datetime.now(UTC)
        job.worktree_path = str(Path(config.repos[0]) / ".codeplane-worktrees" / job.id)
        job.branch = "cpl/job-1"
        await _create_db_job(session_factory, job)

        async def _fail_reattach(self: GitService, repo_path: str, job_id: str, branch: str) -> str:
            raise GitError("branch no longer exists", stderr="fatal: invalid reference")

        monkeypatch.setattr(GitService, "reattach_worktree", _fail_reattach)

        with pytest.raises(StateConflictError, match="worktree could not be restored"):
            await runtime.resume_job(job.id, "continue")

        async with session_factory() as session:
            from backend.persistence.job_repo import JobRepository

            repo = JobRepository(session)
            row = await repo.get(job.id)
            assert row is not None
            assert row.state == JobState.failed
            assert row.session_count == job.session_count

        await runtime.shutdown()

    async def test_resume_falls_back_to_handoff_when_native_resume_errors_immediately(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        event_bus: EventBus,
        config: CPLConfig,
    ) -> None:
        from backend.persistence.event_repo import EventRepository

        adapter = ResumeFallbackAdapter()
        runtime = _make_runtime(
            session_factory=session_factory,
            event_bus=event_bus,
            adapter_registry=FakeAdapterRegistry(adapter),
            config=config,
        )

        job = _make_job(repo=config.repos[0], state=JobState.failed)
        job.prompt = "Fix session pool scaling for naming service"
        job.session_count = 7
        job.sdk_session_id = "stale-sdk-session"
        job.completed_at = datetime.now(UTC)
        await _create_db_job(session_factory, job)

        resumed = await runtime.resume_job(job.id, "continue")
        assert resumed.state == JobState.running

        await _wait_until(lambda: len(adapter.configs) >= 2, msg="adapter did not receive 2 configs")

        assert len(adapter.configs) == 2
        assert adapter.configs[0].resume_sdk_session_id == "stale-sdk-session"
        assert adapter.configs[0].prompt == "continue"
        assert adapter.configs[1].resume_sdk_session_id is None
        assert "[RESUMED SESSION" in adapter.configs[1].prompt
        assert "Fix session pool scaling for naming service" in adapter.configs[1].prompt
        assert "continue" in adapter.configs[1].prompt

        async def _check_review() -> bool:
            async with session_factory() as session:
                from backend.persistence.job_repo import JobRepository

                repo = JobRepository(session)
                row = await repo.get(job.id)
                return row is not None and row.state == JobState.review

        await _wait_until(_check_review, msg="job state not review in DB")

        async def _check_sdk_session_id() -> bool:
            async with session_factory() as session:
                from backend.persistence.job_repo import JobRepository

                repo = JobRepository(session)
                row = await repo.get(job.id)
                return row is not None and row.sdk_session_id == "resume-2"

        await _wait_until(_check_sdk_session_id, msg="sdk_session_id not set to resume-2")

        async with session_factory() as session:
            from backend.persistence.job_repo import JobRepository

            repo = JobRepository(session)
            row = await repo.get(job.id)
            assert row is not None
            assert row.sdk_session_id == "resume-2"
            declarations = [
                item.event
                for item in await EventRepository(session).list_after(0, job_id=job.id)
                if item.event.kind == "execution.admission.declared"
            ]
            assert len(declarations) == 1, "Native fallback must retain the accepted admission"

        await runtime.shutdown()

    async def test_resume_does_not_fallback_after_progress_has_started(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        event_bus: EventBus,
        config: CPLConfig,
    ) -> None:
        adapter = ResumeFallbackAdapter(first_attempt_progress=True)
        runtime = _make_runtime(
            session_factory=session_factory,
            event_bus=event_bus,
            adapter_registry=FakeAdapterRegistry(adapter),
            config=config,
        )

        job = _make_job(repo=config.repos[0], state=JobState.failed)
        job.session_count = 3
        job.sdk_session_id = "resume-me"
        job.completed_at = datetime.now(UTC)
        await _create_db_job(session_factory, job)

        await runtime.resume_job(job.id, "resume")
        await _wait_until(lambda: len(adapter.configs) >= 1, msg="adapter did not receive config")
        await _wait_until(lambda: runtime.running_count == 0, msg="job did not finish")

        assert len(adapter.configs) == 1

        async with session_factory() as session:
            from backend.persistence.job_repo import JobRepository

            repo = JobRepository(session)
            row = await repo.get(job.id)
            assert row is not None
            assert row.state == JobState.failed

        await runtime.shutdown()

    async def test_resume_allows_resolved_merged_job(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        event_bus: EventBus,
        config: CPLConfig,
    ) -> None:
        """Resolved/merged jobs can still be resumed when the worktree exists."""
        runtime = _make_runtime(
            session_factory=session_factory,
            event_bus=event_bus,
            adapter_registry=FakeAdapterRegistry(FakeAgentAdapter()),
            config=config,
        )

        job = _make_job(repo=config.repos[0], state=JobState.completed)
        job.completed_at = datetime.now(UTC)
        job.resolution = Resolution.merged
        await _create_db_job(session_factory, job)

        # Resume should succeed — the backend no longer blocks on resolution
        result = await runtime.resume_job(job.id, "keep going")
        assert result.state == JobState.running

        await runtime.shutdown()

    async def test_resume_allows_archived_job(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        event_bus: EventBus,
        config: CPLConfig,
    ) -> None:
        """Archived jobs can still be resumed when the worktree exists."""
        runtime = _make_runtime(
            session_factory=session_factory,
            event_bus=event_bus,
            adapter_registry=FakeAdapterRegistry(FakeAgentAdapter()),
            config=config,
        )

        job = _make_job(repo=config.repos[0], state=JobState.failed)
        job.completed_at = datetime.now(UTC)
        job.archived_at = datetime.now(UTC)
        await _create_db_job(session_factory, job)

        # Resume should succeed — the backend no longer blocks on archived_at
        result = await runtime.resume_job(job.id, "try again")
        assert result.state == JobState.running

        await runtime.shutdown()

    async def test_resume_rejects_coordinator_superseded_by_active_orchestrator(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        event_bus: EventBus,
        config: CPLConfig,
    ) -> None:
        """A failed orchestrator cannot be resumed once its project has a newer active one."""
        from sqlalchemy import update

        from backend.models.db import JobRow

        runtime = _make_runtime(
            session_factory=session_factory,
            event_bus=event_bus,
            adapter_registry=FakeAdapterRegistry(FakeAgentAdapter()),
            config=config,
        )

        old = _make_job(job_id="orch-old", repo=config.repos[0], state=JobState.failed)
        old.completed_at = datetime.now(UTC)
        await _create_db_job(session_factory, old)
        await _create_db_job(
            session_factory, _make_job(job_id="orch-new", repo=config.repos[0], state=JobState.running)
        )
        async with session_factory() as session:
            await session.execute(
                update(JobRow).where(JobRow.id.in_(["orch-old", "orch-new"])).values(role="coordinator")
            )
            await session.commit()

        with pytest.raises(StateConflictError, match="active orchestrator"):
            await runtime.resume_job(old.id, "continue")

        await runtime.shutdown()


# ---------------------------------------------------------------------------
# RuntimeService — recovery on startup
# ---------------------------------------------------------------------------


class TestRecovery:
    async def test_recover_restarts_orphaned_running_jobs(
        self,
        runtime: RuntimeService,
        event_bus: EventBus,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
    ) -> None:
        from backend.persistence.job_repo import JobRepository

        published: list[SessionEvent] = []

        async def _collect(e: SessionEvent) -> None:
            published.append(e)

        event_bus.subscribe(_collect)

        job = _make_job(repo=config.repos[0], state=JobState.running)
        await _create_db_job(session_factory, job)
        async with session_factory() as session:
            initial = await JobRepository(session).declare_initial_admission(job.id)
            await session.commit()

        await runtime.recover_on_startup()
        await _wait_until(
            lambda: any(e.kind == EventKind.job_review for e in published),
            msg="job_review event not published after recovery",
        )

        async with session_factory() as session:
            from backend.persistence.execution_admission_repo import ExecutionAdmissionRepository
            from backend.persistence.job_repo import JobRepository

            repo = JobRepository(session)
            row = await repo.get(job.id)
            assert row is not None
            assert row.state == JobState.review
            assert await ExecutionAdmissionRepository(session).current(job.id) == initial

        resumed_events = [e for e in published if e.kind == EventKind.session_resumed]
        assert len(resumed_events) == 1
        assert resumed_events[0].payload["reason"] == "server_restart"

    async def test_recover_leaves_manual_recovery_profile_jobs_for_the_user(
        self,
        runtime: RuntimeService,
        event_bus: EventBus,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
    ) -> None:
        from dataclasses import replace

        from backend.models.schemas.profiles import ExecutionProfileSpec
        from backend.persistence.execution_profile_repo import ExecutionProfileRepository
        from backend.persistence.job_repo import JobRepository
        from backend.services.profiles.profile_service import ExecutionProfileService

        published: list[SessionEvent] = []

        async def _collect(e: SessionEvent) -> None:
            published.append(e)

        event_bus.subscribe(_collect)
        async with session_factory() as session:
            profile = await ExecutionProfileService(ExecutionProfileRepository(session), config).create(
                "Hands-on", ExecutionProfileSpec(recovery="manual")
            )
            await session.commit()
        job = replace(
            _make_job(repo=config.repos[0], state=JobState.running),
            profile_id=profile.id,
            profile_revision_id=profile.latest_revision_id,
        )
        await _create_db_job(session_factory, job)

        await runtime.recover_on_startup()

        async with session_factory() as session:
            row = await JobRepository(session).get(job.id)
        assert row is not None
        assert row.state == JobState.failed
        assert "recovers manually" in (row.failure_reason or "")
        assert not [e for e in published if e.kind == EventKind.session_resumed]

    async def test_recover_fails_only_the_job_whose_pinned_profile_is_unreadable(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from dataclasses import replace

        from backend.models.schemas.profiles import ExecutionProfileSpec
        from backend.persistence.execution_profile_repo import ExecutionProfileRepository
        from backend.persistence.job_repo import JobRepository
        from backend.services.profiles.profile_service import ExecutionProfileService

        async with session_factory() as session:
            profile = await ExecutionProfileService(ExecutionProfileRepository(session), config).create(
                "Drifted", ExecutionProfileSpec()
            )
            await session.commit()

        async def drifted(self, revision_id):
            return ExecutionProfileSpec.model_validate_json('{"recovery": 5}')

        monkeypatch.setattr(ExecutionProfileService, "pinned", drifted)
        pinned = replace(
            _make_job(job_id="pinned", repo=config.repos[0], state=JobState.running),
            profile_id=profile.id,
            profile_revision_id=profile.latest_revision_id,
        )
        plain = _make_job(job_id="plain", repo=config.repos[0], state=JobState.running)
        await _create_db_job(session_factory, pinned)
        await _create_db_job(session_factory, plain)

        await runtime.recover_on_startup()

        async with session_factory() as session:
            repo = JobRepository(session)
            failed, recovered = await repo.get("pinned"), await repo.get("plain")
        assert failed is not None and failed.state == JobState.failed
        assert f"{profile.latest_revision_id} can no longer be read" in (failed.failure_reason or "")
        assert recovered is not None and recovered.state != JobState.failed

    async def test_recover_failure_records_an_interruption_reason_instead_of_the_exception(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from backend.models.domain import RESTART_INTERRUPTION_REASONS, RESTART_RECOVERY_FAILED_REASON
        from backend.persistence.job_repo import JobRepository

        async def unavailable(job_id: str) -> None:
            raise StateConflictError("Pinned implementation is unavailable or changed")

        monkeypatch.setattr(runtime, "_recover_active_job", unavailable)
        job = _make_job(repo=config.repos[0], state=JobState.running)
        await _create_db_job(session_factory, job)

        await runtime.recover_on_startup()

        async with session_factory() as session:
            row = await JobRepository(session).get(job.id)
        assert row is not None and row.state == JobState.failed
        assert row.failure_reason == RESTART_RECOVERY_FAILED_REASON
        assert row.failure_reason in RESTART_INTERRUPTION_REASONS

    async def test_recover_retries_jobs_an_earlier_startup_could_not_continue(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from backend.models.domain import (
            RESTART_MANUAL_RECOVERY_REASON,
            RESTART_PLAN_APPROVAL_LOST_REASON,
            RESTART_RECOVERY_FAILED_REASON,
        )

        resumed: list[tuple[str, str | None]] = []

        async def record(job_id: str, instruction: str | None = None) -> None:
            resumed.append((job_id, instruction))
            if job_id == "broken":
                raise StateConflictError("still unavailable")

        monkeypatch.setattr(runtime, "resume_job", record)
        jobs = {
            "stranded": RESTART_RECOVERY_FAILED_REASON,
            "broken": RESTART_RECOVERY_FAILED_REASON,
            "plan-lost": RESTART_PLAN_APPROVAL_LOST_REASON,
            "manual": RESTART_MANUAL_RECOVERY_REASON,
            "work-failed": "Tests failed",
        }
        for job_id, reason in jobs.items():
            job = _make_job(job_id=job_id, repo=config.repos[0], state=JobState.failed)
            job.failure_reason = reason
            await _create_db_job(session_factory, job)
        archived = _make_job(job_id="archived", repo=config.repos[0], state=JobState.failed)
        archived.failure_reason = RESTART_RECOVERY_FAILED_REASON
        archived.archived_at = datetime.now(UTC)
        await _create_db_job(session_factory, archived)

        await runtime.recover_on_startup()

        assert sorted(job_id for job_id, _ in resumed) == ["broken", "stranded"]
        assert all(instruction and "server restarted" in instruction for _, instruction in resumed)

    async def test_recover_commits_running_state_before_publishing_resume_event(
        self,
        runtime: RuntimeService,
        event_bus: EventBus,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
    ) -> None:
        observed_states: list[str] = []

        async def _assert_running_state_visible(event: SessionEvent) -> None:
            if event.kind != EventKind.session_resumed:
                return
            async with session_factory() as session:
                from backend.persistence.job_repo import JobRepository

                repo = JobRepository(session)
                row = await repo.get("job-1")
                assert row is not None
                observed_states.append(row.state)

        event_bus.subscribe(_assert_running_state_visible)

        job = _make_job(job_id="job-1", repo=config.repos[0], state=JobState.running)
        await _create_db_job(session_factory, job)

        await runtime.recover_on_startup()

        assert observed_states == [JobState.running]

    async def test_recover_restarts_queued_jobs(
        self, runtime: RuntimeService, session_factory: async_sessionmaker[AsyncSession], config: CPLConfig
    ) -> None:
        job = _make_job(repo=config.repos[0], state=JobState.queued)
        await _create_db_job(session_factory, job)

        await runtime.recover_on_startup()
        await _wait_until(lambda: runtime.running_count == 0, msg="recovered job did not finish")

        # The queued job should have been started and completed (fast adapter)
        async with session_factory() as session:
            from backend.persistence.job_repo import JobRepository

            repo = JobRepository(session)
            row = await repo.get(job.id)
            assert row is not None
            assert row.state == JobState.review

    async def test_recover_fails_only_the_queued_job_that_cannot_start(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from backend.models.domain import StateConflictError
        from backend.persistence.job_repo import JobRepository
        from backend.services.runtime import service as runtime_module

        broken = _make_job(job_id="broken", repo=config.repos[0], state=JobState.queued)
        healthy = _make_job(job_id="healthy", repo=config.repos[0], state=JobState.queued)
        await _create_db_job(session_factory, broken)
        await _create_db_job(session_factory, healthy)
        original = runtime_module.build_session_config

        def build_session_config(job: Job, *args: object, **kwargs: object) -> object:
            if job.id == "broken":
                raise StateConflictError("Recipe execution requires the Job's existing prepared worktree.")
            return original(job, *args, **kwargs)

        monkeypatch.setattr(runtime_module, "build_session_config", build_session_config)

        await runtime.recover_on_startup()
        await _wait_until(lambda: runtime.running_count == 0, msg="healthy job did not finish")

        async with session_factory() as session:
            repo = JobRepository(session)
            broken_row = await repo.get("broken")
            healthy_row = await repo.get("healthy")
        assert broken_row is not None and broken_row.state == JobState.failed
        assert "prepared worktree" in (broken_row.failure_reason or "")
        assert healthy_row is not None and healthy_row.state == JobState.review

    async def test_recover_fails_a_queued_job_whose_integration_is_disabled(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from backend.persistence.job_repo import JobRepository
        from backend.services.adapters.integration_policy import IntegrationPolicy

        await _create_db_job(session_factory, _make_job(job_id="job-1", repo=config.repos[0], state=JobState.queued))

        def refuse(self: IntegrationPolicy, sdk: str) -> None:
            raise IntegrationDisabledError("The copilot integration is disabled")

        monkeypatch.setattr(IntegrationPolicy, "require_enabled", refuse)

        await runtime.recover_on_startup()

        async with session_factory() as session:
            row = await JobRepository(session).get("job-1")
        assert row is not None and row.state == JobState.failed
        assert row.failure_reason == "The copilot integration is disabled"


# ---------------------------------------------------------------------------
# RuntimeService — shutdown
# ---------------------------------------------------------------------------


class TestShutdown:
    async def test_shutdown_cancels_all_tasks(
        self, runtime: RuntimeService, session_factory: async_sessionmaker[AsyncSession], config: CPLConfig
    ) -> None:
        slow_adapter = FakeAgentAdapter(delay=10.0)
        runtime._adapter_registry._fake = slow_adapter

        job = _make_job(repo=config.repos[0])
        await _create_db_job(session_factory, job)

        await runtime.start_or_enqueue(job)
        await _wait_until(lambda: runtime.running_count == 1, msg="job did not start")
        await asyncio.sleep(0.2)  # let task progress past setup

        await runtime.shutdown()
        # After shutdown, tasks should be cleaned up
        assert runtime.running_count == 0


# ---------------------------------------------------------------------------
# FakeAgentAdapter
# ---------------------------------------------------------------------------


class TestFakeAgentAdapter:
    async def test_create_session_returns_fake_id(self) -> None:
        adapter = FakeAgentAdapter()
        config = SessionConfig(workspace_path="/tmp", prompt="test")
        session_id = await adapter.create_session(config)
        assert session_id.startswith("fake-")

    async def test_stream_events_produces_scripted_events(self) -> None:
        adapter = FakeAgentAdapter(delay=0.0)
        config = SessionConfig(workspace_path="/tmp", prompt="test")
        session_id = await adapter.create_session(config)

        events = []
        async for event in adapter.stream_events(session_id):
            events.append(event)

        assert len(events) == 4
        assert events[0].kind == EventKind.log_line_emitted
        assert events[1].kind == EventKind.message_assistant
        assert events[2].kind == EventKind.file_edited
        assert events[3].kind == EventKind.message_assistant

    async def test_abort_stops_stream(self) -> None:
        adapter = FakeAgentAdapter(delay=0.1)
        config = SessionConfig(workspace_path="/tmp", prompt="test")
        session_id = await adapter.create_session(config)

        await adapter.abort_session(session_id)

        events = []
        async for event in adapter.stream_events(session_id):
            events.append(event)

        # Aborted session returns immediately, yields no events
        assert len(events) == 0

    async def test_send_message_noop(self) -> None:
        adapter = FakeAgentAdapter()
        # Should not raise
        await adapter.send_message("fake-123", "hello")


# ---------------------------------------------------------------------------
# _AgentSession
# ---------------------------------------------------------------------------


class TestAgentSession:
    async def test_execute_yields_events(self) -> None:
        adapter = FakeAgentAdapter(delay=0.0)
        session = AgentSession()
        config = SessionConfig(workspace_path="/tmp", prompt="test")

        events = []
        async for event in session.execute(config, adapter):
            events.append(event)

        assert len(events) == 4
        assert events[-1].kind == EventKind.message_assistant

    async def test_send_message_after_execute(self) -> None:
        adapter = FakeAgentAdapter(delay=0.0)
        session = AgentSession()
        config = SessionConfig(workspace_path="/tmp", prompt="test")

        # Must run execute first so session_id is set
        async for _ in session.execute(config, adapter):
            pass

        # Should not raise
        await session.send_message("test message")

    async def test_abort(self) -> None:
        adapter = FakeAgentAdapter(delay=0.0)
        session = AgentSession()
        config = SessionConfig(workspace_path="/tmp", prompt="test")

        async for _ in session.execute(config, adapter):
            break  # start but don't finish

        await session.abort()

    async def test_pause_and_resume_tools(self) -> None:
        adapter = FakeAgentAdapter(delay=0.0)
        session = AgentSession()
        config = SessionConfig(workspace_path="/tmp", prompt="test")

        async for _ in session.execute(config, adapter):
            pass

        session.pause_tools()
        assert session.session_id in adapter._paused

        session.resume_tools()
        assert session.session_id not in adapter._paused


# ---------------------------------------------------------------------------
# MCP Server Discovery
# ---------------------------------------------------------------------------


class TestMCPDiscovery:
    def test_empty_when_no_files_exist(self, config: CPLConfig) -> None:
        result = discover_mcp_servers("/nonexistent/repo", config)
        assert result == {}

    def test_reads_vscode_mcp_json(self, tmp_path: Path, config: CPLConfig) -> None:
        mcp_dir = tmp_path / ".vscode"
        mcp_dir.mkdir()
        mcp_json = {
            "servers": {
                "myserver": {
                    "command": "npx",
                    "args": ["-y", "@myserver/mcp"],
                    "env": {"TOKEN": "abc"},
                }
            }
        }
        (mcp_dir / "mcp.json").write_text(json.dumps(mcp_json))

        result = discover_mcp_servers(str(tmp_path), config)
        assert "myserver" in result
        assert result["myserver"].command == "npx"
        assert result["myserver"].args == ["-y", "@myserver/mcp"]
        assert result["myserver"].env == {"TOKEN": "abc"}

    def test_codeplane_yml_disables_servers(self, tmp_path: Path, config: CPLConfig) -> None:
        # Add a server via .vscode/mcp.json
        mcp_dir = tmp_path / ".vscode"
        mcp_dir.mkdir()
        mcp_json = {
            "servers": {
                "keep": {"command": "keep-cmd", "args": []},
                "remove": {"command": "remove-cmd", "args": []},
            }
        }
        (mcp_dir / "mcp.json").write_text(json.dumps(mcp_json))

        # Disable 'remove' via .codeplane.yml
        codeplane_yml = {"tools": {"mcp": {"disabled": ["remove"]}}}
        (tmp_path / ".codeplane.yml").write_text(yaml.dump(codeplane_yml))

        result = discover_mcp_servers(str(tmp_path), config)
        assert "keep" in result
        assert "remove" not in result

    def test_malformed_mcp_json_handled(self, tmp_path: Path, config: CPLConfig) -> None:
        mcp_dir = tmp_path / ".vscode"
        mcp_dir.mkdir()
        (mcp_dir / "mcp.json").write_text("{invalid json")

        # Should not raise
        result = discover_mcp_servers(str(tmp_path), config)
        assert result == {}


# ---------------------------------------------------------------------------
# Protected paths resolution
# ---------------------------------------------------------------------------


class TestProtectedPaths:
    def test_no_codeplane_yml(self) -> None:
        result = resolve_protected_paths("/nonexistent")
        assert result == []

    def test_reads_protected_paths(self, tmp_path: Path) -> None:
        codeplane_yml = {"protected_paths": ["src/config.py", "secrets/"]}
        (tmp_path / ".codeplane.yml").write_text(yaml.dump(codeplane_yml))

        result = resolve_protected_paths(str(tmp_path))
        assert result == ["src/config.py", "secrets/"]

    def test_malformed_yaml_returns_empty(self, tmp_path: Path) -> None:
        (tmp_path / ".codeplane.yml").write_text(":::invalid:::")
        result = resolve_protected_paths(str(tmp_path))
        assert result == []


# ---------------------------------------------------------------------------
# Session config builder
# ---------------------------------------------------------------------------


class TestBuildSessionConfig:
    def test_uses_worktree_path_when_set(self, config: CPLConfig) -> None:
        job = _make_job()
        job.worktree_path = "/some/worktree"
        result = build_session_config(job, config)
        assert result.workspace_path == "/some/worktree"
        assert result.prompt == job.prompt

    def test_falls_back_to_repo(self, config: CPLConfig) -> None:
        job = _make_job()
        job.worktree_path = None
        result = build_session_config(job, config)
        assert result.workspace_path == job.repo


# ---------------------------------------------------------------------------
# _make_event_id
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Concurrency guards
# ---------------------------------------------------------------------------


class TestConcurrencyGuards:
    async def test_managed_cleanup_continues_when_artifact_finalization_raises(
        self,
        runtime: RuntimeService,
    ) -> None:
        job_id = "job-finalizer-failure"
        task = asyncio.current_task()
        assert task is not None
        runtime._tasks[job_id] = task
        runtime._last_activity[job_id] = 1.0
        runtime._ensure_terminal_state = AsyncMock()  # type: ignore[method-assign]
        runtime._artifact_finalizer.finalize = AsyncMock(side_effect=RuntimeError("database unavailable"))
        runtime._dequeue_next = AsyncMock()  # type: ignore[method-assign]

        await runtime._cleanup_job_state(job_id)

        runtime._artifact_finalizer.finalize.assert_awaited_once_with(job_id)
        runtime._dequeue_next.assert_awaited_once_with()
        assert job_id not in runtime._tasks
        assert job_id not in runtime._last_activity

    async def test_external_cleanup_continues_when_artifact_finalization_raises(
        self,
        runtime: RuntimeService,
    ) -> None:
        job_id = "external-finalizer-failure"
        runtime._last_activity[job_id] = 1.0
        runtime._active_tool[job_id] = ("powershell", "now", "{}")
        runtime._artifact_finalizer.finalize = AsyncMock(side_effect=RuntimeError("event bus unavailable"))
        runtime._finalize_naming = AsyncMock()  # type: ignore[method-assign]

        await runtime.finalize_external_session(job_id)

        runtime._artifact_finalizer.finalize.assert_awaited_once_with(job_id)
        runtime._finalize_naming.assert_awaited_once_with(job_id)
        assert job_id not in runtime._last_activity
        assert job_id not in runtime._active_tool

    async def test_double_start_guard(
        self, runtime: RuntimeService, session_factory: async_sessionmaker[AsyncSession], config: CPLConfig
    ) -> None:
        """_start_job should no-op if a task for the job already exists."""
        slow_adapter = FakeAgentAdapter(delay=0.3)
        runtime._adapter_registry._fake = slow_adapter

        job = _make_job(repo=config.repos[0])
        await _create_db_job(session_factory, job)

        await runtime.start_or_enqueue(job)
        await asyncio.sleep(0.1)
        assert runtime.running_count == 1

        # Attempt to start the same job again (simulating a race)
        await runtime._start_job(job)
        # Should still have only one running task
        assert runtime.running_count == 1

    async def test_dequeue_respects_capacity(
        self, runtime: RuntimeService, session_factory: async_sessionmaker[AsyncSession], config: CPLConfig
    ) -> None:
        """_dequeue_next under the lock should not exceed max_concurrent."""
        slow_adapter = FakeAgentAdapter(delay=0.3)
        runtime._adapter_registry._fake = slow_adapter

        # Create 3 queued jobs
        for i in range(3):
            job = _make_job(job_id=f"job-{i}", repo=config.repos[0])
            await _create_db_job(session_factory, job)
            await runtime.start_or_enqueue(job)

        await asyncio.sleep(0.1)
        # 2 running, 1 queued
        assert runtime.running_count == 2

        # Multiple concurrent dequeue calls should not exceed capacity
        await asyncio.gather(
            runtime._dequeue_next(),
            runtime._dequeue_next(),
        )
        # Still at capacity
        assert runtime.running_count <= runtime.max_concurrent

    async def test_cancel_already_canceled_is_idempotent(
        self, runtime: RuntimeService, session_factory: async_sessionmaker[AsyncSession], config: CPLConfig
    ) -> None:
        """CancelledError handler should not fail if job is already canceled."""
        slow_adapter = FakeAgentAdapter(delay=0.3)
        runtime._adapter_registry._fake = slow_adapter

        job = _make_job(repo=config.repos[0])
        await _create_db_job(session_factory, job)

        await runtime.start_or_enqueue(job)
        await _wait_until(lambda: runtime.running_count == 1, msg="job did not start")
        await asyncio.sleep(0.2)  # let task progress past setup

        # Transition to canceled via DB directly (simulating route handler)
        async with session_factory() as session:
            svc = runtime._make_job_service(session)
            await svc.transition_state(job.id, JobState.canceled)
            await session.commit()

        # Now cancel via runtime — the CancelledError handler should see
        # that the job is already canceled and skip the transition
        await runtime.cancel(job.id)
        await _wait_until(lambda: runtime.running_count == 0, msg="job did not stop after cancel")

        # Should complete without errors
        assert runtime.running_count == 0

    async def test_unrequested_task_cancel_preserves_job_for_recovery(
        self, runtime: RuntimeService, session_factory: async_sessionmaker[AsyncSession], config: CPLConfig
    ) -> None:
        """A job task cancelled by loop teardown, not cancel(), must stay resumable."""
        runtime._adapter_registry._fake = FakeAgentAdapter(delay=0.3)
        job = _make_job(repo=config.repos[0])
        await _create_db_job(session_factory, job)

        await runtime.start_or_enqueue(job)
        await _wait_until(lambda: runtime.running_count == 1, msg="job did not start")
        await asyncio.sleep(0.2)

        runtime._tasks[job.id].cancel()
        await _wait_until(lambda: runtime.running_count == 0, msg="job task did not stop")

        refreshed = await runtime._get_job(job.id)
        assert refreshed is not None
        assert refreshed.state == JobState.running
        assert job.id not in runtime._interrupted_jobs

    async def test_operator_cancel_still_ends_job_canceled(
        self, runtime: RuntimeService, session_factory: async_sessionmaker[AsyncSession], config: CPLConfig
    ) -> None:
        runtime._adapter_registry._fake = FakeAgentAdapter(delay=0.3)
        job = _make_job(repo=config.repos[0])
        await _create_db_job(session_factory, job)

        await runtime.start_or_enqueue(job)
        await _wait_until(lambda: runtime.running_count == 1, msg="job did not start")
        await asyncio.sleep(0.2)

        await runtime.cancel(job.id)
        await _wait_until(lambda: runtime.running_count == 0, msg="job task did not stop")

        refreshed = await runtime._get_job(job.id)
        assert refreshed is not None
        assert refreshed.state == JobState.canceled
        assert job.id not in runtime._operator_cancels


class TestRecoveryCapacity:
    async def test_recover_respects_capacity(
        self, runtime: RuntimeService, session_factory: async_sessionmaker[AsyncSession], config: CPLConfig
    ) -> None:
        """recover_on_startup uses start_or_enqueue, respecting max_concurrent."""
        slow_adapter = FakeAgentAdapter(delay=0.3)
        runtime._adapter_registry._fake = slow_adapter

        # Create 3 queued jobs
        for i in range(3):
            job = _make_job(job_id=f"job-{i}", repo=config.repos[0], state=JobState.queued)
            await _create_db_job(session_factory, job)

        await runtime.recover_on_startup()
        await asyncio.sleep(0.1)

        # Should only start max_concurrent (2), not all 3
        assert runtime.running_count == runtime.max_concurrent

    async def test_recover_preserves_resume_context_for_queued_active_jobs(
        self, runtime: RuntimeService, session_factory: async_sessionmaker[AsyncSession], config: CPLConfig
    ) -> None:
        """Active jobs recovered under capacity pressure should keep their resume context while waiting for capacity."""
        slow_adapter = FakeAgentAdapter(delay=0.3)
        runtime._adapter_registry._fake = slow_adapter

        for job_id in ("active-1", "active-2", "active-3"):
            job = _make_job(job_id=job_id, repo=config.repos[0], state=JobState.running)
            job.sdk_session_id = f"sdk-{job_id}"
            await _create_db_job(session_factory, job)

        await runtime.recover_on_startup()
        await asyncio.sleep(0.1)

        pending_job_id, pending_entry = next(iter(runtime._pending_starts.items()))

        async with session_factory() as session:
            from backend.persistence.job_repo import JobRepository

            repo = JobRepository(session)
            row = await repo.get(pending_job_id)
            assert row is not None
            assert row.state == JobState.running
            assert row.session_count == 2

        assert pending_entry[0] is not None
        assert pending_entry[0].startswith("The CodePlane server restarted while this job was in progress.")
        assert pending_entry[1] == f"sdk-{pending_job_id}"


class TestJobStateChangedEvent:
    async def test_state_change_publishes_correct_event_kind(
        self,
        runtime: RuntimeService,
        event_bus: EventBus,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
    ) -> None:
        """_publish_state_event should use job_state_changed, not job_created."""
        published: list[SessionEvent] = []

        async def _collect(e: SessionEvent) -> None:
            published.append(e)

        event_bus.subscribe(_collect)

        job = _make_job(repo=config.repos[0])
        await _create_db_job(session_factory, job)

        await runtime.start_or_enqueue(job)
        await asyncio.sleep(0.5)

        state_change_events = [e for e in published if e.kind == EventKind.job_state_changed]
        assert len(state_change_events) >= 1
        # Should NOT have published any job_created events
        created_events = [e for e in published if e.kind == EventKind.job_created]
        assert len(created_events) == 0


# ---------------------------------------------------------------------------
# Red-team: error events should cause job failure, not succeeded
# ---------------------------------------------------------------------------


class ErrorAdapter(AgentAdapterInterface):
    """Adapter that emits an error event before completing."""

    async def create_session(self, config: SessionConfig) -> str:
        return "err-session"

    async def stream_events(self, session_id: str) -> AsyncGenerator[SessionEvent, None]:
        yield new_event(
            session_id=session_id,
            kind=EventKind.log_line_emitted,
            payload={"level": "info", "message": "Starting"},
        )
        yield new_event(
            session_id=session_id,
            kind=EventKind.job_failed,
            payload={"message": "Something went wrong"},
        )

    async def send_message(self, session_id: str, message: str, *, admission: Any = None) -> None:
        pass

    async def abort_session(self, session_id: str) -> None:
        pass

    async def complete(self, prompt: str) -> CompletionResult:
        return CompletionResult(text="{}")


class TestErrorEventCausesFailure:
    async def test_error_event_fails_job(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        event_bus: EventBus,
        config: CPLConfig,
    ) -> None:
        """A job whose adapter emits an error event should end as failed, not succeeded."""
        error_adapter = ErrorAdapter()
        runtime = _make_runtime(
            session_factory=session_factory,
            event_bus=event_bus,
            adapter_registry=FakeAdapterRegistry(error_adapter),
            config=config,
        )

        published: list[SessionEvent] = []

        async def _collect(e: SessionEvent) -> None:
            published.append(e)

        event_bus.subscribe(_collect)

        job = _make_job(repo=config.repos[0])
        await _create_db_job(session_factory, job)

        await runtime.start_or_enqueue(job)
        await _wait_until(
            lambda: any(e.kind == EventKind.job_failed for e in published),
            msg="job_failed event not published",
        )

        # Should have a job_failed event, NOT job_review
        kinds = [e.kind for e in published]
        assert EventKind.job_failed in kinds
        assert EventKind.job_review not in kinds

        # DB state should be failed
        from backend.models.db import JobRow

        async def _check_failed() -> bool:
            async with session_factory() as session:
                from sqlalchemy import select

                row = (await session.execute(select(JobRow).where(JobRow.id == job.id))).scalar_one()
                return row.state == "failed"

        await _wait_until(_check_failed, msg="job state not failed in DB")

        await runtime.shutdown()


# ---------------------------------------------------------------------------
# Red-team: start_or_enqueue uses dequeue lock
# ---------------------------------------------------------------------------


class TestStartOrEnqueueCapacitySafety:
    async def test_concurrent_start_or_enqueue_respects_capacity(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        event_bus: EventBus,
        config: CPLConfig,
    ) -> None:
        """Multiple concurrent start_or_enqueue calls should not exceed max_concurrent."""
        slow_adapter = FakeAgentAdapter(delay=0.3)
        runtime = _make_runtime(
            session_factory=session_factory,
            event_bus=event_bus,
            adapter_registry=FakeAdapterRegistry(slow_adapter),
            config=config,
        )
        config.runtime.max_concurrent_jobs = 1

        jobs = []
        for i in range(3):
            job = _make_job(job_id=f"race-{i}", repo=config.repos[0])
            await _create_db_job(session_factory, job)
            jobs.append(job)

        # Fire all start_or_enqueue calls concurrently
        await asyncio.gather(*(runtime.start_or_enqueue(j) for j in jobs))
        await asyncio.sleep(0.1)

        # Should only have 1 running (max_concurrent=1)
        assert runtime.running_count <= config.runtime.max_concurrent_jobs

        await runtime.shutdown()


class TestQueueAdvance:
    @staticmethod
    def _record_starts(runtime: RuntimeService, monkeypatch: pytest.MonkeyPatch, *, startable: set[str]) -> list[str]:
        """Replace ``_start_job`` with a recorder; only ``startable`` jobs occupy a slot."""
        attempts: list[str] = []

        async def fake_start(job: Job, **_kwargs: Any) -> None:
            attempts.append(job.id)
            if job.id in startable:
                runtime._tasks[job.id] = asyncio.create_task(asyncio.sleep(60))

        monkeypatch.setattr(runtime, "_start_job", fake_start)
        return attempts

    async def test_dequeue_skips_a_job_whose_claim_was_lost(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from backend.persistence.job_repo import JobRepository

        for job_id in ("lost", "next"):
            await _create_db_job(session_factory, _make_job(job_id=job_id, repo=config.repos[0]))
        real_start = runtime._start_job
        claims: list[str] = []

        async def lose_claim(self: JobRepository, job_id: str, **_: Any) -> bool:
            claims.append(job_id)
            return False

        monkeypatch.setattr(JobRepository, "claim_for_start", lose_claim)
        attempts = self._record_starts(runtime, monkeypatch, startable={"next"})
        fake_start = runtime._start_job

        async def start(job: Job, **kwargs: Any) -> None:
            # "lost" runs the real start path, which loses its claim to the DB CAS.
            await (real_start if job.id == "lost" else fake_start)(job, **kwargs)

        monkeypatch.setattr(runtime, "_start_job", start)

        await runtime._dequeue_next()

        assert claims == ["lost"]
        assert "lost" not in runtime._tasks
        assert attempts == ["next"]
        assert "next" in runtime._tasks

    async def test_start_declines_a_job_canceled_after_its_resume_reset(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
    ) -> None:
        """A cancel landing after the reset is seen by the start path, which declines instead of reviving it."""
        from backend.persistence.job_repo import JobRepository

        await _create_db_job(session_factory, _make_job(job_id="job-1", repo=config.repos[0], state=JobState.canceled))

        with pytest.raises(StartDeclinedError):
            await runtime._start_job(_make_job(job_id="job-1", repo=config.repos[0], state=JobState.canceled))

        assert "job-1" not in runtime._tasks
        async with session_factory() as session:
            after = await JobRepository(session).get("job-1")
        assert after is not None and after.state == JobState.canceled

    async def test_setup_does_not_fail_a_job_whose_start_was_declined(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        job = _make_job(job_id="job-1", repo=config.repos[0], state=JobState.queued)
        await _create_db_job(session_factory, job)
        service = MagicMock()
        service.setup_workspace = AsyncMock(return_value=job)
        monkeypatch.setattr(runtime, "_make_job_service", lambda _session: service)
        monkeypatch.setattr(runtime, "start_or_enqueue", AsyncMock(side_effect=StartDeclinedError("ended")))
        fail = AsyncMock()
        monkeypatch.setattr(runtime, "_fail_job", fail)

        assert await runtime.setup_and_start(job) is job
        fail.assert_not_awaited()

    async def test_setup_fails_a_refused_start_with_the_refusal_reason(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        job = _make_job(job_id="job-1", repo=config.repos[0], state=JobState.queued)
        await _create_db_job(session_factory, job)
        real_make_job_service = runtime._make_job_service

        def make_job_service(session: AsyncSession) -> object:
            service = real_make_job_service(session)
            service.setup_workspace = AsyncMock(return_value=job)
            return service

        monkeypatch.setattr(runtime, "_make_job_service", make_job_service)
        refusal = IntegrationDisabledError("The claude integration is disabled")
        monkeypatch.setattr(runtime, "start_or_enqueue", AsyncMock(side_effect=refusal))

        with pytest.raises(IntegrationDisabledError):
            await runtime.setup_and_start(job)

        from backend.persistence.job_repo import JobRepository

        async with session_factory() as session:
            after = await JobRepository(session).get("job-1")
        assert after is not None
        assert after.state == JobState.failed
        assert after.failure_reason == "The claude integration is disabled"

    @pytest.mark.parametrize("terminal_state", [JobState.failed, JobState.canceled])
    async def test_setup_does_not_fail_a_refused_job_that_is_already_terminal(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
        monkeypatch: pytest.MonkeyPatch,
        terminal_state: JobState,
    ) -> None:
        job = _make_job(job_id="job-1", repo=config.repos[0], state=JobState.queued)
        await _create_db_job(session_factory, _make_job(job_id="job-1", repo=config.repos[0], state=terminal_state))
        service = MagicMock()
        service.setup_workspace = AsyncMock(return_value=job)
        monkeypatch.setattr(runtime, "_make_job_service", lambda _session: service)
        monkeypatch.setattr(runtime, "start_or_enqueue", AsyncMock(side_effect=StateConflictError("claim lost")))
        fail = AsyncMock()
        monkeypatch.setattr(runtime, "_fail_job", fail)

        with pytest.raises(StateConflictError):
            await runtime.setup_and_start(job)
        fail.assert_not_awaited()

    async def test_setup_does_not_fail_a_refused_job_whose_row_is_gone(
        self,
        runtime: RuntimeService,
        config: CPLConfig,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        job = _make_job(job_id="job-1", repo=config.repos[0], state=JobState.queued)
        service = MagicMock()
        service.setup_workspace = AsyncMock(return_value=job)
        monkeypatch.setattr(runtime, "_make_job_service", lambda _session: service)
        monkeypatch.setattr(runtime, "start_or_enqueue", AsyncMock(side_effect=StateConflictError("claim lost")))
        fail = AsyncMock()
        monkeypatch.setattr(runtime, "_fail_job", fail)

        with pytest.raises(StateConflictError):
            await runtime.setup_and_start(job)
        fail.assert_not_awaited()

    async def test_setup_forwards_the_handoff_prompt_to_the_scheduler(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        job = _make_job(job_id="job-1", repo=config.repos[0], state=JobState.queued)
        await _create_db_job(session_factory, job)
        service = MagicMock()
        service.setup_workspace = AsyncMock(return_value=job)
        monkeypatch.setattr(runtime, "_make_job_service", lambda _session: service)
        start = AsyncMock()
        monkeypatch.setattr(runtime, "start_or_enqueue", start)

        await runtime.setup_and_start(job, override_prompt="FOLLOWUP HANDOFF")

        start.assert_awaited_once_with(job, override_prompt="FOLLOWUP HANDOFF", session_token=None)

    async def test_failed_start_keeps_a_queued_jobs_resume_context(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        await _create_db_job(session_factory, _make_job(job_id="job-1", repo=config.repos[0]))
        runtime._queued_override_prompts["job-1"] = "continue"
        runtime._queued_resume_session_ids["job-1"] = "sdk-1"
        seen: list[tuple[str | None, str | None]] = []

        async def failing_start(job: Job, **kwargs: Any) -> None:
            seen.append((kwargs.get("override_prompt"), kwargs.get("resume_sdk_session_id")))
            raise RuntimeError("adapter unavailable")

        monkeypatch.setattr(runtime, "_start_job", failing_start)
        await runtime._dequeue_next()
        attempts = self._record_starts(runtime, monkeypatch, startable={"job-1"})
        await runtime._dequeue_next()

        assert seen == [("continue", "sdk-1")]
        assert attempts == ["job-1"]
        assert "job-1" not in runtime._queued_override_prompts
        assert "job-1" not in runtime._queued_resume_session_ids

    async def test_dequeue_drops_a_waiting_start_whose_job_already_ended(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        await _create_db_job(session_factory, _make_job(job_id="ended", repo=config.repos[0], state=JobState.canceled))
        await _create_db_job(session_factory, _make_job(job_id="queued", repo=config.repos[0]))
        runtime._pending_starts["ended"] = ("resume", "sdk-ended")
        attempts = self._record_starts(runtime, monkeypatch, startable={"queued"})

        await runtime._dequeue_next()

        assert attempts == ["queued"]
        assert "ended" not in runtime._pending_starts

    async def test_cancel_discards_the_waiting_start(self, runtime: RuntimeService) -> None:
        runtime._pending_starts["job-1"] = ("resume", "sdk-1")
        runtime._queued_override_prompts["job-1"] = "resume"
        runtime._queued_resume_session_ids["job-1"] = "sdk-1"

        await runtime.cancel("job-1")

        assert "job-1" not in runtime._pending_starts
        assert "job-1" not in runtime._queued_override_prompts
        assert "job-1" not in runtime._queued_resume_session_ids

    async def test_canceling_a_queued_job_starts_the_next_one(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        await _create_db_job(session_factory, _make_job(job_id="canceled", repo=config.repos[0]))
        await _create_db_job(session_factory, _make_job(job_id="waiting", repo=config.repos[0]))
        attempts = self._record_starts(runtime, monkeypatch, startable={"waiting"})

        await runtime.cancel_job("canceled")
        await asyncio.gather(*runtime._queue_advance_tasks)

        assert attempts == ["waiting"]
        assert "waiting" in runtime._tasks

    async def test_cancel_advances_the_queue_even_when_stopping_the_task_fails(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        await _create_db_job(session_factory, _make_job(job_id="canceled", repo=config.repos[0]))
        await _create_db_job(session_factory, _make_job(job_id="waiting", repo=config.repos[0]))
        attempts = self._record_starts(runtime, monkeypatch, startable={"waiting"})

        async def failing_cancel(job_id: str) -> None:
            raise RuntimeError("attempt executions did not stop")

        monkeypatch.setattr(runtime, "cancel", failing_cancel)

        with pytest.raises(RuntimeError):
            await runtime.cancel_job("canceled")
        await asyncio.gather(*runtime._queue_advance_tasks)

        assert attempts == ["waiting"]

    async def test_dequeue_continues_when_the_queued_check_fails(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        for job_id in ("job-a", "job-b"):
            await _create_db_job(session_factory, _make_job(job_id=job_id, repo=config.repos[0]))
            runtime._queued_override_prompts[job_id] = "continue"
        attempts = self._record_starts(runtime, monkeypatch, startable=set())
        real_is_queued = runtime._is_queued
        checks: list[str] = []

        async def flaky_is_queued(job_id: str) -> bool:
            checks.append(job_id)
            if len(checks) == 1:
                raise RuntimeError("database is locked")
            return await real_is_queued(job_id)

        monkeypatch.setattr(runtime, "_is_queued", flaky_is_queued)

        await runtime._dequeue_next()

        assert sorted(attempts) == ["job-a", "job-b"]
        assert checks == attempts
        assert runtime._queued_override_prompts == {"job-a": "continue", "job-b": "continue"}

    async def test_dequeue_fails_a_queued_job_whose_integration_is_disabled(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from backend.persistence.job_repo import JobRepository

        await _create_db_job(session_factory, _make_job(job_id="job-a", repo=config.repos[0]))
        monkeypatch.setattr(
            runtime, "_start_job", AsyncMock(side_effect=IntegrationDisabledError("copilot is disabled"))
        )

        await runtime._dequeue_next()

        async with session_factory() as session:
            row = await JobRepository(session).get("job-a")
        assert row is not None
        assert row.state == JobState.failed

    async def test_fail_job_retries_after_a_database_lock(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from sqlalchemy.exc import OperationalError

        import backend.services.runtime.service as runtime_module
        from backend.persistence.job_repo import JobRepository

        await _create_db_job(session_factory, _make_job(job_id="job-1", repo=config.repos[0], state=JobState.running))
        monkeypatch.setattr(runtime_module, "_FAIL_JOB_RETRY_DELAY_S", 0)
        make_service = runtime._make_job_service
        locked_attempts = 0

        def make_locked_once(session: AsyncSession) -> Any:
            service = make_service(session)
            transition = service.transition_state

            async def transition_state(*args: Any, **kwargs: Any) -> Any:
                nonlocal locked_attempts
                if locked_attempts == 0:
                    locked_attempts += 1
                    raise OperationalError("UPDATE jobs", {}, Exception("database is locked"))
                return await transition(*args, **kwargs)

            service.transition_state = transition_state
            return service

        monkeypatch.setattr(runtime, "_make_job_service", make_locked_once)

        await runtime._fail_job("job-1", "boom")

        async with session_factory() as session:
            job = await JobRepository(session).get("job-1")
        assert locked_attempts == 1
        assert job is not None
        assert job.state == JobState.failed
        assert job.failure_reason == "boom"

    async def test_fail_job_after_a_cancel_keeps_the_cancel_and_logs_no_error(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import backend.services.runtime.service as runtime_module
        from backend.persistence.job_repo import JobRepository

        await _create_db_job(session_factory, _make_job(job_id="job-1", repo=config.repos[0], state=JobState.running))
        make_service = runtime._make_job_service

        def cancel_before_transition(session: AsyncSession) -> Any:
            service = make_service(session)
            transition = service.transition_state

            async def transition_state(*args: Any, **kwargs: Any) -> Any:
                async with session_factory() as other:
                    await JobRepository(other).update_state("job-1", JobState.canceled, datetime.now(UTC))
                    await other.commit()
                return await transition(*args, **kwargs)

            service.transition_state = transition_state
            return service

        monkeypatch.setattr(runtime, "_make_job_service", cancel_before_transition)
        fake_log = MagicMock()
        monkeypatch.setattr(runtime_module, "log", fake_log)

        await runtime._fail_job("job-1", "boom")

        async with session_factory() as session:
            job = await JobRepository(session).get("job-1")
        assert job is not None
        assert job.state == JobState.canceled
        fake_log.error.assert_not_called()
        assert any(c.args[0] == "fail_job_superseded" for c in fake_log.info.call_args_list)


# ---------------------------------------------------------------------------
# Stall detection — arbiter reliability
# ---------------------------------------------------------------------------


class FakeArbiterSidecar:
    """Minimal sidecar double exposing only the ``complete()`` surface used by
    ``RuntimeService._check_stall``."""

    def __init__(self, responder: Callable[[], str]) -> None:
        self._responder = responder

    async def complete(self, prompt: str, timeout: float = 15.0) -> str:
        return self._responder()


class FakeSidecarSessionManager:
    """Minimal sidecar-session-manager double: always hands back the same
    fake sidecar for any (job_id, name) pair."""

    def __init__(self, sidecar: FakeArbiterSidecar) -> None:
        self._sidecar = sidecar

    def get(self, job_id: str, name: str) -> FakeArbiterSidecar:
        return self._sidecar


def _active_tool_far_in_past(seconds: float = 200.0) -> tuple[str, str, str]:
    started = datetime.now(UTC).timestamp() - seconds
    started_iso = datetime.fromtimestamp(started, tz=UTC).isoformat()
    return ("powershell", started_iso, '{"command": "mvn test"}')


class TestStallDetectionArbiterReliability:
    """A broken/unreliable arbiter must not let a job hang forever with zero
    operator-visible signal — see the bug this guards against: a live job sat
    in `running` for ~2 hours with the arbiter repeatedly failing/timing out
    and `_check_stall` silently doing nothing each time."""

    async def test_single_arbiter_failure_does_not_escalate(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        event_bus: EventBus,
        adapter: FakeAgentAdapter,
        config: CPLConfig,
    ) -> None:
        def _raise() -> str:
            raise TimeoutError("arbiter timed out")

        sidecar = FakeArbiterSidecar(_raise)
        runtime = _make_runtime(
            session_factory=session_factory,
            event_bus=event_bus,
            adapter_registry=FakeAdapterRegistry(adapter),
            config=config,
            sidecar_sessions=FakeSidecarSessionManager(sidecar),
        )
        runtime._handle_stall_interrupt = AsyncMock()  # type: ignore[method-assign]
        job_id = "job-stall-1"
        runtime._active_tool[job_id] = _active_tool_far_in_past()

        await runtime._check_stall(job_id)

        runtime._handle_stall_interrupt.assert_not_called()
        assert runtime._stall_check_consecutive_failures[job_id] == 1

    async def test_repeated_arbiter_failures_escalate_to_interrupt(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        event_bus: EventBus,
        adapter: FakeAgentAdapter,
        config: CPLConfig,
    ) -> None:
        def _raise() -> str:
            raise TimeoutError("arbiter timed out")

        sidecar = FakeArbiterSidecar(_raise)
        runtime = _make_runtime(
            session_factory=session_factory,
            event_bus=event_bus,
            adapter_registry=FakeAdapterRegistry(adapter),
            config=config,
            sidecar_sessions=FakeSidecarSessionManager(sidecar),
        )
        runtime._handle_stall_interrupt = AsyncMock()  # type: ignore[method-assign]
        job_id = "job-stall-2"
        runtime._active_tool[job_id] = _active_tool_far_in_past()

        # Consecutive exceptions never update _last_stall_check, so each call
        # proceeds immediately without needing to fast-forward the recheck
        # interval.
        for _ in range(3):
            await runtime._check_stall(job_id)

        runtime._handle_stall_interrupt.assert_called_once()
        call_kwargs = runtime._handle_stall_interrupt.call_args
        assert call_kwargs.args[0] == job_id
        assert "3 times in a row" in call_kwargs.kwargs["reason"]
        # Escalation resets the counter so it doesn't fire on every subsequent tick.
        assert job_id not in runtime._stall_check_consecutive_failures

    async def test_unparseable_responses_also_escalate(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        event_bus: EventBus,
        adapter: FakeAgentAdapter,
        config: CPLConfig,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import backend.services.runtime.service as runtime_service_module

        monkeypatch.setattr(runtime_service_module, "_STALL_RECHECK_INTERVAL_S", 0)

        sidecar = FakeArbiterSidecar(lambda: "not json")
        runtime = _make_runtime(
            session_factory=session_factory,
            event_bus=event_bus,
            adapter_registry=FakeAdapterRegistry(adapter),
            config=config,
            sidecar_sessions=FakeSidecarSessionManager(sidecar),
        )
        runtime._handle_stall_interrupt = AsyncMock()  # type: ignore[method-assign]
        job_id = "job-stall-3"
        runtime._active_tool[job_id] = _active_tool_far_in_past()

        for _ in range(3):
            await runtime._check_stall(job_id)

        runtime._handle_stall_interrupt.assert_called_once()

    async def test_successful_verdict_resets_failure_counter(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        event_bus: EventBus,
        adapter: FakeAgentAdapter,
        config: CPLConfig,
    ) -> None:
        calls = {"n": 0}

        def _flaky() -> str:
            calls["n"] += 1
            if calls["n"] <= 2:
                raise TimeoutError("arbiter timed out")
            return json.dumps({"action": "wait", "reason": "legitimately slow build"})

        sidecar = FakeArbiterSidecar(_flaky)
        runtime = _make_runtime(
            session_factory=session_factory,
            event_bus=event_bus,
            adapter_registry=FakeAdapterRegistry(adapter),
            config=config,
            sidecar_sessions=FakeSidecarSessionManager(sidecar),
        )
        runtime._handle_stall_interrupt = AsyncMock()  # type: ignore[method-assign]
        job_id = "job-stall-4"
        runtime._active_tool[job_id] = _active_tool_far_in_past()

        # Two failures (short of the threshold), then one healthy response.
        for _ in range(3):
            await runtime._check_stall(job_id)

        runtime._handle_stall_interrupt.assert_not_called()
        assert job_id not in runtime._stall_check_consecutive_failures


@pytest.mark.asyncio
async def test_abort_start_releases_policy_and_sidecar_bindings(runtime: RuntimeService) -> None:
    """A failed start must not leave sidecars or policy routers bound, or a retry reuses dead sidecars."""
    job_id = "job-abort"
    router = MagicMock()
    adapter = MagicMock()
    runtime._adapter_registry = SimpleNamespace(_adapters={"copilot": adapter})
    runtime._policy_routers[job_id] = router
    runtime._repo_policies[job_id] = MagicMock()
    runtime._policy_batchers[job_id] = MagicMock()
    runtime._job_contract_pins[job_id] = MagicMock()
    runtime._sidecar_dispatcher = MagicMock(run_postflight=AsyncMock(), deactivate=AsyncMock())
    runtime._sidecar_sessions = MagicMock()

    await runtime._abort_start(job_id, None, preserve_pending=True)

    assert job_id not in runtime._policy_routers
    assert job_id not in runtime._repo_policies
    assert job_id not in runtime._policy_batchers
    assert job_id not in runtime._job_contract_pins
    router.cleanup_job.assert_called_once_with(job_id)
    adapter.cleanup_job_policy.assert_called_once_with(job_id)
    runtime._sidecar_dispatcher.deactivate.assert_awaited_once_with(job_id)
    runtime._sidecar_dispatcher.run_postflight.assert_not_awaited()
    runtime._sidecar_sessions.close_job.assert_called_once_with(job_id)


class TestHoldsSurviveAutomatedAndRacingPaths:
    """Pauses, gates and cancels must not be undone by recovery paths or by races with message delivery."""

    async def test_stall_recovery_leaves_a_held_job_alone(self, runtime: RuntimeService) -> None:
        runtime._is_held = AsyncMock(return_value=True)  # type: ignore[method-assign]
        runtime.interrupt = AsyncMock(return_value=True)  # type: ignore[method-assign]
        runtime.send_message = AsyncMock()  # type: ignore[method-assign]

        await runtime._handle_stall_interrupt("job-held", "bash", "3m", "idle")

        runtime.interrupt.assert_not_awaited()
        runtime.send_message.assert_not_awaited()

    async def test_stall_recovery_reprompts_without_lifting_holds(self, runtime: RuntimeService) -> None:
        runtime._is_held = AsyncMock(return_value=False)  # type: ignore[method-assign]
        runtime.interrupt = AsyncMock(return_value=True)  # type: ignore[method-assign]
        runtime.send_message = AsyncMock()  # type: ignore[method-assign]

        await runtime._handle_stall_interrupt("job-stalled", "bash", "3m", "idle")

        runtime.interrupt.assert_awaited_once_with("job-stalled")
        runtime.send_message.assert_awaited_once()
        assert runtime.send_message.await_args.kwargs == {"resume_tools": False}

    async def test_operator_message_keeps_tools_held_by_an_active_gate(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
    ) -> None:
        job = _make_job(repo=config.repos[0], state=JobState.running)
        await _create_db_job(session_factory, job)
        live = MagicMock()
        live.send_message = AsyncMock()
        runtime._agent_sessions[job.id] = live
        runtime._active_gates[job.id] = object()  # type: ignore[assignment]

        await runtime.send_message(job.id, "carry on")

        live.send_message.assert_awaited_once()
        live.resume_tools.assert_not_called()

    async def test_cancel_during_start_setup_declines_without_failing_the_job(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from backend.persistence.job_repo import JobRepository

        job = _make_job(job_id="job-1", repo=config.repos[0], state=JobState.queued)
        await _create_db_job(session_factory, job)

        async def cancel_during_setup(*_args: object, **_kwargs: object) -> None:
            async with session_factory() as session:
                await JobRepository(session).update_state(job.id, JobState.canceled, datetime.now(UTC))
                await session.commit()

        monkeypatch.setattr(runtime, "_setup_action_policy", cancel_during_setup)
        fail = AsyncMock()
        monkeypatch.setattr(runtime, "_fail_job", fail)

        with pytest.raises(StartDeclinedError):
            await runtime._start_job(job)

        fail.assert_not_awaited()
        assert job.id not in runtime._tasks
        assert job.id not in runtime._agent_sessions
        async with session_factory() as session:
            after = await JobRepository(session).get(job.id)
        assert after is not None and after.state == JobState.canceled

    async def test_setup_reserves_the_override_prompt_before_the_job_turns_queued(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        job = _make_job(job_id="job-1", repo=config.repos[0], state=JobState.queued)
        await _create_db_job(session_factory, job)
        seen_during_setup: list[str | None] = []

        async def setup_workspace(job_id: str) -> Job:
            # A dequeue running as soon as the row is queued must find the follow-up prompt.
            seen_during_setup.append(runtime._queued_override_prompts.get(job_id))
            return job

        service = MagicMock()
        service.setup_workspace = setup_workspace
        monkeypatch.setattr(runtime, "_make_job_service", lambda _session: service)
        monkeypatch.setattr(runtime, "start_or_enqueue", AsyncMock(side_effect=RuntimeError("adapter down")))
        monkeypatch.setattr(runtime, "_fail_job", AsyncMock())

        with pytest.raises(RuntimeError):
            await runtime.setup_and_start(job, override_prompt="FOLLOWUP HANDOFF")

        assert seen_during_setup == ["FOLLOWUP HANDOFF"]
        assert job.id not in runtime._queued_override_prompts

    @pytest.mark.parametrize("canceled", [False, True])
    async def test_uncanceled_delivery_is_rechecked_at_sdk_admission(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
        canceled: bool,
    ) -> None:
        job = _make_job(repo=config.repos[0], state=JobState.running)
        await _create_db_job(session_factory, job)
        delivered: list[str] = []

        async def send_message(session_id: str, message: str, *, admission: Any = None) -> None:
            if canceled:
                # The cancel commits while the adapter is still preparing the send.
                runtime._operator_cancels.add(job.id)
            assert admission is not None
            async with admission():
                delivered.append(message)

        adapter = MagicMock()
        adapter.send_message = send_message
        live = AgentSession()
        live._adapter = adapter
        live._session_id = "sdk-1"
        runtime._agent_sessions[job.id] = live

        if canceled:
            with pytest.raises(StateConflictError, match="canceled"):
                await runtime.send_message(job.id, "answer", resume_canceled=False)
            assert delivered == []
        else:
            await runtime.send_message(job.id, "answer", resume_canceled=False)
            assert delivered == ["answer"]

    async def test_operator_pause_holds_and_releases_recipe_attempt_tools(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
    ) -> None:
        job = _make_job(repo=config.repos[0], state=JobState.running)
        await _create_db_job(session_factory, job)
        attempt_adapter = MagicMock()
        attempt_adapter.abort_session = AsyncMock()
        runtime._attempt_bindings.register(job.id, "attempt-1", attempt_adapter, "sdk-attempt", "copilot")

        await runtime._set_operator_paused(job.id, paused=True)
        attempt_adapter.pause_tools.assert_called_once_with("sdk-attempt")

        runtime._active_gates[job.id] = object()  # type: ignore[assignment]
        await runtime._set_operator_paused(job.id, paused=False)
        attempt_adapter.resume_tools.assert_not_called()

        runtime._active_gates.pop(job.id)
        await runtime._set_operator_paused(job.id, paused=False)
        attempt_adapter.resume_tools.assert_called_once_with("sdk-attempt")


class TestRecoveryReservation:
    async def test_a_canceled_recovery_start_releases_the_reservation(
        self,
        runtime: RuntimeService,
        session_factory: async_sessionmaker[AsyncSession],
        config: CPLConfig,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        job = _make_job(repo=config.repos[0], state=JobState.running)
        job.sdk_session_id = "sdk-1"
        await _create_db_job(session_factory, job)
        monkeypatch.setattr(runtime, "start_or_enqueue", AsyncMock(side_effect=asyncio.CancelledError()))

        with pytest.raises(asyncio.CancelledError):
            await runtime._recover_active_job(job.id)

        assert job.id not in runtime._recoveries
