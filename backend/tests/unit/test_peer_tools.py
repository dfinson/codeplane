import json
import sys
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.models.domain import SessionConfig, StateConflictError
from backend.services.adapters.agent_adapter import AgentAdapterInterface
from backend.services.adapters.capability_guard import DECISION_REQUEST_TOOL
from backend.services.copilot_adapter._peer_tools import build_peer_tools
from backend.services.runtime.attempt_bindings import AttemptBindings
from backend.services.runtime.service import AgentSession, RuntimeService
from backend.services.runtime.verify import run_followup_turn


@pytest.fixture
def native_sdk_modules():
    # Other adapter tests install SDK stubs globally during collection.
    with patch.dict(sys.modules):
        for name in list(sys.modules):
            if name == "copilot" or name.startswith("copilot."):
                del sys.modules[name]
        yield


async def test_sdk_tool_schema_and_handler_keep_sender_server_bound(native_sdk_modules):
    from copilot.tools import ToolInvocation

    directory = AsyncMock(return_value={"peers": []})
    send = AsyncMock(return_value={"status": "accepted"})
    config = SessionConfig(
        workspace_path="/repo", prompt="Task", peer_directory_handler=directory, peer_message_handler=send
    )
    list_tool, send_tool = build_peer_tools(config)
    assert "senderJobId" not in send_tool.parameters["properties"]
    assert "origin" not in send_tool.parameters["properties"]
    assert not send_tool.skip_permission
    result = await send_tool.handler(
        ToolInvocation(
            arguments={
                "messageId": "unique-id",
                "recipientJobId": "target",
                "content": "Ready",
                "origin": "operator",
                "senderJobId": "spoof",
            }
        )
    )
    assert json.loads(result.text_result_for_llm)["status"] == "accepted"
    send.assert_awaited_once_with("unique-id", "target", "Ready", None, None, None)
    await list_tool.handler(ToolInvocation(arguments={"offset": 50}))
    directory.assert_awaited_once_with(50, None, "")


async def test_strict_adapter_send_enqueues_and_propagates_failures():
    from backend.services.copilot_adapter._adapter import CopilotAdapter

    adapter = CopilotAdapter()
    session = MagicMock()
    session.send = AsyncMock()
    adapter._sessions = {"sdk": session}
    await adapter.send_peer_message("sdk", "note")
    session.send.assert_awaited_once_with("note", mode="enqueue")
    session.send.side_effect = TimeoutError("no response")
    with pytest.raises(TimeoutError):
        await adapter.send_peer_message("sdk", "note")
    with pytest.raises(StateConflictError):
        await adapter.send_peer_message("missing", "note")


async def test_peer_send_preserves_pause_and_rejects_missing_native_session():
    session = AgentSession()
    session._adapter = AsyncMock(spec=AgentAdapterInterface)
    with pytest.raises(StateConflictError):
        await session.send_peer_message("note")
    session._session_id = "sdk"
    session.pause_tools()
    with pytest.raises(StateConflictError):
        await session.send_peer_message("note")
    assert session.tools_paused
    session._adapter.send_peer_message.assert_not_called()
    session._adapter.resume_tools.assert_not_called()


def test_current_peer_session_excludes_paused_gated_and_finished_executions():
    host = MagicMock(spec=RuntimeService)
    task = MagicMock()
    task.done.return_value = False
    task.cancelling.return_value = 0
    target = AgentSession()
    target._session_id = "sdk"
    host._tasks = {"job": task}
    host._agent_sessions = {"job": target}
    host._active_gates = {}
    host._waiting_for_approval = set()
    host._attempt_bindings = AttemptBindings("test")
    host._recipe_controllers = {}
    assert RuntimeService.current_peer_session(host, "job") is target
    target.tools_paused = True
    assert RuntimeService.current_peer_session(host, "job") is None
    target.tools_paused = False
    host._active_gates["job"] = object()
    assert RuntimeService.current_peer_session(host, "job") is None
    host._active_gates.clear()
    task.done.return_value = True
    assert RuntimeService.current_peer_session(host, "job") is None


async def test_each_execution_attempt_rebinds_peer_tools_including_resume_fallback():
    host = MagicMock(spec=RuntimeService)
    host._session_factory = MagicMock()
    host._execution_epoch = "test"
    host._with_peer_callbacks.side_effect = lambda config, job_id, execution: RuntimeService._with_peer_callbacks(
        host, config, job_id, execution
    )
    host.peer_execution_is_current.side_effect = lambda job_id, target: host.current_peer_session(job_id) is target
    captured = []

    async def execute(config, adapter):
        captured.append(config)
        if False:
            yield

    first, replacement = AgentSession(), AgentSession()
    first.execute = execute
    replacement.execute = execute
    config = SessionConfig(workspace_path="/repo", prompt="Task", job_id="job")
    await RuntimeService._execute_session_attempt(host, "job", first, config, None, None)
    await RuntimeService._execute_session_attempt(host, "job", replacement, captured[0], None, None)
    host.current_peer_session.return_value = replacement
    with patch(
        "backend.services.session_coordination.SessionCoordination.send",
        AsyncMock(return_value=MagicMock(model_dump=lambda **kwargs: {"status": "accepted"})),
    ) as send:
        await captured[1].peer_message_handler("id", "target", "Note", None, None, None)
    assert send.call_args.kwargs["sender_execution"] is replacement
    with pytest.raises(StateConflictError):
        await captured[0].peer_directory_handler(0, None, "")


async def test_verification_drops_main_execution_peer_tools():
    host = MagicMock(spec=RuntimeService)
    host._echo_suppress = {}
    host._agent_sessions = {}
    host._refresh_catalog_plugins_for = AsyncMock(side_effect=lambda job_id, config: config)
    configs = []

    async def execute(self, config, adapter):
        configs.append(config)
        if False:
            yield

    base = SessionConfig(
        workspace_path="/repo",
        prompt="Task",
        peer_directory_handler=AsyncMock(),
        peer_message_handler=AsyncMock(),
    )
    with patch.object(AgentSession, "execute", execute):
        await run_followup_turn(host, "job", "Verify", base, None, None, None)
    assert configs[0].peer_directory_handler is None
    assert configs[0].peer_message_handler is None


async def test_request_decision_tool_forwards_question_links_and_note(native_sdk_modules):
    from copilot.tools import ToolInvocation

    decide = AsyncMock(return_value={"status": "queued", "decisionId": "dec-1"})
    config = SessionConfig(
        workspace_path="/repo",
        prompt="Task",
        peer_directory_handler=AsyncMock(),
        peer_message_handler=AsyncMock(),
        decision_request_handler=decide,
    )
    tools = build_peer_tools(config)
    assert tools[0].name == DECISION_REQUEST_TOOL
    tool = tools[0]
    result = await tool.handler(
        ToolInvocation(
            arguments={
                "question": "Keep the legacy endpoint?",
                "recommendation": "Keep it one release",
                "alternatives": ["Remove now"],
                "links": [{"label": "Spec", "url": "/api/artifacts/art-1"}],
                "spec_note": "## Compatibility",
            }
        )
    )
    assert json.loads(result.text_result_for_llm)["decisionId"] == "dec-1"
    decide.assert_awaited_once_with(
        question="Keep the legacy endpoint?",
        why=None,
        recommendation="Keep it one release",
        alternatives=["Remove now"],
        links=[{"label": "Spec", "url": "/api/artifacts/art-1"}],
        spec_note="## Compatibility",
    )
    rejected = await tool.handler(
        ToolInvocation(arguments={"question": "Q", "links": [{"label": "x", "url": "javascript:alert(1)"}]})
    )
    assert rejected.result_type == "failure"
    traversal = await tool.handler(
        ToolInvocation(arguments={"question": "Q", "links": [{"label": "x", "url": "/api/artifacts/../jobs"}]})
    )
    assert traversal.result_type == "failure"
    assert decide.await_count == 1


def test_recipe_attempts_do_not_get_the_question_tool():
    host = MagicMock(spec=RuntimeService)
    host._session_factory = MagicMock()
    job = RuntimeService._with_peer_callbacks(
        host, SessionConfig(workspace_path="/repo", prompt="Task", sdk="copilot"), "job", lambda: None
    )
    attempt = RuntimeService._with_peer_callbacks(
        host,
        SessionConfig(workspace_path="/repo", prompt="Task", sdk="copilot", attempt_id="att-1"),
        "job",
        lambda: None,
    )
    assert job.decision_request_handler is not None
    assert attempt.decision_request_handler is None
    assert attempt.peer_message_handler is not None


async def test_repeated_question_reuses_the_open_decision():
    from types import SimpleNamespace

    from backend.models.domain import JobState
    from backend.services.runtime.execution_control import ExecutionControl

    host = MagicMock(spec=RuntimeService)
    host._session_factory = MagicMock()
    host._execution_control = ExecutionControl()
    host._get_job = AsyncMock(return_value=SimpleNamespace(state=JobState.running))
    host.peer_execution_is_current.return_value = True
    host._event_bus = MagicMock(publish=AsyncMock())
    open_questions: dict[str, MagicMock] = {}

    async def find_open(job_id, kind, binding):
        return open_questions.get(binding["question"])

    async def create_request(**kwargs):
        decision = MagicMock(id=f"dec-{len(open_questions) + 1}")
        open_questions[kwargs["binding"]["question"]] = decision
        return decision

    host._decision_service = MagicMock(find_open=AsyncMock(side_effect=find_open), create_request=create_request)
    config = RuntimeService._with_peer_callbacks(
        host, SessionConfig(workspace_path="/repo", prompt="Task", sdk="copilot"), "job", lambda: None
    )
    ask = config.decision_request_handler
    args: dict[str, object] = {"why": None, "recommendation": None, "alternatives": [], "links": [], "spec_note": None}
    first = await ask(question="Keep it?", **args)
    again = await ask(question="  Keep it?  ", **args)
    other = await ask(question="Drop it?", **args)
    assert first == {"decisionId": "dec-1", "status": "pending"}
    assert again == {"decisionId": "dec-1", "status": "pending", "duplicate": True}
    assert other["decisionId"] == "dec-2"
    assert host._event_bus.publish.await_count == 2


@pytest.mark.parametrize("state", ["canceled", "completed", "failed"])
async def test_finished_jobs_cannot_open_questions(state):
    from types import SimpleNamespace

    from backend.models.domain import JobState
    from backend.services.runtime.execution_control import ExecutionControl

    host = MagicMock(spec=RuntimeService)
    host._session_factory = MagicMock()
    host._execution_control = ExecutionControl()
    host._get_job = AsyncMock(return_value=SimpleNamespace(state=JobState(state)))
    host.peer_execution_is_current.return_value = True
    host._event_bus = MagicMock(publish=AsyncMock())
    host._decision_service = MagicMock(find_open=AsyncMock(return_value=None), create_request=AsyncMock())
    config = RuntimeService._with_peer_callbacks(
        host, SessionConfig(workspace_path="/repo", prompt="Task", sdk="copilot"), "job", lambda: None
    )
    with pytest.raises(StateConflictError):
        await config.decision_request_handler(
            question="Keep it?", why=None, recommendation=None, alternatives=[], links=[], spec_note=None
        )
    host._decision_service.create_request.assert_not_awaited()
    host._event_bus.publish.assert_not_awaited()


@pytest.mark.parametrize(
    ("kind", "resolution", "expected"),
    [
        ("question", "approved", "Go with your recommendation: Keep it"),
        ("question", "rejected", "Do not proceed with your recommendation."),
        ("tool_approval", "approved", None),
    ],
)
async def test_question_answers_are_delivered_once_as_operator_messages(kind, resolution, expected):
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from backend.models.domain import Decision, DecisionKind, DecisionResolution, JobState

    service = RuntimeService.__new__(RuntimeService)
    service._operator_cancels = set()
    service.send_operator_message = AsyncMock(side_effect=RuntimeError("session gone"))
    service._get_job = AsyncMock(return_value=SimpleNamespace(state=JobState.running))
    service._event_bus = MagicMock(publish=AsyncMock())
    decision = Decision(
        id="dec-1",
        job_id="job-1",
        description="Keep the legacy endpoint?",
        proposed_action=None,
        requested_at=datetime.now(UTC),
        resolution=DecisionResolution(resolution),
        kind=DecisionKind(kind),
        question="Keep the legacy endpoint?",
        recommendation="Keep it",
        notes="one release only",
    )
    await service.deliver_question_answer(decision)
    if expected is None:
        service.send_operator_message.assert_not_awaited()
        service._event_bus.publish.assert_not_awaited()
        return
    resolved = service._event_bus.publish.await_args.args[0]
    assert resolved.kind == "permission.resolved"
    assert resolved.payload["kind"] == "question"
    assert resolved.payload["approval_id"] == "dec-1"
    service.send_operator_message.assert_awaited_once()
    assert service.send_operator_message.await_args.kwargs == {"resume_tools": False, "resume_canceled": False}
    message = service.send_operator_message.await_args.args[1]
    assert expected in message
    assert "Notes: one release only" in message


@pytest.mark.parametrize(
    ("send_result", "expected_error"),
    [
        (RuntimeError("session gone"), "could not be delivered to the session: session gone"),
        (False, "the session did not accept it"),
        (True, None),
    ],
)
async def test_question_answer_delivery_failure_is_reported(send_result, expected_error):
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from backend.models.domain import Decision, DecisionKind, DecisionResolution, JobState

    service = RuntimeService.__new__(RuntimeService)
    service._operator_cancels = set()
    if isinstance(send_result, Exception):
        service.send_operator_message = AsyncMock(side_effect=send_result)
    else:
        service.send_operator_message = AsyncMock(return_value=send_result)
    service._get_job = AsyncMock(return_value=SimpleNamespace(state=JobState.running))
    service._event_bus = MagicMock(publish=AsyncMock())
    decision = Decision(
        id="dec-1",
        job_id="job-1",
        description="Q",
        proposed_action=None,
        requested_at=datetime.now(UTC),
        resolution=DecisionResolution.approved,
        kind=DecisionKind.question,
    )
    error = await service.deliver_question_answer(decision)
    if expected_error is None:
        assert error is None
    else:
        assert expected_error in error


@pytest.mark.parametrize("session_registered", [False, True])
@pytest.mark.parametrize("canceled_in", ["db", "operator_cancel"])
async def test_question_answer_never_resumes_a_canceled_job(session_registered, canceled_in):
    """A canceled job never hears the answer, even while its session is still registered and tearing down."""
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from backend.models.domain import Decision, DecisionKind, DecisionResolution, JobState

    service = RuntimeService.__new__(RuntimeService)
    service.send_operator_message = AsyncMock()
    state = JobState.canceled if canceled_in == "db" else JobState.running
    service._get_job = AsyncMock(return_value=SimpleNamespace(state=state))
    service._event_bus = MagicMock(publish=AsyncMock())
    service._agent_sessions = {"job-1": MagicMock()} if session_registered else {}
    service._operator_cancels = {"job-1"} if canceled_in == "operator_cancel" else set()
    decision = Decision(
        id="dec-1",
        job_id="job-1",
        description="Q",
        proposed_action=None,
        requested_at=datetime.now(UTC),
        resolution=DecisionResolution.approved,
        kind=DecisionKind.question,
    )
    error = await service.deliver_question_answer(decision)
    service._event_bus.publish.assert_awaited_once()
    service.send_operator_message.assert_not_awaited()
    assert "session was canceled" in error


@pytest.mark.parametrize("gated_by", ["sidecar", "approval", "persisted_state", "persisted_decision"])
async def test_held_job_without_live_session_is_not_resumed_for_an_answer(monkeypatch, gated_by):
    """A hold survives the session's death: in-memory gates or the persisted state/decisions refuse."""
    from contextlib import asynccontextmanager
    from types import SimpleNamespace

    from backend.models.domain import JobSource, JobState
    from backend.persistence import decision_repo, recipe_run_repo
    from backend.services.runtime import service as service_module
    from backend.services.runtime.execution_control import ExecutionControl

    @asynccontextmanager
    async def session_factory():
        yield MagicMock(commit=AsyncMock())

    monkeypatch.setattr(
        recipe_run_repo, "RecipeRunRepository", lambda _s: MagicMock(get_for_job=AsyncMock(return_value=None))
    )
    stored = JobState.waiting_for_approval if gated_by == "persisted_state" else JobState.running
    monkeypatch.setattr(
        service_module,
        "JobRepository",
        lambda _s: MagicMock(
            get=AsyncMock(return_value=SimpleNamespace(state=stored)),
            set_operator_paused=AsyncMock(),
        ),
    )
    monkeypatch.setattr(
        decision_repo,
        "DecisionRepository",
        lambda _s: MagicMock(has_blocking_approvals=AsyncMock(return_value=gated_by == "persisted_decision")),
    )
    service = RuntimeService.__new__(RuntimeService)
    service._session_factory = session_factory
    service._execution_control = ExecutionControl()
    service._agent_sessions = {}
    service._native_executions = MagicMock(for_job=MagicMock(return_value=None), owns_job=AsyncMock(return_value=False))
    service._get_job = AsyncMock(return_value=SimpleNamespace(source=JobSource.managed, operator_paused_at=None))
    service._active_gates = {"job-1": {"policy": "hold"}} if gated_by == "sidecar" else {}
    service._waiting_for_approval = {"job-1"} if gated_by == "approval" else set()
    service._resume_orphaned = AsyncMock(return_value=True)

    with pytest.raises(StateConflictError):
        await service.send_message("job-1", "answer", resume_tools=False)
    service._resume_orphaned.assert_not_awaited()

    assert await service.send_message("job-1", "operator message") is True
    service._resume_orphaned.assert_awaited_once()


@pytest.mark.parametrize(
    ("state", "resume_canceled", "refused"),
    [("canceled", False, True), ("canceled", True, False), ("completed", False, True), ("completed", True, False)],
)
async def test_answer_resume_refuses_a_job_already_canceled_when_resume_reads_it(
    monkeypatch, state, resume_canceled, refused
):
    """An answer resumes only a job still in review; it never reopens a canceled or finished one."""
    from contextlib import asynccontextmanager
    from types import SimpleNamespace

    from backend.models.domain import JobSource, JobState
    from backend.services.adapters import integration_policy
    from backend.services.runtime import resume

    canceled = SimpleNamespace(state=JobState(state), sdk="copilot", source=JobSource.managed)

    @asynccontextmanager
    async def session_factory():
        yield MagicMock()

    # A recipe run makes the claim stop with its own error once the state check passes.
    recipe_repo = MagicMock(return_value=MagicMock(get_for_job=AsyncMock(return_value=object())))

    monkeypatch.setattr(resume, "JobRepository", lambda _s: MagicMock(get=AsyncMock(return_value=canceled)))
    monkeypatch.setattr(resume, "_await_execution_released", AsyncMock())
    monkeypatch.setattr(integration_policy, "IntegrationPolicy", lambda _c: MagicMock())
    monkeypatch.setattr("backend.persistence.recipe_run_repo.RecipeRunRepository", recipe_repo)
    from backend.services.runtime.execution_control import ExecutionControl

    host = SimpleNamespace(
        _get_job=AsyncMock(return_value=canceled),
        _config=None,
        _session_factory=session_factory,
        _execution_control=ExecutionControl(),
    )

    expected = "not in a resumable state" if refused else "Recipe continuation"
    with pytest.raises(StateConflictError, match=expected):
        await resume.resume_orphaned(host, "job-1", "answer", resume_canceled=resume_canceled)
    assert recipe_repo.called is not refused


async def test_recovery_holds_the_job_so_a_cancel_cannot_land_between_check_and_reset(monkeypatch):
    """A cancel racing recovery waits for the reset, so it is never overwritten with running."""
    import asyncio
    from contextlib import asynccontextmanager
    from types import SimpleNamespace

    from backend.models.domain import JobState
    from backend.services.runtime import resume
    from backend.services.runtime.execution_control import ExecutionControl
    from backend.tests.unit.conftest import make_job

    job = make_job(id="job-1", state=JobState.running, sdk_session_id="sdk-1")
    control = ExecutionControl()
    order: list[str] = []
    cancels: list[asyncio.Task[None]] = []

    async def cancel() -> None:
        async with control.hold("job-1"):
            order.append("cancel")

    async def ensure_worktree(_host, _repo, checked):
        cancels.append(asyncio.create_task(cancel()))
        await asyncio.sleep(0)
        order.append("checked")
        return checked

    async def reset_for_recovery(*_args, **_kwargs):
        order.append("reset")

    @asynccontextmanager
    async def session_factory():
        yield MagicMock(commit=AsyncMock())

    monkeypatch.setattr(
        resume,
        "JobRepository",
        lambda _s: MagicMock(get=AsyncMock(return_value=job), reset_for_recovery=reset_for_recovery),
    )
    monkeypatch.setattr(
        resume, "ExecutionAdmissionRepository", lambda _s: MagicMock(current=AsyncMock(return_value=None))
    )
    monkeypatch.setattr(
        "backend.persistence.recipe_run_repo.RecipeRunRepository",
        lambda _s: MagicMock(get_for_job=AsyncMock(return_value=None)),
    )
    monkeypatch.setattr(resume, "ensure_resumable_worktree", ensure_worktree)
    host = SimpleNamespace(
        _session_factory=session_factory,
        _execution_control=control,
        _execution_contracts=None,
        _recoveries={},
        _starting_tasks={},
        _handoffs={},
        start_or_enqueue=AsyncMock(),
        _event_bus=MagicMock(publish=AsyncMock()),
    )

    await resume.recover_active_job(host, "job-1")
    await asyncio.gather(*cancels)

    assert order == ["checked", "reset", "cancel"]


@pytest.mark.parametrize("reserved_in", ["_recoveries", "_starting_tasks"])
async def test_a_second_recovery_is_refused_while_one_is_reserved(monkeypatch, reserved_in):
    """Two messages racing to recover one job must not both claim it; the scheduler would start only one prompt."""
    from contextlib import asynccontextmanager
    from types import SimpleNamespace

    from backend.models.domain import JobState
    from backend.services.runtime import resume
    from backend.services.runtime.execution_control import ExecutionControl
    from backend.tests.unit.conftest import make_job

    job = make_job(id="job-1", state=JobState.running, sdk_session_id="sdk-1")
    reset = AsyncMock()

    @asynccontextmanager
    async def session_factory():
        yield MagicMock(commit=AsyncMock())

    monkeypatch.setattr(
        resume, "JobRepository", lambda _s: MagicMock(get=AsyncMock(return_value=job), reset_for_recovery=reset)
    )
    monkeypatch.setattr(
        resume, "ExecutionAdmissionRepository", lambda _s: MagicMock(current=AsyncMock(return_value=None))
    )
    monkeypatch.setattr(
        "backend.persistence.recipe_run_repo.RecipeRunRepository",
        lambda _s: MagicMock(get_for_job=AsyncMock(return_value=None)),
    )
    host = SimpleNamespace(
        _session_factory=session_factory,
        _execution_control=ExecutionControl(),
        _execution_contracts=None,
        _recoveries={},
        _starting_tasks={},
        _handoffs={},
        start_or_enqueue=AsyncMock(),
    )
    getattr(host, reserved_in)["job-1"] = object()

    with pytest.raises(StateConflictError, match="already recovering"):
        await resume.recover_active_job(host, "job-1", instruction="carry on")
    reset.assert_not_awaited()
    host.start_or_enqueue.assert_not_awaited()


async def test_request_decision_tool_rejects_blank_questions_and_drops_blank_options(native_sdk_modules):
    from copilot.tools import ToolInvocation

    decide = AsyncMock(return_value={"status": "queued", "decisionId": "dec-1"})
    config = SessionConfig(
        workspace_path="/repo",
        prompt="Task",
        peer_directory_handler=AsyncMock(),
        peer_message_handler=AsyncMock(),
        decision_request_handler=decide,
    )
    tool = build_peer_tools(config)[0]
    blank = await tool.handler(ToolInvocation(arguments={"question": "   "}))
    assert blank.result_type == "failure"
    decide.assert_not_awaited()

    await tool.handler(
        ToolInvocation(
            arguments={"question": "  Ship it?  ", "recommendation": "  ", "alternatives": ["Wait", " ", ""]}
        )
    )
    kwargs = decide.await_args.kwargs
    assert kwargs["question"] == "Ship it?"
    assert not kwargs["recommendation"]
    assert kwargs["alternatives"] == ["Wait"]
