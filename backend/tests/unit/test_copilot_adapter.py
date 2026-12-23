"""Unit tests for backend.services.copilot_adapter — CopilotAdapter.

All ``copilot`` SDK imports are mocked so the tests run without the SDK installed.
"""

from __future__ import annotations

import asyncio
import json
import sys
import uuid
from datetime import timedelta
from types import ModuleType, SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.models.domain import (
    SessionConfig,
)
from backend.models.events import TRANSCRIPT_KINDS, EventKind, SessionEvent, new_event
from backend.services.adapters import agent_adapter
from backend.services.completers import copilot_steer
from backend.tests.unit.test_decision_service import session_factory as session_factory

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

    from backend.services.action_policy.session_policy import PermissionInvocation

# ---------------------------------------------------------------------------
# Fake copilot SDK types — injected into sys.modules before adapter import
# ---------------------------------------------------------------------------


class _FakePermissionRequest:
    """Mimics ``copilot.PermissionRequest``."""

    def __init__(self, **kwargs: Any) -> None:
        self.kind = kwargs.get("kind", "shell")
        self.file_name = kwargs.get("file_name")
        self.path = kwargs.get("path")
        self.possible_paths = kwargs.get("possible_paths")
        self.full_command_text = kwargs.get("full_command_text")
        self.read_only = kwargs.get("read_only", False)
        self.intention = kwargs.get("intention")
        self.url = kwargs.get("url")
        self.tool_title = kwargs.get("tool_title")
        self.tool_name = kwargs.get("tool_name")


class _FakePermissionRequestResult:
    """Mimics ``copilot.PermissionRequestResult``."""

    def __init__(self, kind: str = "approved") -> None:
        self.kind = kind


class _FakeSdkSessionEvent:
    """Mimics ``copilot.generated.session_events.SessionEvent``."""

    def __init__(self, type_value: str = "log", data: Any = None) -> None:
        self.type = SimpleNamespace(value=type_value) if type_value else None
        self.data = data


class _FakeEventData:
    """Flexible namespace that mimics SDK event data objects (to_dict, attributes)."""

    def __init__(self, **kwargs: Any) -> None:
        for k, v in kwargs.items():
            setattr(self, k, v)

    def to_dict(self) -> dict[str, Any]:
        return {k: v for k, v in self.__dict__.items()}


class _FakeCopilotSession:
    """Mimics ``copilot.session.CopilotSession``."""

    def __init__(self, session_id: str = "") -> None:
        self.session_id = session_id or str(uuid.uuid4())
        self._callbacks: list[Any] = []
        self._send_calls: list[Any] = []
        self._aborted = False

    def on(self, callback: Any) -> None:
        self._callbacks.append(callback)

    async def send(self, payload: Any, **kwargs: Any) -> None:
        self._send_calls.append(payload)

    async def abort(self) -> None:
        self._aborted = True

    def fire_event(self, event: _FakeSdkSessionEvent) -> None:
        """Helper to simulate SDK firing an event."""
        for cb in self._callbacks:
            cb(event)


class _FakeCopilotClient:
    """Mimics ``copilot.CopilotClient``."""

    def __init__(self, config: Any = None) -> None:
        self._sessions: list[_FakeCopilotSession] = []
        self._config = config

    async def create_session(self, **kwargs: Any) -> _FakeCopilotSession:
        session = _FakeCopilotSession()
        self._sessions.append(session)
        return session

    async def resume_session(self, session_id: str, **kwargs: Any) -> _FakeCopilotSession:
        session = _FakeCopilotSession(session_id=session_id)
        self._sessions.append(session)
        return session

    async def stop(self) -> None:
        pass

    async def force_stop(self) -> None:
        pass


def _build_fake_copilot_module() -> ModuleType:
    mod = ModuleType("copilot")
    mod.CopilotClient = _FakeCopilotClient

    class _FakeSubprocessConfig:
        def __init__(self, *, github_token: str | None = None) -> None:
            self.github_token = github_token

    mod.SubprocessConfig = _FakeSubprocessConfig
    mod.PermissionRequest = _FakePermissionRequest
    mod.PermissionRequestResult = _FakePermissionRequestResult

    def _define_tool(name: str, **_kwargs: object):  # noqa: ANN202 - mirrors the SDK decorator factory
        def _wrap(handler):  # noqa: ANN001, ANN202
            return SimpleNamespace(name=name, handler=handler)

        return _wrap

    mod.define_tool = _define_tool
    return mod


def _build_fake_copilot_types() -> ModuleType:
    mod = ModuleType("copilot.types")

    class _SessionConfig(dict):  # type: ignore[type-arg]
        pass

    class _ResumeSessionConfig(dict):  # type: ignore[type-arg]  # type: ignore[type-arg]
        pass

    mod.SessionConfig = _SessionConfig
    mod.ResumeSessionConfig = _ResumeSessionConfig
    return mod


def _build_fake_copilot_session() -> ModuleType:
    mod = ModuleType("copilot.session")
    mod.CopilotSession = _FakeCopilotSession
    mod.PermissionRequestResult = _FakePermissionRequestResult
    mod.SystemMessageAppendConfig = dict  # adapter only uses it as a type hint
    return mod


def _build_fake_copilot_events() -> ModuleType:
    mod = ModuleType("copilot.generated")
    sub = ModuleType("copilot.generated.session_events")
    sub.SessionEvent = _FakeSdkSessionEvent
    mod.session_events = sub
    return mod


# Inject all fake copilot modules
_fake_copilot = _build_fake_copilot_module()
_fake_copilot_types = _build_fake_copilot_types()
_fake_copilot_session = _build_fake_copilot_session()
_fake_copilot_events = _build_fake_copilot_events()
_fake_copilot_rpc = ModuleType("copilot.generated.rpc")


class _FakePermissionDecisionApproveOnce(_FakePermissionRequestResult):
    def __init__(self) -> None:
        super().__init__(kind="approve-once")


class _FakePermissionDecisionReject(_FakePermissionRequestResult):
    def __init__(self) -> None:
        super().__init__(kind="reject")


_fake_copilot_rpc.PermissionDecisionApproveOnce = _FakePermissionDecisionApproveOnce
_fake_copilot_rpc.PermissionDecisionReject = _FakePermissionDecisionReject

sys.modules.setdefault("copilot", _fake_copilot)
sys.modules.setdefault("copilot.types", _fake_copilot_types)
sys.modules.setdefault("copilot.session", _fake_copilot_session)
sys.modules.setdefault("copilot.generated", _fake_copilot_events)
sys.modules.setdefault("copilot.generated.session_events", _fake_copilot_events.session_events)
sys.modules.setdefault("copilot.generated.rpc", _fake_copilot_rpc)

# Fake copilot.client and copilot.jsonrpc — provide SDK exception types
_fake_copilot_client_mod = ModuleType("copilot.client")
_fake_copilot_jsonrpc_mod = ModuleType("copilot.jsonrpc")


class _FakeProcessExitedError(Exception):
    pass


class _FakeJsonRpcError(Exception):
    pass


_fake_copilot_client_mod.ProcessExitedError = _FakeProcessExitedError
_fake_copilot_client_mod.StopError = type("StopError", (Exception,), {})
_fake_copilot_jsonrpc_mod.JsonRpcError = _FakeJsonRpcError
_fake_copilot_jsonrpc_mod.ProcessExitedError = _FakeProcessExitedError
sys.modules.setdefault("copilot.client", _fake_copilot_client_mod)
sys.modules.setdefault("copilot.jsonrpc", _fake_copilot_jsonrpc_mod)

# SDK 0.3.0 moved error types to copilot._jsonrpc
_fake_copilot_jsonrpc_internal_mod = ModuleType("copilot._jsonrpc")
_fake_copilot_jsonrpc_internal_mod.JsonRpcError = _FakeJsonRpcError
_fake_copilot_jsonrpc_internal_mod.ProcessExitedError = _FakeProcessExitedError
sys.modules.setdefault("copilot._jsonrpc", _fake_copilot_jsonrpc_internal_mod)

from backend.services.copilot_adapter import CopilotAdapter  # noqa: E402

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def adapter() -> CopilotAdapter:
    return CopilotAdapter()


@pytest.fixture()
def adapter_with_services() -> CopilotAdapter:
    approval = MagicMock()
    approval.is_trusted = MagicMock(return_value=False)
    event_bus = MagicMock()
    return CopilotAdapter(decision_service=approval, event_bus=event_bus)


def _make_config(**overrides: Any) -> SessionConfig:
    defaults: dict[str, Any] = {
        "workspace_path": "/tmp/workspace",
        "prompt": "hello world",
        "job_id": "job-1",
    }
    defaults.update(overrides)
    return SessionConfig(**defaults)


def _install_auto_approve_router(adapter: Any, job_id: str = "job-1") -> None:
    """Stub ordinary policy decisions while exercising real explicit hard-gate handling."""
    from backend.models.domain import DecisionResolution
    from backend.services.auth.permission_policy import is_hard_gated_command

    async def authorize(invocation):
        command = invocation.request.full_command_text or ""
        if command and is_hard_gated_command(command):
            return (
                await adapter._hard_block_approval(
                    invocation.session_id, invocation.job_id, command, json.loads(invocation.arguments_json)
                )
                == DecisionResolution.approved
            )
        return True

    mock_router = SimpleNamespace(execution_epoch="fixture", authorize_permission=AsyncMock(side_effect=authorize))
    adapter._policy_router[job_id] = mock_router
    adapter._repo_policies[job_id] = MagicMock()
    adapter._worktree_paths[job_id] = "/tmp/workspace"
    for session_id, owner in adapter._session_to_job.items():
        if owner == job_id:
            adapter.set_session_metadata(session_id, _make_config(job_id=job_id))


# ---------------------------------------------------------------------------
# Tests: CopilotAdapter internals
# ---------------------------------------------------------------------------


class TestRuntimeContract:
    async def test_utility_usage_preserves_native_zero_cost_and_actual_model(self, adapter) -> None:
        from backend.services.adapters.completion_context import CompletionContext, completion_context

        client, session = self._client()

        async def send(*args, **kwargs):
            session.fire_event(
                _FakeSdkSessionEvent(
                    "assistant.usage",
                    _FakeEventData(model="approved-model", inputTokens=0, outputTokens=5, cost=0),
                )
            )
            session.fire_event(_FakeSdkSessionEvent("assistant.message", _FakeEventData(content="text")))
            session.fire_event(_FakeSdkSessionEvent("session.idle", _FakeEventData()))

        session.send = send
        with (
            patch("backend.services.copilot_adapter._adapter.create_copilot_client", return_value=client),
            completion_context(CompletionContext(max_output_bytes=4)),
        ):
            result = await adapter.complete("test", model="approved-model")
        assert result.model == "approved-model"
        assert result.input_tokens == 0 and result.output_tokens == 5
        native = next(item for item in result.usage if item.unit == "copilot_cost_unit")
        assert native.amount == 0 and native.currency is None and not native.verified
        assert not any(item.unit == "USD" for item in result.usage)

    @staticmethod
    def _client(session_id: str = "runtime-session") -> tuple[MagicMock, _FakeCopilotSession]:
        session = _FakeCopilotSession(session_id)
        client = MagicMock()
        client.create_session = AsyncMock(return_value=session)
        client.resume_session = AsyncMock(return_value=session)
        client.stop = AsyncMock()
        client.force_stop = AsyncMock()
        return client, session

    @pytest.mark.asyncio
    @pytest.mark.parametrize("stage", ["create", "resume", "send", "cancel"])
    async def test_failed_start_awaits_client_release(self, adapter: CopilotAdapter, stage: str) -> None:
        client, session = self._client()
        config = _make_config(workspace_path=".")
        if stage == "resume":
            config.resume_sdk_session_id = "previous"
            client.resume_session.side_effect = RuntimeError("fixture failure")
        elif stage == "send":
            session.send = AsyncMock(side_effect=RuntimeError("fixture failure"))
        else:
            client.create_session.side_effect = (
                asyncio.CancelledError() if stage == "cancel" else RuntimeError("fixture failure")
            )
        with (
            patch("backend.services.copilot_adapter._adapter.create_copilot_client", return_value=client),
            pytest.raises((RuntimeError, asyncio.CancelledError)),
        ):
            await adapter.create_session(config)
        released = client.stop.await_count + client.force_stop.await_count
        await asyncio.sleep(0)
        assert released > 0, "Startup must await release, including pre-registration failure/cancellation"
        assert not adapter._clients

    @pytest.mark.asyncio
    async def test_resume_reapplies_full_session_constraints(self, adapter: CopilotAdapter) -> None:
        client, _ = self._client()
        config = _make_config(
            workspace_path=".",
            model="primary-model",
            system_prompt_override="Read-only context brief",
            disallowed_tools=["write", "shell"],
            resume_sdk_session_id="previous",
        )
        with patch("backend.services.copilot_adapter._adapter.create_copilot_client", return_value=client):
            sid = await adapter.create_session(config)
        kwargs = client.resume_session.call_args.kwargs
        await adapter._cleanup_session(sid)
        await asyncio.sleep(0)
        assert kwargs.get("excluded_tools") == ["write", "shell"]
        assert kwargs.get("system_message") == {"mode": "append", "content": "Read-only context brief"}
        assert "tools" in kwargs and kwargs["tools"] == []
        assert kwargs["model"] == "primary-model"

    @pytest.mark.asyncio
    async def test_late_callback_cannot_repopulate_finalized_session(self, adapter: CopilotAdapter) -> None:
        client, session = self._client()
        with patch("backend.services.copilot_adapter._adapter.create_copilot_client", return_value=client):
            sid = await adapter.create_session(_make_config(workspace_path="."))
        session.fire_event(
            _FakeSdkSessionEvent(
                "tool.execution_start",
                _FakeEventData(
                    tool_call_id="late", tool_name="read", arguments={}, mcp_tool_name=None, mcp_server_name=None
                ),
            )
        )
        await adapter._cleanup_session(sid)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert not adapter._tool_buf, "A queued callback must not restore state after finalization"

    @pytest.mark.asyncio
    async def test_tool_pairing_and_cleanup_are_session_qualified(self, adapter: CopilotAdapter) -> None:
        first_client, first = self._client("first")
        second_client, second = self._client("second")
        with patch(
            "backend.services.copilot_adapter._adapter.create_copilot_client",
            side_effect=[first_client, second_client],
        ):
            first_id = await adapter.create_session(_make_config(workspace_path="."))
            second_id = await adapter.create_session(_make_config(workspace_path="."))
        for session, tool in [(first, "read"), (second, "grep")]:
            session.fire_event(
                _FakeSdkSessionEvent(
                    "tool.execution_start",
                    _FakeEventData(
                        tool_call_id="shared-id",
                        tool_name=tool,
                        arguments={"tool": tool},
                        mcp_tool_name=None,
                        mcp_server_name=None,
                    ),
                )
            )
        await asyncio.sleep(0)
        await adapter._cleanup_session(first_id)
        second.fire_event(
            _FakeSdkSessionEvent(
                "tool.execution_complete",
                _FakeEventData(tool_call_id="shared-id", success=True, result=None),
            )
        )
        await asyncio.sleep(0)
        events = []
        queue = adapter._queues[second_id]
        while not queue.empty():
            events.append(queue.get_nowait())
        await adapter._cleanup_session(second_id)
        await asyncio.sleep(0)
        completed = [event for event in events if event and event.kind == EventKind.tool_call_completed]
        assert completed[0].payload["tool_name"] == "grep"
        assert completed[0].payload["arguments"] == {"tool": "grep"}

    @pytest.mark.asyncio
    async def test_utility_denies_permissions_without_exclusion_help(self, adapter: CopilotAdapter) -> None:
        client, session = self._client()
        decisions = []

        async def send(*args: Any, **kwargs: Any) -> None:
            permission = client.create_session.call_args.kwargs["on_permission_request"]
            decisions.append(await permission(_FakePermissionRequest(), {}))
            session.fire_event(_FakeSdkSessionEvent("assistant.message", _FakeEventData(content="text only")))
            session.fire_event(_FakeSdkSessionEvent("session.idle", _FakeEventData()))

        session.send = send
        with (
            patch("copilot.CopilotClient", return_value=client),
            patch("backend.services.copilot_adapter._adapter.create_copilot_client", return_value=client),
            pytest.raises(agent_adapter.UtilityCompletionError) as failure,
        ):
            await adapter.complete("hello", excluded_tools=[])
        assert failure.value.reason == "tool_request"
        assert decisions[0].kind == "reject"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("failure", ["session.error", "abort", "timeout", "create", "send", "empty"])
    async def test_utility_failure_is_typed_not_success(self, adapter: CopilotAdapter, failure: str) -> None:
        client, session = self._client()

        async def send(*args: Any, **kwargs: Any) -> None:
            if failure == "send":
                raise ConnectionError("send failed")
            if failure != "empty":
                session.fire_event(_FakeSdkSessionEvent("assistant.message", _FakeEventData(content="partial")))
            if failure in ("session.error", "abort"):
                session.fire_event(_FakeSdkSessionEvent(failure, _FakeEventData(message="failure", reason="aborted")))
            elif failure == "empty":
                session.fire_event(_FakeSdkSessionEvent("session.idle", _FakeEventData()))

        session.send = send
        if failure == "create":
            client.create_session.side_effect = ConnectionError("create failed")
        error = None
        with (
            patch("copilot.CopilotClient", return_value=client),
            patch("backend.services.copilot_adapter._adapter.create_copilot_client", return_value=client),
            patch("backend.services.copilot_adapter._adapter.COMPLETION_TIMEOUT_S", 0.01),
        ):
            try:
                await adapter.complete("hello")
            except Exception as exc:
                error = exc
        assert error is not None, f"{failure} must not become a successful completion"
        assert type(error).__name__ == "UtilityCompletionError"
        assert getattr(error, "reason", None)
        assert client.stop.await_count + client.force_stop.await_count > 0

    @pytest.mark.asyncio
    async def test_shutdown_cancels_pending_start_and_drains_ownership(self, adapter: CopilotAdapter) -> None:
        client, _ = self._client()
        entered = asyncio.Event()

        async def create(**kwargs: Any) -> None:
            entered.set()
            await asyncio.Event().wait()

        client.create_session.side_effect = create
        with patch("backend.services.copilot_adapter._adapter.create_copilot_client", return_value=client):
            pending = asyncio.create_task(adapter.create_session(_make_config(workspace_path=".")))
            await entered.wait()
            shutdown = getattr(adapter, "shutdown", None)
            if shutdown is not None:
                await asyncio.wait_for(shutdown(), timeout=1)
            completed_by_shutdown = pending.done()
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)
        assert shutdown is not None, "Adapter needs an awaitable shutdown boundary"
        assert completed_by_shutdown
        assert client.stop.await_count + client.force_stop.await_count > 0
        assert not adapter._clients

    @pytest.mark.asyncio
    async def test_force_stop_is_bounded(self, adapter: CopilotAdapter) -> None:
        client, _ = self._client()
        client.stop.side_effect = TimeoutError()

        async def force_stop() -> None:
            await asyncio.Event().wait()

        client.force_stop.side_effect = force_stop
        with patch("backend.services.copilot_adapter._adapter.CLIENT_STOP_TIMEOUT_S", 0.01):
            task = asyncio.create_task(adapter._stop_client(client))
            done, _ = await asyncio.wait({task}, timeout=0.1)
            if not done:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            assert done, "force_stop must have its own bounded timeout"
            with pytest.raises(TimeoutError):
                task.result()
        client.force_stop.assert_awaited_once()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "stop_error",
        [
            RuntimeError("stop failed"),
            OSError("stop failed"),
            ExceptionGroup("disconnect failures", [OSError("transport failed")]),
            ExceptionGroup("disconnect failures", [_fake_copilot_client_mod.StopError("detach failed")]),
        ],
    )
    async def test_any_sdk_stop_failure_attempts_force_stop(self, adapter: CopilotAdapter, stop_error) -> None:
        client, _ = self._client()
        client.stop.side_effect = stop_error
        escaped = None
        try:
            await adapter._stop_client(client)
        except Exception as exc:
            escaped = exc
        assert escaped is None, "A stop failure must still run forced teardown"
        client.force_stop.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_cancelled_utility_awaits_client_release(self, adapter: CopilotAdapter) -> None:
        client, _ = self._client()
        client.create_session.side_effect = asyncio.CancelledError()
        with (
            patch("copilot.CopilotClient", return_value=client),
            patch("backend.services.copilot_adapter._adapter.create_copilot_client", return_value=client),
            pytest.raises(asyncio.CancelledError),
        ):
            await adapter.complete("hello")
        released = client.stop.await_count + client.force_stop.await_count
        await asyncio.sleep(0)
        assert released > 0, "Cancelled utilities must await client release"

    @pytest.mark.asyncio
    async def test_late_telemetry_does_not_publish_after_finalize(self, adapter: CopilotAdapter) -> None:
        client, _ = self._client()
        adapter._event_bus = AsyncMock()
        with patch("backend.services.copilot_adapter._adapter.create_copilot_client", return_value=client):
            sid = await adapter.create_session(_make_config(workspace_path="."))
        await adapter._cleanup_session(sid)
        await adapter._maybe_broadcast_telemetry("job-1")
        await asyncio.sleep(0)
        adapter._event_bus.publish.assert_not_awaited()


class TestSetJobId:
    def test_set_and_retrieve(self, adapter: CopilotAdapter) -> None:
        adapter.set_job_id("sess-1", "job-42")
        assert adapter._session_to_job["sess-1"] == "job-42"


class TestCleanupSession:
    @pytest.mark.asyncio
    async def test_cleanup_removes_all_state(self, adapter: CopilotAdapter) -> None:
        sid = "sess-1"
        adapter._sessions[sid] = MagicMock()
        adapter._queues[sid] = asyncio.Queue()
        adapter._session_to_job[sid] = "job-1"

        await adapter._cleanup_session(sid)

        assert sid not in adapter._sessions
        assert sid not in adapter._queues
        assert sid not in adapter._session_to_job

    @pytest.mark.asyncio
    async def test_cleanup_missing_session_noop(self, adapter: CopilotAdapter) -> None:
        await adapter._cleanup_session("nonexistent")  # should not raise


@pytest.fixture()
async def closing_client() -> AsyncIterator[tuple[_FakeCopilotClient, asyncio.Event, asyncio.Event, asyncio.Event]]:
    client = _FakeCopilotClient()
    started, release, closed = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def stop() -> None:
        started.set()
        await release.wait()
        closed.set()

    client.stop = AsyncMock(side_effect=stop)
    client.force_stop = AsyncMock()
    try:
        yield client, started, release, closed
    finally:
        release.set()


class TestOwnedClientShutdown:
    @pytest.mark.asyncio
    async def test_scout_cancellation_waits_for_client_shutdown(
        self, adapter: CopilotAdapter, tmp_path: Path, closing_client: Any
    ) -> None:
        from backend.services.tools.preflight_curator import PreflightCurator

        client, started, release, closed = closing_client
        streaming = asyncio.Event()
        original_stream = adapter.stream_events

        async def observed_stream(session_id: str) -> AsyncIterator[SessionEvent]:
            streaming.set()
            async for event in original_stream(session_id):
                yield event

        with (
            patch("copilot.CopilotClient", return_value=client),
            patch.object(adapter, "stream_events", observed_stream),
        ):
            task = asyncio.create_task(
                PreflightCurator(adapter, model="utility-model").curate(
                    "Inspect the code", repo=str(tmp_path), worktree=str(tmp_path)
                )
            )
            try:
                await asyncio.wait_for(streaming.wait(), timeout=5)
                task.cancel()
                await asyncio.wait_for(started.wait(), timeout=5)
                await asyncio.sleep(0)
                assert not task.done()
                assert client in adapter._clients.values()
                release.set()
                with pytest.raises(asyncio.CancelledError):
                    await task
                assert closed.is_set()
                assert client not in adapter._clients.values()
            finally:
                release.set()
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                await asyncio.wait_for(closed.wait(), timeout=5)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("operation", ["send_failure", "abort", "complete"])
    async def test_other_teardown_paths_await_client_shutdown(
        self, adapter: CopilotAdapter, closing_client: Any, operation: str
    ) -> None:
        client, started, release, closed = closing_client
        session = _FakeCopilotSession()
        client.create_session = AsyncMock(return_value=session)

        async def send(*args: Any, **kwargs: Any) -> None:
            if operation == "send_failure":
                raise RuntimeError("initial send failed")
            if operation == "complete":
                session.fire_event(_FakeSdkSessionEvent("assistant.message", _FakeEventData(content="done")))
                session.fire_event(_FakeSdkSessionEvent("session.idle", _FakeEventData()))

        session.send = AsyncMock(side_effect=send)

        async def run() -> None:
            if operation == "complete":
                await adapter.complete("hello")
            else:
                session_id = await adapter.create_session(_make_config())
                await adapter.abort_session(session_id)

        with patch("copilot.CopilotClient", return_value=client):
            task = asyncio.create_task(run())
            try:
                await asyncio.wait_for(started.wait(), timeout=5)
                assert not task.done()
                assert client in adapter._clients.values()
                release.set()
                if operation == "send_failure":
                    with pytest.raises(RuntimeError, match="initial send failed"):
                        await task
                else:
                    await task
                assert closed.is_set()
                assert client not in adapter._clients.values()
            finally:
                release.set()
                await asyncio.gather(task, return_exceptions=True)
                await asyncio.wait_for(closed.wait(), timeout=5)

    @pytest.mark.asyncio
    async def test_concurrent_abort_and_repeated_cancellation_share_owned_shutdown(
        self, adapter: CopilotAdapter, closing_client: Any
    ) -> None:
        client, started, release, closed = closing_client
        adapter._sessions["session"] = _FakeCopilotSession()
        adapter._clients["session"] = client
        tasks = [asyncio.create_task(adapter.abort_session("session"))]
        try:
            await asyncio.wait_for(started.wait(), timeout=5)
            tasks[0].cancel()
            await asyncio.sleep(0)
            tasks[0].cancel()
            await asyncio.sleep(0)
            tasks.append(asyncio.create_task(adapter.abort_session("session")))
            await asyncio.sleep(0)
            assert all(not task.done() for task in tasks)
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await tasks[0]
            await tasks[1]
            assert closed.is_set()
            client.stop.assert_awaited_once()
            assert "session" not in adapter._clients
        finally:
            release.set()
            await asyncio.gather(*tasks, return_exceptions=True)
            await asyncio.wait_for(closed.wait(), timeout=5)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("stop_failure", ["timeout", "sdk_error_group"])
    async def test_failed_graceful_stop_forces_shutdown(self, adapter: CopilotAdapter, stop_failure: str) -> None:
        client = _FakeCopilotClient()
        if stop_failure == "timeout":
            client.stop = AsyncMock(side_effect=asyncio.Event().wait)
        else:
            client.stop = AsyncMock(
                side_effect=ExceptionGroup("SDK stop failed", [_fake_copilot_client_mod.StopError("detach failed")])
            )
        client.force_stop = AsyncMock()
        adapter._sessions["session"] = _FakeCopilotSession()
        adapter._clients["session"] = client
        with patch("backend.services.copilot_adapter._adapter.CLIENT_STOP_TIMEOUT_S", 0.01):
            await asyncio.wait_for(adapter.abort_session("session"), timeout=5)
        client.force_stop.assert_awaited_once()
        assert "session" not in adapter._clients

    @pytest.mark.asyncio
    async def test_hung_forced_stop_is_visible_and_keeps_client_owned(self, adapter: CopilotAdapter) -> None:
        client = _FakeCopilotClient()
        client.stop = AsyncMock(side_effect=OSError("graceful stop failed"))
        client.force_stop = AsyncMock(side_effect=asyncio.Event().wait)
        adapter._sessions["session"] = _FakeCopilotSession()
        adapter._clients["session"] = client
        with (
            patch("backend.services.copilot_adapter._adapter.CLIENT_STOP_TIMEOUT_S", 0.01),
            pytest.raises(TimeoutError),
        ):
            await adapter.abort_session("session")
        assert adapter._clients["session"] is client

    @pytest.mark.asyncio
    async def test_hung_abort_still_closes_client(self, adapter: CopilotAdapter) -> None:
        client = _FakeCopilotClient()
        client.stop = AsyncMock()
        session = _FakeCopilotSession()
        session.abort = AsyncMock(side_effect=asyncio.Event().wait)
        adapter._sessions["session"] = session
        adapter._clients["session"] = client
        with patch("backend.services.copilot_adapter._adapter.CLIENT_STOP_TIMEOUT_S", 0.01):
            await asyncio.wait_for(adapter.abort_session("session"), timeout=5)
        client.stop.assert_awaited_once()
        assert "session" not in adapter._clients


# ---------------------------------------------------------------------------
# Tests: stream_events
# ---------------------------------------------------------------------------


class TestStreamEvents:
    @pytest.mark.asyncio
    async def test_yields_events_until_sentinel(self, adapter: CopilotAdapter) -> None:
        sid = "sess-1"
        q: asyncio.Queue[SessionEvent | None] = asyncio.Queue()
        adapter._queues[sid] = q

        e1 = new_event(session_id="job-test", kind=EventKind.message_assistant, payload={"content": "hi"})
        e2 = new_event(session_id="job-test", kind=EventKind.log_line_emitted, payload={"message": "done"})
        q.put_nowait(e1)
        q.put_nowait(e2)
        q.put_nowait(None)

        collected = []
        async for event in adapter.stream_events(sid):
            collected.append(event)

        assert len(collected) == 2
        assert collected[0] is e1
        assert collected[1] is e2

    @pytest.mark.asyncio
    async def test_no_queue_yields_error(self, adapter: CopilotAdapter) -> None:
        collected = []
        async for event in adapter.stream_events("nonexistent"):
            collected.append(event)

        assert len(collected) == 1
        assert collected[0].kind == EventKind.job_failed

    @pytest.mark.asyncio
    async def test_sentinel_terminates_and_cleans_up(self, adapter: CopilotAdapter) -> None:
        """When None sentinel arrives (process exit), stream ends and cleanup runs."""
        sid = "sess-1"
        q: asyncio.Queue[SessionEvent | None] = asyncio.Queue()
        adapter._queues[sid] = q
        adapter._sessions[sid] = MagicMock()

        # Only a sentinel — simulates process exiting with no prior events
        q.put_nowait(None)

        events: list[SessionEvent] = []
        async for event in adapter.stream_events(sid):
            events.append(event)

        assert len(events) == 0
        # Cleanup still runs via finally
        assert sid not in adapter._sessions

    @pytest.mark.asyncio
    async def test_cleanup_called_on_exit(self, adapter: CopilotAdapter) -> None:
        sid = "sess-1"
        q: asyncio.Queue[SessionEvent | None] = asyncio.Queue()
        adapter._queues[sid] = q
        adapter._sessions[sid] = MagicMock()
        q.put_nowait(None)

        async for _ in adapter.stream_events(sid):
            pass

        assert sid not in adapter._sessions
        assert sid not in adapter._queues


# ---------------------------------------------------------------------------
# Tests: send_message
# ---------------------------------------------------------------------------


class TestSendMessage:
    @pytest.mark.asyncio
    async def test_send_to_existing_session(self, adapter: CopilotAdapter) -> None:
        session = _FakeCopilotSession()
        adapter._sessions["sess-1"] = session  # type: ignore[assignment]

        await adapter.send_message("sess-1", "follow up")

        assert len(session._send_calls) == 1
        assert session._send_calls[0] == "follow up"

    @pytest.mark.asyncio
    async def test_send_to_missing_session(self, adapter: CopilotAdapter) -> None:
        with pytest.raises(copilot_steer.NativeDeliveryError, match="no longer live") as failure:
            await adapter.send_message("nonexistent", "hello")

        assert failure.value.uncertain is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize("error_type", [_FakeJsonRpcError, _FakeProcessExitedError, ConnectionError])
    async def test_ambient_send_failure_logs_and_reports_delivery_outcome(self, adapter, error_type):
        session = _FakeCopilotSession()
        session.send = AsyncMock(side_effect=error_type("Transport failed"))
        adapter._sessions["sess-1"] = session
        with (
            patch("backend.services.copilot_adapter._adapter.log.warning") as warning,
            pytest.raises(copilot_steer.NativeDeliveryError) as failure,
        ):
            await adapter.send_message("sess-1", "Follow-up")
        assert failure.value.uncertain is (error_type is not _FakeJsonRpcError)
        warning.assert_called_once_with("copilot_send_message_failed", session_id="sess-1", exc_info=True)


# ---------------------------------------------------------------------------
# Tests: abort_session
# ---------------------------------------------------------------------------


class TestAbortSession:
    @pytest.mark.asyncio
    async def test_abort_existing_session(self, adapter: CopilotAdapter) -> None:
        session = _FakeCopilotSession()
        adapter._sessions["sess-1"] = session  # type: ignore[assignment]  # type: ignore[assignment]
        adapter._queues["sess-1"] = asyncio.Queue()
        adapter._session_to_job["sess-1"] = "job-1"

        await adapter.abort_session("sess-1")

        assert session._aborted
        assert "sess-1" not in adapter._sessions

    @pytest.mark.asyncio
    async def test_abort_missing_session(self, adapter: CopilotAdapter) -> None:
        await adapter.abort_session("nonexistent")  # should not raise

    @pytest.mark.asyncio
    async def test_abort_handles_exception(self, adapter: CopilotAdapter) -> None:
        session = MagicMock()
        session.abort = AsyncMock(side_effect=_FakeProcessExitedError("abort fail"))
        adapter._sessions["sess-1"] = session

        await adapter.abort_session("sess-1")

        assert "sess-1" not in adapter._sessions


# ---------------------------------------------------------------------------
# Tests: create_session (SDK event callback / _on_event)
# ---------------------------------------------------------------------------


class TestCreateSession:
    async def test_deferred_attempt_does_not_send_until_explicit_dispatch(self, adapter) -> None:
        client, session = TestRuntimeContract._client()
        with patch("backend.services.copilot_adapter._adapter.create_copilot_client", return_value=client):
            session_id = await adapter.create_session(_make_config(defer_start=True))
        assert session._send_calls == []
        await adapter.send_message(session_id, "pinned attempt prompt")
        assert session._send_calls == ["pinned attempt prompt"]
        await adapter.abort_session(session_id)

    @pytest.mark.asyncio
    async def test_create_session_basic(self, adapter: CopilotAdapter) -> None:
        """Verify a basic session creation wires up queue and session."""
        config = _make_config()
        fake_client = _FakeCopilotClient()

        with patch("copilot.CopilotClient", return_value=fake_client):
            session_id = await adapter.create_session(config)

        assert session_id in adapter._queues
        assert session_id in adapter._sessions
        assert adapter._session_to_job[session_id] == "job-1"

    @pytest.mark.asyncio
    async def test_create_session_with_model(self, adapter: CopilotAdapter) -> None:
        config = _make_config(model="gpt-4o")
        fake_client = _FakeCopilotClient()

        with patch("copilot.CopilotClient", return_value=fake_client):
            session_id = await adapter.create_session(config)

        assert session_id  # just verify it returned successfully

    @pytest.mark.asyncio
    async def test_create_session_resume(self, adapter: CopilotAdapter) -> None:
        config = _make_config(resume_sdk_session_id="prev-sdk-session")
        fake_client = _FakeCopilotClient()

        with patch("copilot.CopilotClient", return_value=fake_client):
            session_id = await adapter.create_session(config)

        assert session_id == "prev-sdk-session"

    @pytest.mark.asyncio
    async def test_create_session_resume_fallback_on_failure(self, adapter: CopilotAdapter) -> None:
        """When resume fails, should fall back to creating a new session."""
        config = _make_config(resume_sdk_session_id="stale-session")

        class _FailingResumeClient(_FakeCopilotClient):
            async def resume_session(self, session_id: str, **kwargs: Any) -> _FakeCopilotSession:
                raise _FakeJsonRpcError("session expired")

        fake_client = _FailingResumeClient()

        with patch("copilot.CopilotClient", return_value=fake_client):
            session_id = await adapter.create_session(config)

        # Fell back to create_session, so ID won't match the resume ID
        assert session_id in adapter._sessions

    @pytest.mark.asyncio
    @pytest.mark.parametrize("error_type", [ConnectionError, asyncio.CancelledError])
    async def test_scout_creation_failure_stops_unregistered_client(
        self, adapter: CopilotAdapter, error_type: type[BaseException]
    ) -> None:
        client = _FakeCopilotClient()
        client.create_session = AsyncMock(side_effect=error_type())
        client.stop = AsyncMock()
        with patch("copilot.CopilotClient", return_value=client), pytest.raises(error_type):
            await adapter.create_session(_make_config(session_kind="preflight"))

        client.stop.assert_awaited_once()
        assert not adapter._sessions
        assert not adapter._clients

    @pytest.mark.asyncio
    async def test_create_session_send_failure_cleans_up(self, adapter: CopilotAdapter) -> None:
        config = _make_config()

        class _FailingSendSession(_FakeCopilotSession):
            async def send(self, payload: Any, **kwargs: Any) -> None:
                raise RuntimeError("send failed")

        class _FailClient(_FakeCopilotClient):
            async def create_session(self, **kwargs: Any) -> _FailingSendSession:
                return _FailingSendSession()

        with (
            patch("copilot.CopilotClient", return_value=_FailClient()),
            pytest.raises(RuntimeError, match="send failed"),
        ):
            await adapter.create_session(config)

        assert len(adapter._sessions) == 0


# ---------------------------------------------------------------------------
# Tests: SDK event translation (_on_event callback)
# ---------------------------------------------------------------------------


class TestOnEventCallback:
    """Tests the _on_event closure created inside create_session.

    We invoke create_session with a fake client, capture the session/queue,
    and fire SDK events through the callback to verify translation.

    The callback now uses create_task, so we must yield to the event loop
    after firing events to let processing complete.
    """

    @pytest.mark.asyncio
    async def _setup_session(
        self,
        adapter: CopilotAdapter,
        config: SessionConfig | None = None,
    ) -> tuple[str, asyncio.Queue[SessionEvent | None], Any]:
        """Create a session and return (session_id, queue, fake_session)."""
        config = config or _make_config()
        fake_client = _FakeCopilotClient()

        with patch("copilot.CopilotClient", return_value=fake_client):
            session_id = await adapter.create_session(config)

        queue = adapter._queues[session_id]
        session = adapter._sessions[session_id]
        # Prevent pipeline DB writes from failing (no session_factory in tests)
        adapter._schedule_db_write = lambda coro: coro.close()
        return session_id, queue, session

    async def _fire(self, session: Any, event: _FakeSdkSessionEvent) -> None:
        """Fire an SDK event and yield to let the pipeline task execute."""
        session.fire_event(event)
        await asyncio.sleep(0)

    def _drain_queue(self, q: asyncio.Queue[SessionEvent | None]) -> list[SessionEvent]:
        events: list[SessionEvent] = []
        while not q.empty():
            e = q.get_nowait()
            if e is not None:
                events.append(e)
        return events

    @pytest.mark.asyncio
    async def test_assistant_message_emits_transcript(self, adapter: CopilotAdapter) -> None:
        sid, queue, session = await self._setup_session(adapter)

        data = _FakeEventData(content="Hello from agent", title=None, turn_id=None)
        await self._fire(session, _FakeSdkSessionEvent("assistant.message", data))

        events = self._drain_queue(queue)
        transcripts = [e for e in events if e.kind in TRANSCRIPT_KINDS]
        assert len(transcripts) == 1
        assert transcripts[0].kind == EventKind.message_assistant
        assert transcripts[0].payload["content"] == "Hello from agent"

    @pytest.mark.asyncio
    async def test_empty_assistant_message_skipped(self, adapter: CopilotAdapter) -> None:
        sid, queue, session = await self._setup_session(adapter)

        data = _FakeEventData(content="   ", title=None, turn_id=None)
        await self._fire(session, _FakeSdkSessionEvent("assistant.message", data))

        events = self._drain_queue(queue)
        transcripts = [e for e in events if e.kind in TRANSCRIPT_KINDS]
        assert len(transcripts) == 0

    @pytest.mark.asyncio
    async def test_user_message_emits_transcript(self, adapter: CopilotAdapter) -> None:
        sid, queue, session = await self._setup_session(adapter)

        data = _FakeEventData(content="user says hi", message=None)
        await self._fire(session, _FakeSdkSessionEvent("user.message", data))

        events = self._drain_queue(queue)
        transcripts = [e for e in events if e.kind in TRANSCRIPT_KINDS]
        assert len(transcripts) == 1
        assert transcripts[0].kind == EventKind.message_user

    async def test_peer_echo_is_suppressed_before_recipe_consumption_and_scoped_to_native_session(self, adapter):
        target_id, target_queue, target = await self._setup_session(adapter, _make_config(job_id="recipe-job"))
        sibling_id, sibling_queue, sibling = await self._setup_session(adapter, _make_config(job_id="recipe-job"))
        envelope = '{"messageId":"peer-note","content":"peer context"}'
        await adapter.send_peer_message(target_id, envelope)
        await self._fire(sibling, _FakeSdkSessionEvent("user.message", _FakeEventData(content=envelope)))
        await self._fire(target, _FakeSdkSessionEvent("user.message", _FakeEventData(content=envelope)))
        assert not [event for event in self._drain_queue(target_queue) if event.kind == EventKind.message_user]
        sibling_messages = [event for event in self._drain_queue(sibling_queue) if event.kind == EventKind.message_user]
        assert len(sibling_messages) == 1
        assert sibling_messages[0].payload["content"] == envelope
        assert target_id not in adapter._peer_echo_suppress

        await self._fire(target, _FakeSdkSessionEvent("user.message", _FakeEventData(content="Operator follow-up")))
        assert [event.payload["content"] for event in self._drain_queue(target_queue)] == ["Operator follow-up"]
        target.send = AsyncMock(side_effect=TimeoutError("delivery uncertain"))
        with pytest.raises(TimeoutError):
            await adapter.send_peer_message(target_id, "uncertain peer context")
        assert adapter._peer_echo_suppress[target_id] == {"uncertain peer context"}
        await adapter.abort_session(target_id)
        await adapter.abort_session(sibling_id)
        assert not adapter._peer_echo_suppress

    @pytest.mark.asyncio
    async def test_system_notification_user_message_skipped(self, adapter: CopilotAdapter) -> None:
        sid, queue, session = await self._setup_session(adapter)

        data = _FakeEventData(content="<system_notification>done</system_notification>", message=None)
        await self._fire(session, _FakeSdkSessionEvent("user.message", data))

        events = self._drain_queue(queue)
        transcripts = [e for e in events if e.kind in TRANSCRIPT_KINDS]
        assert len(transcripts) == 0

    @pytest.mark.asyncio
    async def test_task_complete_emits_done(self, adapter: CopilotAdapter) -> None:
        sid, queue, session = await self._setup_session(adapter)

        data = _FakeEventData()
        await self._fire(session, _FakeSdkSessionEvent("session.task_complete", data))

        all_items = []
        while not queue.empty():
            all_items.append(queue.get_nowait())
        assert None in all_items

    @pytest.mark.asyncio
    async def test_session_error_emits_error_and_sentinel(self, adapter: CopilotAdapter) -> None:
        sid, queue, session = await self._setup_session(adapter)

        data = _FakeEventData()
        await self._fire(session, _FakeSdkSessionEvent("session.error", data))

        # Drain including None sentinel
        all_items = []
        while not queue.empty():
            all_items.append(queue.get_nowait())

        real_events = [e for e in all_items if e is not None]
        error_events = [e for e in real_events if e.kind == EventKind.job_failed]
        assert len(error_events) == 1
        # Sentinel should be present
        assert None in all_items

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("answered", "error_kwargs", "fails"),
        [
            (True, {"error_type": "query"}, False),
            (False, {"error_type": "query"}, True),
            (True, {"error_type": "query", "status_code": 402}, True),
            (True, {"error_type": "server"}, True),
        ],
    )
    async def test_followup_without_response_keeps_completed_answer(
        self, adapter: CopilotAdapter, answered: bool, error_kwargs: dict[str, Any], fails: bool
    ) -> None:
        sid, queue, session = await self._setup_session(adapter)
        if answered:
            await self._fire(session, _FakeSdkSessionEvent("assistant.message", _FakeEventData(content="Summary")))
            await self._fire(session, _FakeSdkSessionEvent("user.message", _FakeEventData(content="Peer note")))
        await self._fire(session, _FakeSdkSessionEvent("assistant.message", _FakeEventData(content="")))
        error = _FakeEventData(message="No response was returned. Send your message again to retry.", **error_kwargs)
        await self._fire(session, _FakeSdkSessionEvent("session.error", error))

        all_items = []
        while not queue.empty():
            all_items.append(queue.get_nowait())
        failures = [e for e in all_items if e is not None and e.kind == EventKind.job_failed]
        assert len(failures) == (1 if fails else 0)
        assert None in all_items
        assert sid not in adapter._followup_sessions

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("error_kwargs", "expected"),
        [
            (
                {"error_type": "authentication", "status_code": 401},
                {"message": "Session failed for the selected Copilot credential"},
            ),
            ({"error_type": "server"}, {"message": "Copilot session failed", "error_type": "server"}),
        ],
    )
    async def test_explicit_account_session_error_masks_provider_message(
        self, adapter: CopilotAdapter, error_kwargs: dict[str, Any], expected: dict[str, str]
    ) -> None:
        sid, queue, _session = await self._setup_session(adapter)
        error = _FakeEventData(message="provider detail token=SECRET_VALUE", **error_kwargs)

        await adapter._process_sdk_event_inner(
            _FakeSdkSessionEvent("session.error", error),
            sid,
            "job-1",
            "gpt-4o",
            [False],
            queue,
            explicit_account=True,
        )

        failures = self._drain_queue(queue)
        assert [e.payload for e in failures if e.kind == EventKind.job_failed] == [expected]

    @pytest.mark.asyncio
    async def test_session_idle_emits_done(self, adapter: CopilotAdapter) -> None:
        sid, queue, session = await self._setup_session(adapter)

        data = _FakeEventData()
        await self._fire(session, _FakeSdkSessionEvent("session.idle", data))

        all_items = []
        while not queue.empty():
            all_items.append(queue.get_nowait())
        assert None in all_items

    @pytest.mark.asyncio
    async def test_session_shutdown_emits_done(self, adapter: CopilotAdapter) -> None:
        sid, queue, session = await self._setup_session(adapter)

        data = _FakeEventData(_total_premium_requests=None)
        await self._fire(session, _FakeSdkSessionEvent("session.shutdown", data))

        all_items = []
        while not queue.empty():
            all_items.append(queue.get_nowait())
        assert None in all_items

    @pytest.mark.asyncio
    async def test_file_changed_emits_file_changed(self, adapter: CopilotAdapter) -> None:
        sid, queue, session = await self._setup_session(adapter)

        data = _FakeEventData(file_path="/tmp/workspace/main.py")
        await self._fire(session, _FakeSdkSessionEvent("session.workspace_file_changed", data))

        events = self._drain_queue(queue)
        fc = [e for e in events if e.kind == EventKind.file_edited]
        assert len(fc) == 1

    @pytest.mark.asyncio
    async def test_subagent_lifecycle_maps_to_agent_events(self, adapter: CopilotAdapter) -> None:
        from datetime import timedelta

        sid, queue, session = await self._setup_session(adapter)

        started = _FakeEventData(
            tool_call_id="call-1",
            agent_name="explore",
            agent_display_name="Explorer",
            agent_description="Reads code",
            parent_id="call-0",
        )
        await self._fire(session, _FakeSdkSessionEvent("subagent.started", started))
        await self._fire(
            session,
            _FakeSdkSessionEvent(
                "subagent.completed", _FakeEventData(tool_call_id="call-1", duration=timedelta(seconds=2))
            ),
        )
        await self._fire(
            session,
            _FakeSdkSessionEvent("subagent.failed", _FakeEventData(tool_call_id="call-2", error="boom")),
        )
        await self._fire(session, _FakeSdkSessionEvent("subagent.started", _FakeEventData(agent_name="no-id")))

        agent_kinds = {EventKind.agent_spawned, EventKind.agent_completed, EventKind.agent_failed}
        events = [e for e in self._drain_queue(queue) if e.kind in agent_kinds]
        assert [e.kind for e in events] == [EventKind.agent_spawned, EventKind.agent_completed, EventKind.agent_failed]
        assert events[0].payload["agent_id"] == "call-1"
        assert events[0].payload["parent_agent_id"] == "call-0"
        assert events[0].payload["name"] == "Explorer"
        assert events[0].payload["description"] == "Reads code"
        assert events[1].payload["duration_ms"] == 2000
        assert events[2].payload["agent_id"] == "call-2"
        assert events[2].payload["error"] == "boom"

    @pytest.mark.asyncio
    async def test_unknown_event_type_ignored(self, adapter: CopilotAdapter) -> None:
        sid, queue, session = await self._setup_session(adapter)

        data = _FakeEventData()
        await self._fire(session, _FakeSdkSessionEvent("internal.something", data))

        events = self._drain_queue(queue)
        # Only log events (from tool started etc.) might appear, no mapped event
        mapped = [e for e in events if e.kind in TRANSCRIPT_KINDS or e.kind == EventKind.job_failed]
        assert len(mapped) == 0

    @pytest.mark.asyncio
    async def test_reasoning_delta_emits_reasoning_delta(self, adapter: CopilotAdapter) -> None:
        sid, queue, session = await self._setup_session(adapter)

        data = _FakeEventData(delta_content="Let me think...", turn_id=None)
        await self._fire(session, _FakeSdkSessionEvent("assistant.reasoning_delta", data))

        events = self._drain_queue(queue)
        transcripts = [e for e in events if e.kind in TRANSCRIPT_KINDS]
        assert len(transcripts) == 1
        assert transcripts[0].kind == EventKind.llm_reasoning_chunk
        assert transcripts[0].metadata.partial is True
        assert transcripts[0].payload["content"] == "Let me think..."

    @pytest.mark.asyncio
    async def test_empty_reasoning_delta_skipped(self, adapter: CopilotAdapter) -> None:
        sid, queue, session = await self._setup_session(adapter)

        data = _FakeEventData(delta_content="", turn_id=None)
        await self._fire(session, _FakeSdkSessionEvent("assistant.reasoning_delta", data))

        events = self._drain_queue(queue)
        transcripts = [e for e in events if e.kind in TRANSCRIPT_KINDS]
        assert len(transcripts) == 0

    @pytest.mark.asyncio
    async def test_reasoning_emits_reasoning(self, adapter: CopilotAdapter) -> None:
        sid, queue, session = await self._setup_session(adapter)

        data = _FakeEventData(content="Full reasoning block", reasoning_text=None, turn_id=None)
        await self._fire(session, _FakeSdkSessionEvent("assistant.reasoning", data))

        events = self._drain_queue(queue)
        transcripts = [e for e in events if e.kind in TRANSCRIPT_KINDS]
        assert len(transcripts) == 1
        assert transcripts[0].kind == EventKind.llm_reasoning_chunk
        assert transcripts[0].metadata.partial is False
        assert transcripts[0].payload["content"] == "Full reasoning block"


# ---------------------------------------------------------------------------
# Tests: SDK event telemetry extraction
# ---------------------------------------------------------------------------


class TestEventTelemetry:
    @pytest.mark.asyncio
    async def _setup_session_with_job(
        self,
        adapter: CopilotAdapter,
    ) -> tuple[str, asyncio.Queue[SessionEvent | None], Any]:
        config = _make_config(job_id="job-tel")
        fake_client = _FakeCopilotClient()

        with patch("copilot.CopilotClient", return_value=fake_client):
            session_id = await adapter.create_session(config)

        queue = adapter._queues[session_id]
        session = adapter._sessions[session_id]
        # Prevent pipeline DB writes from failing (no session_factory in tests)
        adapter._schedule_db_write = lambda coro: coro.close()
        return session_id, queue, session

    async def _fire(self, session: Any, event: _FakeSdkSessionEvent) -> None:
        """Fire an SDK event and yield to let the pipeline task execute."""
        session.fire_event(event)
        await asyncio.sleep(0)

    def _drain_queue(self, q: asyncio.Queue[SessionEvent | None]) -> list[SessionEvent]:
        events: list[SessionEvent] = []
        while not q.empty():
            e = q.get_nowait()
            if e is not None:
                events.append(e)
        return events

    @pytest.mark.asyncio
    async def test_assistant_usage_records_llm_usage(self, adapter: CopilotAdapter) -> None:
        sid, queue, session = await self._setup_session_with_job(adapter)

        data = _FakeEventData(
            model="gpt-4o",
            input_tokens=100,
            output_tokens=50,
            cache_read_tokens=10,
            cache_write_tokens=5,
            cost=0.002,
            duration=timedelta(milliseconds=1500),
            quota_snapshots=None,
        )

        await self._fire(session, _FakeSdkSessionEvent("assistant.usage", data))

        events = self._drain_queue(queue)
        usage = [e for e in events if e.kind == EventKind.telemetry_usage]
        assert len(usage) == 1
        assert {key: value for key, value in usage[0].payload.items() if key != "native_usage"} == {
            "model": "gpt-4o",
            "input_tokens": 100,
            "output_tokens": 50,
            "cache_read_tokens": 10,
            "cache_write_tokens": 5,
            "copilot_cost_unit": 0.002,
            "duration_ms": 1500.0,
            "is_subagent": False,
            "advance_turn": True,
            "num_turns": 1,
        }
        native = usage[0].payload["native_usage"]
        assert {item["unit"]: item["amount"] for item in native} == {
            "input_tokens": "100",
            "output_tokens": "50",
            "cache_read_tokens": "10",
            "cache_write_tokens": "5",
            "copilot_cost_unit": "0.002",
        }
        assert all(item["currency"] is None and not item["verified"] for item in native)

    @pytest.mark.asyncio
    async def test_assistant_usage_model_mismatch(self, adapter: CopilotAdapter) -> None:
        config = _make_config(job_id="job-mismatch", model="gpt-4o")
        fake_client = _FakeCopilotClient()

        with patch("copilot.CopilotClient", return_value=fake_client):
            session_id = await adapter.create_session(config)

        queue = adapter._queues[session_id]
        session = adapter._sessions[session_id]
        adapter._schedule_db_write = lambda coro: coro.close()

        data = _FakeEventData(
            model="gpt-3.5-turbo",
            input_tokens=10,
            output_tokens=5,
            cache_read_tokens=0,
            cache_write_tokens=0,
            cost=0.0001,
            duration=timedelta(milliseconds=100),
            quota_snapshots=None,
        )

        await self._fire(session, _FakeSdkSessionEvent("assistant.usage", data))

        events = []
        while not queue.empty():
            e = queue.get_nowait()
            if e is not None:
                events.append(e)

        downgraded = [e for e in events if e.kind == EventKind.model_downgraded]
        assert len(downgraded) == 1
        assert downgraded[0].payload["requested_model"] == "gpt-4o"
        assert downgraded[0].payload["actual_model"] == "gpt-3.5-turbo"

    @pytest.mark.asyncio
    async def test_assistant_usage_model_match(self, adapter: CopilotAdapter) -> None:
        config = _make_config(job_id="job-match", model="gpt-4o")
        fake_client = _FakeCopilotClient()

        with patch("copilot.CopilotClient", return_value=fake_client):
            session_id = await adapter.create_session(config)

        queue = adapter._queues[session_id]
        session = adapter._sessions[session_id]
        adapter._schedule_db_write = lambda coro: coro.close()

        data = _FakeEventData(
            model="gpt-4o",
            input_tokens=10,
            output_tokens=5,
            cache_read_tokens=0,
            cache_write_tokens=0,
            cost=0.001,
            duration=timedelta(milliseconds=200),
            quota_snapshots=None,
        )

        await self._fire(session, _FakeSdkSessionEvent("assistant.usage", data))

        events = []
        while not queue.empty():
            e = queue.get_nowait()
            if e is not None:
                events.append(e)

        downgraded = [e for e in events if e.kind == EventKind.model_downgraded]
        assert len(downgraded) == 0

    @pytest.mark.asyncio
    async def test_tool_execution_start_and_complete(self, adapter: CopilotAdapter) -> None:
        sid, queue, session = await self._setup_session_with_job(adapter)

        start_data = _FakeEventData(
            tool_call_id="tc-1",
            tool_name="bash",
            mcp_tool_name=None,
            mcp_server_name=None,
            arguments={"command": "ls"},
            turn_id="t1",
            intention=None,
            tool_title=None,
        )

        await self._fire(session, _FakeSdkSessionEvent("tool.execution_start", start_data))

        buffered = adapter._tool_buf[sid, "tc-1"]
        assert buffered.get("tool_name") == "bash"

        result_obj = SimpleNamespace(content=[SimpleNamespace(text="file1.py")])
        complete_data = _FakeEventData(
            tool_call_id="tc-1",
            tool_name="bash",
            mcp_tool_name=None,
            success=True,
            result=result_obj,
            partial_output=None,
            turn_id="t1",
        )
        await self._fire(session, _FakeSdkSessionEvent("tool.execution_complete", complete_data))

        events = self._drain_queue(queue)
        completed = [e for e in events if e.kind == EventKind.tool_call_completed]
        assert len(completed) == 1
        assert completed[0].payload["tool_name"] == "bash"
        assert completed[0].metadata.duration_ms is not None

    @pytest.mark.asyncio
    @patch("backend.services.tool_formatters.format_tool_display", return_value="bash: ls")
    async def test_tool_execution_complete_emits_transcript(self, mock_fmt: MagicMock, adapter: CopilotAdapter) -> None:
        sid, queue, session = await self._setup_session_with_job(adapter)

        # Fire tool start first to buffer metadata
        start_data = _FakeEventData(
            tool_call_id="tc-2",
            tool_name="bash",
            mcp_tool_name=None,
            mcp_server_name=None,
            arguments={"command": "ls"},
            turn_id="t1",
            intention=None,
            tool_title=None,
        )
        await self._fire(session, _FakeSdkSessionEvent("tool.execution_start", start_data))

        result_obj = SimpleNamespace(content=[SimpleNamespace(text="output")])
        complete_data = _FakeEventData(
            tool_call_id="tc-2",
            tool_name="bash",
            mcp_tool_name=None,
            success=True,
            result=result_obj,
            partial_output=None,
            turn_id="t1",
        )

        await self._fire(session, _FakeSdkSessionEvent("tool.execution_complete", complete_data))

        events = self._drain_queue(queue)

        transcripts = [e for e in events if e.kind == EventKind.tool_call_completed]
        assert len(transcripts) == 1
        assert transcripts[0].payload["tool_name"] == "bash"
        assert transcripts[0].payload["success"] is True

    @pytest.mark.asyncio
    async def test_report_intent_tool_emits_tf_tool_events(self, adapter: CopilotAdapter) -> None:
        """report_intent is emitted as TF tool events for the processor to handle."""
        sid, queue, session = await self._setup_session_with_job(adapter)

        # Fire tool start for report_intent
        start_data = _FakeEventData(
            tool_call_id="tc-ri",
            tool_name="report_intent",
            mcp_tool_name=None,
            mcp_server_name=None,
            arguments={"intent": "testing"},
            turn_id="t1",
            intention=None,
            tool_title=None,
        )
        await self._fire(session, _FakeSdkSessionEvent("tool.execution_start", start_data))

        complete_data = _FakeEventData(
            tool_call_id="tc-ri",
            tool_name="report_intent",
            mcp_tool_name=None,
            success=True,
            result=None,
            partial_output=None,
            turn_id="t1",
        )

        await self._fire(session, _FakeSdkSessionEvent("tool.execution_complete", complete_data))

        events = self._drain_queue(queue)

        completed = [e for e in events if e.kind == EventKind.tool_call_completed]
        assert len(completed) == 1
        assert completed[0].payload["tool_name"] == "report_intent"
        assert completed[0].payload["arguments"] == {"intent": "testing"}

    @pytest.mark.asyncio
    async def test_context_changed(self, adapter: CopilotAdapter) -> None:
        sid, queue, session = await self._setup_session_with_job(adapter)

        data = _FakeEventData(current_tokens=5000)

        with patch("backend.services.analytics.telemetry.context_tokens_gauge") as mock_gauge:
            await self._fire(session, _FakeSdkSessionEvent("session.usage_info", data))

            mock_gauge.set.assert_called_once_with(5000, {"job_id": "job-tel", "sdk": "copilot"})

    @pytest.mark.asyncio
    async def test_compaction_complete(self, adapter: CopilotAdapter) -> None:
        sid, queue, session = await self._setup_session_with_job(adapter)

        data = _FakeEventData(pre_compaction_tokens=10000, post_compaction_tokens=3000)

        with (
            patch("backend.services.analytics.telemetry.compactions_counter") as mock_comp,
            patch("backend.services.analytics.telemetry.tokens_compacted") as mock_tc,
            patch("backend.services.analytics.telemetry.context_tokens_gauge") as mock_ctx,
        ):
            await self._fire(session, _FakeSdkSessionEvent("session.compaction_complete", data))

            mock_comp.add.assert_called_once_with(1, {"job_id": "job-tel", "sdk": "copilot"})
            mock_tc.add.assert_called_once_with(7000, {"job_id": "job-tel", "sdk": "copilot"})
            # Also records a context change for the post-compaction token count
            mock_ctx.set.assert_called_with(3000, {"job_id": "job-tel", "sdk": "copilot"})

    @pytest.mark.asyncio
    async def test_session_truncation(self, adapter: CopilotAdapter) -> None:
        sid, queue, session = await self._setup_session_with_job(adapter)

        data = _FakeEventData(token_limit=128000)

        with patch("backend.services.analytics.telemetry.context_window_gauge") as mock_gauge:
            await self._fire(session, _FakeSdkSessionEvent("session.truncation", data))

            mock_gauge.set.assert_called_once_with(128000, {"job_id": "job-tel", "sdk": "copilot"})

    @pytest.mark.asyncio
    async def test_session_model_change(self, adapter: CopilotAdapter) -> None:
        sid, queue, session = await self._setup_session_with_job(adapter)

        data = _FakeEventData(new_model="gpt-4o-mini")

        await self._fire(session, _FakeSdkSessionEvent("session.model_change", data))

        # Model change is tracked on the adapter
        assert adapter._job_main_models.get("job-tel") == "gpt-4o-mini"

    @pytest.mark.asyncio
    async def test_assistant_message_records_telemetry(self, adapter: CopilotAdapter) -> None:
        sid, queue, session = await self._setup_session_with_job(adapter)

        data = _FakeEventData(content="hello", title=None, turn_id=None)

        await self._fire(session, _FakeSdkSessionEvent("assistant.message", data))

        events = self._drain_queue(queue)
        assert any(e.kind == EventKind.message_assistant and e.payload["content"] == "hello" for e in events)

    @pytest.mark.asyncio
    async def test_user_message_records_telemetry(self, adapter: CopilotAdapter) -> None:
        sid, queue, session = await self._setup_session_with_job(adapter)

        data = _FakeEventData(content="user prompt", message=None)

        await self._fire(session, _FakeSdkSessionEvent("user.message", data))

        events = self._drain_queue(queue)
        assert any(e.kind == EventKind.message_user and e.payload["content"] == "user prompt" for e in events)


# ---------------------------------------------------------------------------
# Tests: Log event emission from SDK events
# ---------------------------------------------------------------------------


class TestTfEventEmission:
    @pytest.mark.asyncio
    async def _setup_session(self, adapter: CopilotAdapter) -> tuple[str, asyncio.Queue[SessionEvent | None], Any]:
        config = _make_config(job_id="job-log")
        fake_client = _FakeCopilotClient()

        with patch("copilot.CopilotClient", return_value=fake_client):
            session_id = await adapter.create_session(config)

        # Prevent pipeline DB writes from failing
        adapter._schedule_db_write = lambda coro: coro.close()
        return session_id, adapter._queues[session_id], adapter._sessions[session_id]

    async def _fire(self, session: Any, event: _FakeSdkSessionEvent) -> None:
        """Fire an SDK event and yield to let the pipeline task execute."""
        session.fire_event(event)
        await asyncio.sleep(0)

    def _drain_queue(self, q: asyncio.Queue[SessionEvent | None]) -> list[SessionEvent]:
        events: list[SessionEvent] = []
        while not q.empty():
            e = q.get_nowait()
            if e is not None:
                events.append(e)
        return events

    @pytest.mark.asyncio
    async def test_tool_start_emits_tf_event(self, adapter: CopilotAdapter) -> None:
        sid, queue, session = await self._setup_session(adapter)

        data = _FakeEventData(
            tool_call_id="tc-1",
            tool_name="bash",
            mcp_tool_name=None,
            mcp_server_name=None,
            arguments=None,
            turn_id=None,
            intention=None,
            tool_title=None,
        )

        await self._fire(session, _FakeSdkSessionEvent("tool.execution_start", data))

        events = self._drain_queue(queue)
        started = [e for e in events if e.kind == EventKind.tool_call_started]
        assert len(started) == 1
        assert started[0].payload["tool_name"] == "bash"

    @pytest.mark.asyncio
    async def test_tool_complete_emits_tf_event(self, adapter: CopilotAdapter) -> None:
        sid, queue, session = await self._setup_session(adapter)

        # Fire tool start first to buffer metadata
        start_data = _FakeEventData(
            tool_call_id="tc-log",
            tool_name="grep",
            mcp_tool_name=None,
            mcp_server_name=None,
            arguments=None,
            turn_id=None,
            intention=None,
            tool_title=None,
        )
        await self._fire(session, _FakeSdkSessionEvent("tool.execution_start", start_data))

        data = _FakeEventData(
            tool_call_id="tc-log",
            tool_name="grep",
            mcp_tool_name=None,
            success=True,
            result=None,
            partial_output=None,
            turn_id=None,
        )

        await self._fire(session, _FakeSdkSessionEvent("tool.execution_complete", data))

        events = self._drain_queue(queue)
        completed = [e for e in events if e.kind == EventKind.tool_call_completed]
        assert len(completed) == 1
        assert completed[0].payload["tool_name"] == "grep"
        assert completed[0].payload["success"] is True

    @pytest.mark.asyncio
    async def test_tool_complete_failed_emits_unsuccessful_tf_event(self, adapter: CopilotAdapter) -> None:
        sid, queue, session = await self._setup_session(adapter)

        # Fire tool start first to buffer metadata
        start_data = _FakeEventData(
            tool_call_id="tc-fail",
            tool_name="bash",
            mcp_tool_name=None,
            mcp_server_name=None,
            arguments=None,
            turn_id=None,
            intention=None,
            tool_title=None,
        )
        await self._fire(session, _FakeSdkSessionEvent("tool.execution_start", start_data))

        data = _FakeEventData(
            tool_call_id="tc-fail",
            tool_name="bash",
            mcp_tool_name=None,
            success=False,
            result=None,
            partial_output=None,
            turn_id=None,
        )

        await self._fire(session, _FakeSdkSessionEvent("tool.execution_complete", data))

        events = self._drain_queue(queue)
        completed = [e for e in events if e.kind == EventKind.tool_call_completed]
        assert len(completed) == 1
        assert completed[0].payload["success"] is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize("cost", [None, 0, 0.01])
    async def test_assistant_usage_emits_tf_usage_event(self, adapter: CopilotAdapter, cost) -> None:
        sid, queue, session = await self._setup_session(adapter)

        data = _FakeEventData(
            model="gpt-4o",
            input_tokens=100,
            output_tokens=50,
            cache_read_tokens=0,
            cache_write_tokens=0,
            cost=cost,
            duration=timedelta(milliseconds=500),
            quota_snapshots=None,
        )

        await self._fire(session, _FakeSdkSessionEvent("assistant.usage", data))

        events = self._drain_queue(queue)
        usage = [e for e in events if e.kind == EventKind.telemetry_usage]
        assert len(usage) == 1
        assert usage[0].payload["model"] == "gpt-4o"
        assert "cost_usd" not in usage[0].payload
        assert usage[0].payload["copilot_cost_unit"] == cost
        costs = [item for item in usage[0].payload["native_usage"] if item["unit"] == "copilot_cost_unit"]
        assert len(costs) == int(cost is not None)
        if costs:
            assert float(costs[0]["amount"]) == cost
            assert costs[0]["currency"] is None and costs[0]["verified"] is False

    @pytest.mark.asyncio
    async def test_assistant_usage_model_mismatch_emits_downgrade_event(self, adapter: CopilotAdapter) -> None:
        config = _make_config(job_id="job-mm-log", model="gpt-4o")
        fake_client = _FakeCopilotClient()

        with patch("copilot.CopilotClient", return_value=fake_client):
            session_id = await adapter.create_session(config)

        queue = adapter._queues[session_id]
        session = adapter._sessions[session_id]
        adapter._schedule_db_write = lambda coro: coro.close()

        data = _FakeEventData(
            model="gpt-3.5-turbo",
            input_tokens=10,
            output_tokens=5,
            cache_read_tokens=0,
            cache_write_tokens=0,
            cost=0.001,
            duration=timedelta(milliseconds=100),
            quota_snapshots=None,
        )

        await self._fire(session, _FakeSdkSessionEvent("assistant.usage", data))

        events = []
        while not queue.empty():
            e = queue.get_nowait()
            if e is not None:
                events.append(e)

        downgraded = [e for e in events if e.kind == EventKind.model_downgraded]
        assert len(downgraded) == 1

    @pytest.mark.asyncio
    async def test_compaction_log(self, adapter: CopilotAdapter) -> None:
        sid, queue, session = await self._setup_session(adapter)

        data = _FakeEventData(pre_compaction_tokens=8000, post_compaction_tokens=2000)

        await self._fire(session, _FakeSdkSessionEvent("session.compaction_complete", data))

        events = self._drain_queue(queue)
        log_events = [e for e in events if e.kind == EventKind.log_line_emitted]
        assert any("compacted" in e.payload.get("message", "").lower() for e in log_events)

    @pytest.mark.asyncio
    async def test_model_change_log(self, adapter: CopilotAdapter) -> None:
        sid, queue, session = await self._setup_session(adapter)

        data = _FakeEventData(new_model="gpt-4o-mini")

        await self._fire(session, _FakeSdkSessionEvent("session.model_change", data))

        events = self._drain_queue(queue)
        log_events = [e for e in events if e.kind == EventKind.log_line_emitted]
        assert any("Model changed" in e.payload.get("message", "") for e in log_events)

    @pytest.mark.asyncio
    async def test_mcp_tool_name_uses_server_prefix(self, adapter: CopilotAdapter) -> None:
        """MCP tools should emit server/tool_name as their TF tool name."""
        sid, queue, session = await self._setup_session(adapter)

        data = _FakeEventData(
            tool_call_id="tc-mcp",
            tool_name=None,
            mcp_tool_name="search_code",
            mcp_server_name="github",
            arguments=None,
            turn_id=None,
            intention=None,
            tool_title=None,
        )

        await self._fire(session, _FakeSdkSessionEvent("tool.execution_start", data))

        events = self._drain_queue(queue)
        started = [e for e in events if e.kind == EventKind.tool_call_started]
        assert len(started) == 1
        assert started[0].payload["tool_name"] == "github/search_code"

        buffered = adapter._tool_buf[sid, "tc-mcp"]
        assert buffered.get("tool_name") == "github/search_code"


# ---------------------------------------------------------------------------
# Tests: complete (single-turn)
# ---------------------------------------------------------------------------


class TestExplicitInferenceAccount:
    @pytest.mark.parametrize("phase", ["session", "startup", "completion"])
    @pytest.mark.parametrize("credential_id", ["account-a", None])
    async def test_teardown_failures_do_not_expose_explicit_or_inherited_credentials(
        self, adapter, phase, credential_id
    ):
        import traceback

        client = _FakeCopilotClient()
        client.stop = AsyncMock(side_effect=OSError("secret-teardown-sentinel"))
        client.force_stop = AsyncMock(side_effect=OSError("secret-teardown-sentinel"))
        if phase != "session":
            client.create_session = AsyncMock(side_effect=RuntimeError("secret-teardown-sentinel"))
        with (
            patch(
                "backend.services.inference_account.resolve_inference_token",
                AsyncMock(return_value="secret-teardown-sentinel"),
            ),
            patch("copilot.CopilotClient", return_value=client),
            patch("backend.services.copilot_adapter._client.log") as client_log,
            patch("backend.services.copilot_adapter._adapter.log") as adapter_log,
        ):
            try:
                with pytest.raises(Exception) as failure:
                    if phase == "completion":
                        await adapter.complete("helper")
                    else:
                        session_id = await adapter.create_session(
                            _make_config(job_id="job-a", copilot_credential_id=credential_id)
                        )
                        await adapter.abort_session(session_id)
                assert "secret-teardown-sentinel" not in "".join(traceback.format_exception(failure.value))
                assert client.force_stop.await_count > 0
                calls = client_log.mock_calls + adapter_log.mock_calls
                assert "secret-teardown-sentinel" not in str(calls)
                assert all(not call.kwargs.get("exc_info") for call in calls)
                assert any(call.args[0] == "copilot_stop_task_failed" for call in adapter_log.error.call_args_list)
            finally:
                client.stop = AsyncMock()
                await adapter.shutdown()
            assert not adapter._explicit_account_sessions

    @pytest.mark.asyncio
    @pytest.mark.parametrize("credential_id", ["account-a", None])
    @pytest.mark.parametrize("error_type", [_FakeJsonRpcError, _FakeProcessExitedError, ConnectionError])
    async def test_followup_rejection_is_safe_and_not_published(self, adapter, credential_id, error_type):
        import traceback

        from backend.services.inference_account import InferenceAccountError
        from backend.services.runtime.execution_control import ExecutionControl
        from backend.services.runtime.service import AgentSession, RuntimeService

        with (
            patch(
                "backend.services.inference_account.resolve_inference_token", AsyncMock(return_value="selected-token")
            ),
            patch("copilot.CopilotClient", return_value=_FakeCopilotClient()) as factory,
        ):
            session_id = await adapter.create_session(_make_config(job_id="job-a", copilot_credential_id=credential_id))
            sdk_session = adapter._sessions[session_id]
            sdk_session.send = AsyncMock(side_effect=error_type("Authentication rejected: selected-token"))
            target = AgentSession()
            target._adapter = adapter
            target._session_id = session_id
            runtime = MagicMock(spec=RuntimeService)
            runtime._agent_sessions = {"job-a": target}
            runtime._event_bus = AsyncMock()
            runtime._step_tracker = None
            runtime._echo_suppress = {}
            runtime._execution_control = ExecutionControl()
            runtime._session_factory = MagicMock()
            runtime._session_factory.return_value.__aenter__ = AsyncMock()
            runtime._native_executions = MagicMock()
            runtime._native_executions.for_job.return_value = []
            try:
                with (
                    patch(
                        "backend.persistence.recipe_run_repo.RecipeRunRepository.get_for_job",
                        AsyncMock(return_value=None),
                    ),
                    patch("backend.services.copilot_adapter._adapter.log.warning") as warning,
                    pytest.raises(InferenceAccountError, match="selected Copilot credential") as error,
                ):
                    await RuntimeService.send_message(runtime, "job-a", "Follow-up")
                assert "selected-token" not in "".join(traceback.format_exception(error.value))
                warning.assert_not_called()
                runtime._event_bus.publish.assert_not_awaited()
                assert not runtime._echo_suppress
                sdk_session.send.assert_awaited_once_with("Follow-up", mode="immediate")
                factory.assert_called_once_with(github_token="selected-token", use_logged_in_user=False)
            finally:
                await adapter.abort_session(session_id)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("credential_id", ["account-a", None])
    async def test_async_error_payload_is_safe_for_explicit_and_inherited_accounts(self, adapter, credential_id):
        with (
            patch(
                "backend.services.inference_account.resolve_inference_token", AsyncMock(return_value="selected-token")
            ),
            patch("copilot.CopilotClient", return_value=_FakeCopilotClient()),
        ):
            session_id = await adapter.create_session(_make_config(job_id="job-a", copilot_credential_id=credential_id))
        sdk_session = adapter._sessions[session_id]
        sdk_session.fire_event(
            _FakeSdkSessionEvent(
                "session.error",
                _FakeEventData(
                    message="Authentication failed: selected-token",
                    stack="Bearer selected-token",
                    url="https://example.invalid/?token=selected-token",
                ),
            )
        )

        async def collect():
            return [event async for event in adapter.stream_events(session_id)]

        events = await asyncio.wait_for(collect(), timeout=5)
        failures = [event for event in events if event.kind == EventKind.job_failed]
        assert len(failures) == 1
        assert failures[0].payload == {"message": "Session failed for the selected Copilot credential"}
        assert all("selected-token" not in event.model_dump_json() for event in events)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("resume", "fallback"), [(False, False), (True, False), (True, True)])
    async def test_primary_and_resume_fallback_keep_explicit_token(self, adapter, resume, fallback):
        client = _FakeCopilotClient()
        client.create_session = AsyncMock(wraps=client.create_session)
        client.resume_session = AsyncMock(
            wraps=client.resume_session,
            side_effect=_FakeJsonRpcError("not resumable") if fallback else None,
        )
        with (
            patch(
                "backend.services.inference_account.resolve_inference_token", AsyncMock(return_value="selected-token")
            ),
            patch("backend.services.copilot_adapter._peer_tools.build_peer_tools", return_value=["peer-tool-sentinel"]),
            patch("copilot.CopilotClient", return_value=client) as factory,
        ):
            session_id = await adapter.create_session(
                _make_config(
                    copilot_credential_id="account-a",
                    resume_sdk_session_id="old" if resume else None,
                )
            )
        factory.assert_called_once_with(github_token="selected-token", use_logged_in_user=False)
        if not resume or fallback:
            assert client.create_session.await_args.kwargs["github_token"] == "selected-token"
            assert client.create_session.await_args.kwargs["tools"] == ["peer-tool-sentinel"]
        else:
            client.create_session.assert_not_awaited()
        if resume:
            assert client.resume_session.await_args.kwargs["github_token"] == "selected-token"
            assert client.resume_session.await_args.kwargs["tools"] == ["peer-tool-sentinel"]
        await adapter.abort_session(session_id)

    @pytest.mark.asyncio
    async def test_missing_credential_does_not_create_sdk_client(self, adapter):
        from backend.services.inference_account import InferenceAccountError

        with (
            patch(
                "backend.services.inference_account.resolve_inference_token",
                AsyncMock(side_effect=InferenceAccountError("missing")),
            ),
            patch("copilot.CopilotClient") as factory,
            pytest.raises(InferenceAccountError),
        ):
            await adapter.complete("helper")
        factory.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("error_event", [False, True])
    async def test_completion_uses_account_and_rejects_session_auth_error(self, adapter, error_event):
        from backend.services.adapters.agent_adapter import UtilityCompletionError

        session = _FakeCopilotSession()
        client = _FakeCopilotClient()
        client.create_session = AsyncMock(return_value=session)

        def subscribe(callback):
            callback(
                _FakeSdkSessionEvent(
                    "session.error" if error_event else "assistant.message",
                    _FakeEventData(content="answer", message="selected-token"),
                )
            )
            callback(_FakeSdkSessionEvent("session.idle", _FakeEventData()))

        session.on = subscribe
        with (
            patch(
                "backend.services.inference_account.resolve_inference_token", AsyncMock(return_value="selected-token")
            ),
            patch("copilot.CopilotClient", return_value=client) as factory,
        ):
            if error_event:
                with pytest.raises(UtilityCompletionError, match="selected Copilot credential") as error:
                    await adapter.complete("helper")
                assert "selected-token" not in str(error.value)
            else:
                assert (await adapter.complete("helper")).text == "answer"
        factory.assert_called_once_with(github_token="selected-token", use_logged_in_user=False)
        assert client.create_session.await_args.kwargs["github_token"] == "selected-token"

    @pytest.mark.asyncio
    async def test_revoked_token_fails_without_ambient_retry(self, adapter):
        from backend.services.adapters.agent_adapter import UtilityCompletionError

        client = _FakeCopilotClient()
        client.create_session = AsyncMock(side_effect=_FakeJsonRpcError("selected-token"))
        with (
            patch(
                "backend.services.inference_account.resolve_inference_token", AsyncMock(return_value="selected-token")
            ),
            patch("copilot.CopilotClient", return_value=client) as factory,
            pytest.raises(UtilityCompletionError) as error,
        ):
            await adapter.complete("helper")
        factory.assert_called_once_with(github_token="selected-token", use_logged_in_user=False)
        assert client.create_session.await_count == 1
        assert "selected-token" not in str(error.value)


class TestComplete:
    @staticmethod
    def _client(session: _FakeCopilotSession) -> SimpleNamespace:
        return SimpleNamespace(
            start=AsyncMock(),
            list_models=AsyncMock(return_value=[SimpleNamespace(id="approved-model", policy=None)]),
            create_session=AsyncMock(return_value=session),
            stop=AsyncMock(),
        )

    async def test_unsupported_wire_schema_stops_before_catalog_or_inference(self, adapter):
        from backend.services.adapters.completion_context import CompletionContext, completion_context

        schema = {"type": "object", "additionalProperties": True}
        client = self._client(_FakeCopilotSession())
        with (
            patch("copilot.CopilotClient", return_value=client),
            completion_context(CompletionContext(response_schema=schema)),
            pytest.raises(agent_adapter.UtilityCompletionError) as rejected,
        ):
            await adapter.complete("fixture", model="approved-model")
        assert rejected.value.reason == "response_schema_unsupported"
        assert schema == {"type": "object", "additionalProperties": True}
        client.start.assert_not_awaited()
        client.list_models.assert_not_awaited()
        client.create_session.assert_not_awaited()
        client.stop.assert_awaited_once()

    @pytest.mark.parametrize("catalog", ["error", "missing", "ambiguous", "disabled", "unconfigured", "no-model"])
    async def test_structured_completion_rejects_unavailable_catalog_before_session_or_inference(
        self, adapter: CopilotAdapter, catalog: str
    ) -> None:
        from backend.services.adapters.completion_context import CompletionContext, completion_context

        session = _FakeCopilotSession()
        client = self._client(session)
        if catalog == "error":
            client.list_models.side_effect = OSError("Catalog metadata unavailable")
        elif catalog == "missing":
            client.list_models.return_value = []
        elif catalog == "ambiguous":
            client.list_models.return_value *= 2
        elif catalog in {"disabled", "unconfigured"}:
            client.list_models.return_value[0].policy = SimpleNamespace(state=catalog)

        async def send_and_wait(*args: Any, **kwargs: Any) -> _FakeSdkSessionEvent:
            session.fire_event(_FakeSdkSessionEvent("assistant.usage", _FakeEventData(model="approved-model")))
            return _FakeSdkSessionEvent("assistant.message", _FakeEventData(content="{}"))

        with (
            patch("copilot.CopilotClient", return_value=client),
            patch.object(
                session, "send_and_wait", side_effect=send_and_wait, create=True, new_callable=AsyncMock
            ) as sent,
            completion_context(
                CompletionContext(
                    role="assessment",
                    response_schema={
                        "type": "object",
                        "additionalProperties": False,
                    },
                )
            ),
            pytest.raises(agent_adapter.UtilityCompletionError) as rejected,
        ):
            await adapter.complete("fixture", model=None if catalog == "no-model" else "approved-model")
        assert rejected.value.reason == "model_catalog_unavailable"
        client.create_session.assert_not_awaited()
        sent.assert_not_awaited()
        client.stop.assert_awaited_once()
        assert not adapter._clients and not adapter._sessions and not adapter._queues and not adapter._opening_tasks

    @pytest.mark.parametrize("stage", ["start", "catalog", "shutdown-late-catalog", "cleanup-late-catalog"])
    async def test_structured_catalog_cancellation_drains_without_admitting_a_session(
        self, adapter: CopilotAdapter, stage: str
    ) -> None:
        from backend.services.adapters.completion_context import CompletionContext, completion_context

        client = self._client(_FakeCopilotSession())
        entered, drained = asyncio.Event(), asyncio.Event()
        release_cleanup = asyncio.Event()
        catalog = client.list_models.return_value
        if stage == "cleanup-late-catalog":
            client.stop.side_effect = release_cleanup.wait

        async def wait_for_catalog():
            entered.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                if stage in {"shutdown-late-catalog", "cleanup-late-catalog"}:
                    return catalog
                raise
            finally:
                drained.set()

        target = client.start if stage == "start" else client.list_models
        target.side_effect = wait_for_catalog
        with (
            patch("copilot.CopilotClient", return_value=client),
            completion_context(
                CompletionContext(
                    role="assessment",
                    response_schema={
                        "type": "object",
                        "additionalProperties": False,
                    },
                )
            ),
        ):
            task = asyncio.create_task(adapter.complete("fixture", model="approved-model"))
            try:
                await asyncio.wait_for(entered.wait(), 1)
                if stage in {"shutdown-late-catalog", "cleanup-late-catalog"}:
                    if stage == "shutdown-late-catalog":
                        await adapter.shutdown()
                    else:
                        adapter._begin_session_cleanup(next(iter(adapter._clients)))
                        task.cancel()
                        await asyncio.wait_for(drained.wait(), 1)
                        client.create_session.assert_not_awaited()
                        release_cleanup.set()
                    with pytest.raises(agent_adapter.UtilityCompletionError) as stopped:
                        await task
                    assert stopped.value.reason == "shutdown"
                else:
                    task.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await task
            finally:
                release_cleanup.set()
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        assert drained.is_set()
        client.create_session.assert_not_awaited()
        client.stop.assert_awaited_once()
        assert not adapter._clients and not adapter._sessions and not adapter._queues and not adapter._opening_tasks

    async def test_assessment_deadline_includes_catalog_lookup_and_retains_cleanup(self, adapter, monkeypatch):
        from backend.services.action_policy import assessment
        from backend.tests.unit.test_assessment_service import FIELDS

        monkeypatch.setattr(assessment, "DECISION_SECONDS", 5)
        client = self._client(_FakeCopilotSession())
        entered, cancelled, release_cleanup = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def blocked_catalog():
            try:
                entered.set()
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        async def expire_during_catalog(tasks, *, timeout):
            assert 0 < timeout <= assessment.DECISION_SECONDS
            await asyncio.wait_for(entered.wait(), 1)
            return set(), tasks

        client.list_models.side_effect = blocked_catalog
        client.stop.side_effect = release_cleanup.wait
        service = assessment.AssessmentService()
        try:
            with (
                patch("copilot.CopilotClient", return_value=client),
                patch("backend.services.action_policy.assessment.asyncio.wait", side_effect=expire_during_catalog),
            ):
                result = await asyncio.wait_for(
                    service.assess(
                        assessment.ActionBinding.create("fixture", "epoch", {}, fields=FIELDS),
                        FIELDS,
                        provider=adapter,
                        model="approved-model",
                        is_current=AsyncMock(return_value=True),
                    ),
                    1,
                )
                assert result.reason == "assessment_timeout"
                await asyncio.wait_for(cancelled.wait(), 1)
                assert adapter._clients and adapter._opening_tasks and service.active
                client.create_session.assert_not_awaited()
        finally:
            release_cleanup.set()
            await asyncio.gather(*tuple(service._tasks), return_exceptions=True)
            await service.shutdown()
        assert not adapter._clients and not adapter._opening_tasks and not service.active

    @pytest.mark.parametrize("defect", [None, "extra", "span", "minimum", "empty-value", "duplicate", "max-items"])
    async def test_recognized_envelope_still_uses_unchanged_assessment_validation(
        self, adapter: CopilotAdapter, defect: str | None
    ) -> None:
        from backend.services.action_policy.assessment import ActionBinding, AssessmentService
        from backend.tests.unit.test_assessment_service import FIELDS, _completion

        payload = json.loads(_completion().text)
        if defect == "extra":
            payload["authority"] = "allow"
        elif defect == "span":
            payload["evidence"][0]["end"] = len(FIELDS["command"]) + 1
        elif defect == "minimum":
            payload["evidence"][0]["start"] = -1
        elif defect == "empty-value":
            payload["evidence"][0]["value"] = ""
        elif defect == "duplicate":
            payload["unknowns"] = ["unresolved_expansion", "unresolved_expansion"]
        elif defect == "max-items":
            payload["evidence"] *= 7
        body = json.dumps(payload)
        raw = f"```json\n{body}\n```"
        session = _FakeCopilotSession()

        async def send_and_wait(*args: Any, **kwargs: Any) -> _FakeSdkSessionEvent:
            wire = kwargs["response_schema"]
            start = wire["$defs"]["AssessmentEvidence"]["properties"]["start"]
            assert "minimum" not in start and "maximum" not in start
            assert "maxItems" not in wire["properties"]["evidence"]
            assert "uniqueItems" not in wire["properties"]["unknowns"]
            session.fire_event(_FakeSdkSessionEvent("assistant.usage", _FakeEventData(model="approved-model")))
            return _FakeSdkSessionEvent("assistant.message", _FakeEventData(content=raw))

        client = self._client(session)
        service = AssessmentService()
        try:
            with (
                patch("copilot.CopilotClient", return_value=client),
                patch.object(
                    session, "send_and_wait", side_effect=send_and_wait, create=True, new_callable=AsyncMock
                ) as sent,
            ):
                result = await service.assess(
                    ActionBinding.create("fixture", "epoch", {"tool": "bash"}, fields=FIELDS),
                    FIELDS,
                    provider=adapter,
                    model="approved-model",
                    is_current=AsyncMock(return_value=True),
                )
            assert (result.assessment is not None) is (defect is None)
            assert result.reason == (None if defect is None else "assessment_invalid_output")
            assert result.completion is not None
            assert result.completion.text == body and result.completion.raw_text == raw
            assert result.completion.response_normalization == "single_json_code_fence"
            sent.assert_awaited_once()
        finally:
            await service.shutdown()

    @pytest.mark.parametrize(
        ("native_text", "expected", "normalized"),
        [
            (' {"title":"Inspect worker ownership"} \n', ' {"title":"Inspect worker ownership"} \n', False),
            ('```json\n{"title":"Inspect worker ownership"}\n```', '{"title":"Inspect worker ownership"}', True),
            (
                '```json\r\n{"title":"Inspect worker ownership"}\r\n```\r\n',
                '{"title":"Inspect worker ownership"}',
                True,
            ),
        ],
    )
    async def test_structured_reply_preserves_raw_output_and_only_removes_one_exact_envelope(
        self, adapter: CopilotAdapter, native_text: str, expected: str, normalized: bool
    ) -> None:
        from backend.services.adapters.completion_context import CompletionContext, completion_context

        session = _FakeCopilotSession()

        async def send_and_wait(*args: Any, **kwargs: Any) -> _FakeSdkSessionEvent:
            session.fire_event(
                _FakeSdkSessionEvent("assistant.usage", _FakeEventData(model="approved-model", inputTokens=7))
            )
            message = _FakeSdkSessionEvent("assistant.message", _FakeEventData(content=native_text))
            session.fire_event(message)
            return message

        client = self._client(session)
        with (
            patch("copilot.CopilotClient", return_value=client),
            patch.object(
                session, "send_and_wait", side_effect=send_and_wait, create=True, new_callable=AsyncMock
            ) as sent,
            completion_context(
                CompletionContext(
                    role="assessment",
                    response_schema={
                        "type": "object",
                        "additionalProperties": False,
                    },
                )
            ),
        ):
            result = await adapter.complete("fixture", model="approved-model")
        assert result.text == expected and result.raw_text == native_text
        assert result.response_normalization == ("single_json_code_fence" if normalized else None)
        assert result.model == "approved-model" and result.input_tokens == 7
        sent.assert_awaited_once()

    @pytest.mark.parametrize("native_text", ["{}", "too many bytes", None])
    async def test_cleanup_failure_retains_only_completed_usage(
        self, adapter: CopilotAdapter, session_factory, native_text: str | None
    ) -> None:
        from backend.models.execution_contracts import ExecutionContractPin
        from backend.persistence.event_repo import EventRepository
        from backend.services.adapters.adapter_registry import AdapterRegistry
        from backend.services.adapters.completion_context import CompletionContext, completion_context
        from backend.tests.unit.test_execution_contracts import _contract

        session = _FakeCopilotSession()
        client = self._client(session)
        client.stop = AsyncMock(side_effect=OSError("graceful stop failed"))
        client.force_stop = AsyncMock(side_effect=OSError("forced stop failed"))
        registry = AdapterRegistry(session_factory=session_factory)
        pin = ExecutionContractPin(
            job_id="job-1", admission_id="admission", budget_id="job-1", contract=_contract("pinned")
        )

        async def send_and_wait(*args: Any, **kwargs: Any) -> _FakeSdkSessionEvent:
            session.fire_event(
                _FakeSdkSessionEvent("assistant.usage", _FakeEventData(model="approved-model", inputTokens=7, cost=0.1))
            )
            if native_text is None:
                raise OSError("incomplete inference")
            return _FakeSdkSessionEvent("assistant.message", _FakeEventData(content=native_text))

        with (
            patch("copilot.CopilotClient", return_value=client),
            patch.object(registry, "_resolve_completion_adapter", return_value=adapter),
            patch.object(
                session, "send_and_wait", side_effect=send_and_wait, create=True, new_callable=AsyncMock
            ) as sent,
            completion_context(
                CompletionContext(
                    max_output_bytes=4,
                    job_id="job-1",
                    execution_epoch="epoch",
                    execution_contract=pin,
                    response_schema={"type": "object", "additionalProperties": False},
                )
            ),
            pytest.raises(agent_adapter.UtilityCompletionError) as caught,
        ):
            await registry.get_completion_provider("copilot").complete("fixture", model="approved-model")

        assert caught.value.reason == "cleanup_failed"
        assert isinstance(caught.value.__cause__, OSError)
        client.stop.assert_awaited_once()
        client.force_stop.assert_awaited_once()
        assert client in adapter._clients.values()
        client.stop = AsyncMock()
        await adapter.shutdown()
        assert not adapter._clients
        async with session_factory() as db_session:
            events = [row.event for row in await EventRepository(db_session).list_after(0, job_id="job-1")]
        kinds = ["utility.completion.requested"]
        result = caught.value.completion
        if native_text is None:
            assert result is None
        else:
            kinds.append("utility.completion.completed")
            assert result is not None and result.input_tokens == 7
            assert len(result.text.encode("utf-8")) <= 4
            assert events[-1].id == result.usage_event_id
            assert events[-1].payload["rejection_reason"] == "cleanup_failed"
            assert events[-1].payload["usage"] == [amount.model_dump(mode="json") for amount in result.usage]
        assert [str(event.kind) for event in events] == kinds
        sent.assert_awaited_once()

    @pytest.mark.parametrize("native_text", [None, "", "   ", "too many bytes", "\u03bb" * 3])
    async def test_completed_rejection_persists_bounded_usage_receipt(
        self, adapter: CopilotAdapter, session_factory, native_text: str | None
    ) -> None:
        from backend.models.execution_contracts import ExecutionContractPin
        from backend.persistence.event_repo import EventRepository
        from backend.services.adapters.adapter_registry import AdapterRegistry
        from backend.services.adapters.completion_context import CompletionContext, completion_context
        from backend.tests.unit.test_execution_contracts import _contract

        session = _FakeCopilotSession()
        registry = AdapterRegistry(session_factory=session_factory)
        pin = ExecutionContractPin(
            job_id="job-1", admission_id="admission", budget_id="job-1", contract=_contract("pinned")
        )

        async def send_and_wait(*args: Any, **kwargs: Any) -> _FakeSdkSessionEvent:
            session.fire_event(
                _FakeSdkSessionEvent("assistant.usage", _FakeEventData(model="approved-model", inputTokens=7, cost=0.1))
            )
            return _FakeSdkSessionEvent("assistant.message", _FakeEventData(content=native_text))

        with (
            patch("copilot.CopilotClient", return_value=self._client(session)),
            patch.object(registry, "_resolve_completion_adapter", return_value=adapter),
            patch.object(
                session, "send_and_wait", side_effect=send_and_wait, create=True, new_callable=AsyncMock
            ) as sent,
            completion_context(
                CompletionContext(
                    max_output_bytes=4,
                    job_id="job-1",
                    execution_epoch="epoch",
                    execution_contract=pin,
                    response_schema={"type": "object", "additionalProperties": False},
                )
            ),
            pytest.raises(agent_adapter.UtilityCompletionError) as caught,
        ):
            await registry.get_completion_provider("copilot").complete("fixture", model="approved-model")
        expected = "output_limit" if native_text and len(native_text.encode("utf-8")) > 4 else "empty_response"
        assert caught.value.reason == expected
        result = caught.value.completion
        assert result is not None and result.input_tokens == 7
        assert len(result.text.encode("utf-8")) <= 4
        async with session_factory() as db_session:
            events = [row.event for row in await EventRepository(db_session).list_after(0, job_id="job-1")]
        assert [str(event.kind) for event in events] == [
            "utility.completion.requested",
            "utility.completion.completed",
        ]
        assert events[-1].id == result.usage_event_id
        assert events[-1].payload["rejection_reason"] == expected
        assert events[-1].payload["usage"] == [amount.model_dump(mode="json") for amount in result.usage]
        sent.assert_awaited_once()

    @pytest.mark.parametrize("actual_model", ["unexpected-model", ""])
    async def test_rejected_model_retains_observed_completion_usage(
        self, adapter: CopilotAdapter, actual_model: str
    ) -> None:
        from backend.services.adapters.completion_context import CompletionContext, completion_context

        session = _FakeCopilotSession()

        async def send_and_wait(*args: Any, **kwargs: Any) -> _FakeSdkSessionEvent:
            session.fire_event(
                _FakeSdkSessionEvent("assistant.usage", _FakeEventData(model=actual_model, inputTokens=7, cost=0.1))
            )
            return _FakeSdkSessionEvent("assistant.message", _FakeEventData(content='{"title":"observed"}'))

        with (
            patch("copilot.CopilotClient", return_value=self._client(session)),
            patch.object(
                session, "send_and_wait", side_effect=send_and_wait, create=True, new_callable=AsyncMock
            ) as sent,
            completion_context(
                CompletionContext(role="title", response_schema={"type": "object", "additionalProperties": False})
            ),
            pytest.raises(agent_adapter.UtilityCompletionError) as caught,
        ):
            await adapter.complete("fixture", model="approved-model")
        assert caught.value.reason == ("model_mismatch" if actual_model else "model_identity_missing")
        result = caught.value.completion
        assert result is not None
        assert result.model == actual_model
        assert result.input_tokens == 7
        assert any(amount.unit == "copilot_cost_unit" for amount in result.usage)
        sent.assert_awaited_once()

    @pytest.mark.parametrize(
        "native_text",
        [
            'Prose\n```json\n{"value":1}\n```',
            '```json\n{"value":1}\n```\nProse',
            '```json\n{"value":1}\n```\n```json\n{"value":2}\n```',
            '```json\n{"value":1} {"value":2}\n```',
            '```json\n{"value":\n```',
            '```json\n[{"value":1}]\n```',
            '```json\n{"value":NaN}\n```',
            '```json\n{"value":1,"value":2}\n```',
            '{"value":1} {"value":2}',
        ],
    )
    async def test_structured_reply_rejects_ambiguous_envelopes_without_repair(
        self, adapter: CopilotAdapter, native_text: str
    ) -> None:
        from backend.services.adapters.completion_context import CompletionContext, completion_context

        session = _FakeCopilotSession()

        async def send_and_wait(*args: Any, **kwargs: Any) -> _FakeSdkSessionEvent:
            session.fire_event(_FakeSdkSessionEvent("assistant.usage", _FakeEventData(model="approved-model")))
            return _FakeSdkSessionEvent("assistant.message", _FakeEventData(content=native_text))

        client = self._client(session)
        with (
            patch("copilot.CopilotClient", return_value=client),
            patch.object(session, "send_and_wait", side_effect=send_and_wait, create=True, new_callable=AsyncMock),
            completion_context(
                CompletionContext(
                    role="assessment",
                    response_schema={
                        "type": "object",
                        "additionalProperties": False,
                    },
                )
            ),
            pytest.raises(agent_adapter.UtilityCompletionError) as failure,
        ):
            await adapter.complete("fixture", model="approved-model")
        assert failure.value.reason == "invalid_structured_output"
        assert failure.value.completion is not None
        assert failure.value.completion.text == failure.value.completion.raw_text == native_text
        assert failure.value.completion.response_normalization is None

    async def test_structured_reply_limit_applies_before_envelope_normalization(self, adapter: CopilotAdapter) -> None:
        from backend.services.adapters.completion_context import CompletionContext, completion_context

        session = _FakeCopilotSession()
        client = self._client(session)
        with (
            patch("copilot.CopilotClient", return_value=client),
            patch.object(
                session,
                "send_and_wait",
                create=True,
                new_callable=AsyncMock,
                return_value=_FakeSdkSessionEvent("assistant.message", _FakeEventData(content="```json\n{}\n```")),
            ),
            completion_context(
                CompletionContext(
                    max_output_bytes=2,
                    response_schema={
                        "type": "object",
                        "additionalProperties": False,
                    },
                )
            ),
            pytest.raises(agent_adapter.UtilityCompletionError) as failure,
        ):
            await adapter.complete("fixture", model="approved-model")
        assert failure.value.reason == "output_limit"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("structured", [False, True])
    async def test_response_schema_uses_a_fresh_run_not_immediate_steering(
        self, adapter: CopilotAdapter, structured: bool
    ) -> None:
        from backend.services.adapters.completion_context import CompletionContext, completion_context

        schema: dict[str, object] = {
            "type": "object",
            "properties": {"ready": {"type": "boolean"}},
            "required": ["ready"],
            "additionalProperties": False,
        }
        session = _FakeCopilotSession()

        async def send(*args: Any, **kwargs: Any) -> None:
            session.fire_event(_FakeSdkSessionEvent("assistant.usage", _FakeEventData(model="approved-model")))
            session.fire_event(_FakeSdkSessionEvent("assistant.message", _FakeEventData(content='{"ready":true}')))
            session.fire_event(_FakeSdkSessionEvent("session.idle", _FakeEventData()))

        async def send_and_wait(*args: Any, **kwargs: Any) -> _FakeSdkSessionEvent:
            await send(*args, **kwargs)
            return _FakeSdkSessionEvent("assistant.message", _FakeEventData(content='{"ready":true}'))

        client = self._client(session)

        async def create_session(**kwargs: Any) -> _FakeCopilotSession:
            assert client.start.await_count == int(structured)
            assert client.list_models.await_count == int(structured)
            assert kwargs["model"] == "approved-model"
            return session

        client.create_session.side_effect = create_session
        with (
            patch("copilot.CopilotClient", return_value=client),
            patch.object(session, "send", side_effect=send) as sent,
            patch.object(
                session, "send_and_wait", side_effect=send_and_wait, create=True, new_callable=AsyncMock
            ) as waited,
            completion_context(CompletionContext(role="assessment", response_schema=schema if structured else None)),
        ):
            result = await adapter.complete(
                "fixture",
                model="approved-model",
                system_message="Bounded classifier instructions",
                excluded_tools=["*"],
            )
        assert result.text == '{"ready":true}' and result.model == "approved-model"
        if structured:
            client.start.assert_awaited_once()
            client.list_models.assert_awaited_once()
            waited.assert_awaited_once()
            assert waited.await_args.args == ("fixture",)
            assert waited.await_args.kwargs["mode"] == "enqueue"
            assert waited.await_args.kwargs["response_schema"] == schema
            assert schema["additionalProperties"] is False
            sent.assert_not_awaited()
        else:
            client.start.assert_not_awaited()
            client.list_models.assert_not_awaited()
            sent.assert_awaited_once_with("fixture", mode="immediate")
            waited.assert_not_awaited()
        assert client.create_session.await_args.kwargs["available_tools"] == []
        assert client.create_session.await_args.kwargs["system_message"] == {
            "mode": "replace" if structured else "append",
            "content": "Bounded classifier instructions",
        }
        assert not adapter._sessions and not adapter._clients and not adapter._opening_tasks

    @pytest.mark.asyncio
    async def test_structured_stream_limit_cancels_the_native_response_wait(self, adapter: CopilotAdapter) -> None:
        from backend.services.adapters.completion_context import CompletionContext, completion_context

        session = _FakeCopilotSession()
        cancelled = asyncio.Event()

        async def send_and_wait(*args: Any, **kwargs: Any) -> None:
            session.fire_event(_FakeSdkSessionEvent("assistant.message", _FakeEventData(content="too long")))
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        client = self._client(session)
        with (
            patch("copilot.CopilotClient", return_value=client),
            patch.object(session, "send_and_wait", side_effect=send_and_wait, create=True, new_callable=AsyncMock),
            completion_context(
                CompletionContext(
                    max_output_bytes=4,
                    response_schema={
                        "type": "object",
                        "additionalProperties": False,
                    },
                )
            ),
            pytest.raises(agent_adapter.UtilityCompletionError) as failure,
        ):
            await adapter.complete("fixture", model="approved-model")
        assert failure.value.reason == "output_limit"
        assert cancelled.is_set()
        assert not adapter._sessions and not adapter._clients and not adapter._opening_tasks

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("excluded_tools", "sdk_exclusions"),
        [(None, ["builtin:*", "mcp:*", "custom:*"]), (["bash"], ["bash"]), (["*"], ["builtin:*", "mcp:*", "custom:*"])],
    )
    async def test_collects_response(
        self, adapter: CopilotAdapter, excluded_tools: list[str] | None, sdk_exclusions: list[str] | None
    ) -> None:
        fake_session = _FakeCopilotSession()
        collected_content = '```json\n{"plain_text":"must remain untouched"}\n```'

        class _FakeCompleteClient:
            async def create_session(self, **kwargs: Any) -> _FakeCopilotSession:
                return fake_session

            async def stop(self) -> None:
                pass

        # We need to simulate the on_event callback firing with assistant.message
        original_on = fake_session.on

        def _patched_on(callback: Any) -> None:
            original_on(callback)
            # Immediately fire an assistant message and done
            data = _FakeEventData(content=collected_content)
            callback(_FakeSdkSessionEvent("assistant.message", data))
            callback(_FakeSdkSessionEvent("session.task_complete", _FakeEventData()))

        fake_session.on = _patched_on  # type: ignore[method-assign]

        client = _FakeCompleteClient()
        client.create_session = AsyncMock(wraps=client.create_session)
        with patch("copilot.CopilotClient", return_value=client):
            result = await adapter.complete("test prompt", excluded_tools=excluded_tools)

        assert result.text is not None
        assert result.text == collected_content
        assert result.raw_text is None and result.response_normalization is None
        assert client.create_session.await_args.kwargs["excluded_tools"] == sdk_exclusions

    @pytest.mark.asyncio
    async def test_complete_handles_exception(self, adapter: CopilotAdapter) -> None:
        class _FailingClient:
            async def create_session(self, **kwargs: Any) -> None:
                raise _FakeJsonRpcError("boom")

            async def stop(self) -> None:
                pass

        with (
            patch("copilot.CopilotClient", return_value=_FailingClient()),
            pytest.raises(agent_adapter.UtilityCompletionError) as failure,
        ):
            await adapter.complete("test")

        assert failure.value.reason == "sdk_error"
        assert isinstance(failure.value.__cause__, _FakeJsonRpcError)

    @pytest.mark.asyncio
    async def test_complete_timeout(self, adapter: CopilotAdapter) -> None:
        fake_session = _FakeCopilotSession()

        class _TimeoutClient:
            async def create_session(self, **kwargs: Any) -> _FakeCopilotSession:
                return fake_session

            async def stop(self) -> None:
                pass

        with (
            patch("copilot.CopilotClient", return_value=_TimeoutClient()),
            patch("backend.services.copilot_adapter._adapter.COMPLETION_TIMEOUT_S", 0.01),
            pytest.raises(agent_adapter.UtilityCompletionError) as failure,
        ):
            await adapter.complete("test prompt")

        assert failure.value.reason == "timeout"
        assert fake_session._aborted


# ---------------------------------------------------------------------------
# Tests: tool_execution_start buffering edge cases
# ---------------------------------------------------------------------------


class TestToolStartBuffering:
    @pytest.mark.asyncio
    async def test_arguments_dict_description_extracted(self, adapter: CopilotAdapter) -> None:
        """When arguments is a dict with a 'description' key, it becomes tool_intent."""
        config = _make_config(job_id="job-buf")
        fake_client = _FakeCopilotClient()

        with patch("copilot.CopilotClient", return_value=fake_client):
            session_id = await adapter.create_session(config)

        session = adapter._sessions[session_id]
        adapter._schedule_db_write = lambda coro: coro.close()

        data = _FakeEventData(
            tool_call_id="tc-desc",
            tool_name="bash",
            mcp_tool_name=None,
            mcp_server_name=None,
            arguments={"command": "ls", "description": "List files"},
            turn_id="t1",
            intention=None,
            tool_title=None,
        )

        session.fire_event(_FakeSdkSessionEvent("tool.execution_start", data))
        await asyncio.sleep(0)

        buf = adapter._tool_buf[session_id, "tc-desc"]
        assert buf.get("intent") == "List files"

    @pytest.mark.asyncio
    async def test_arguments_string_buffered(self, adapter: CopilotAdapter) -> None:
        """When arguments is already a string, it should be stored as-is."""
        config = _make_config(job_id="job-str")
        fake_client = _FakeCopilotClient()

        with patch("copilot.CopilotClient", return_value=fake_client):
            session_id = await adapter.create_session(config)

        session = adapter._sessions[session_id]
        adapter._schedule_db_write = lambda coro: coro.close()

        data = _FakeEventData(
            tool_call_id="tc-str",
            tool_name="read_file",
            mcp_tool_name=None,
            mcp_server_name=None,
            arguments='{"path": "/tmp/foo"}',
            turn_id=None,
            intention="Read a file",
            tool_title="read_file",
        )

        session.fire_event(_FakeSdkSessionEvent("tool.execution_start", data))
        await asyncio.sleep(0)

        buf = adapter._tool_buf[session_id, "tc-str"]
        assert buf.get("arguments") == '{"path": "/tmp/foo"}'
        assert buf.get("intent") == "Read a file"
        assert buf.get("title") == "read_file"

    @pytest.mark.asyncio
    async def test_arguments_none_buffered_as_empty(self, adapter: CopilotAdapter) -> None:
        config = _make_config(job_id="job-none")
        fake_client = _FakeCopilotClient()

        with patch("copilot.CopilotClient", return_value=fake_client):
            session_id = await adapter.create_session(config)

        session = adapter._sessions[session_id]
        adapter._schedule_db_write = lambda coro: coro.close()

        data = _FakeEventData(
            tool_call_id="tc-none",
            tool_name="some_tool",
            mcp_tool_name=None,
            mcp_server_name=None,
            arguments=None,
            turn_id=None,
            intention=None,
            tool_title=None,
        )

        session.fire_event(_FakeSdkSessionEvent("tool.execution_start", data))
        await asyncio.sleep(0)

        buf = adapter._tool_buf[session_id, "tc-none"]
        assert buf.get("arguments") is None


# ---------------------------------------------------------------------------
# Tests: tool_execution_complete result extraction edge cases
# ---------------------------------------------------------------------------


class TestToolResultExtraction:
    @pytest.mark.asyncio
    @patch("backend.services.tool_formatters.format_tool_display", return_value="tool: ok")
    async def test_empty_result_content_fallback(self, mock_fmt: MagicMock, adapter: CopilotAdapter) -> None:
        """When result.content is empty, tool_result should be empty string."""
        config = _make_config(job_id="job-partial")
        fake_client = _FakeCopilotClient()

        with patch("copilot.CopilotClient", return_value=fake_client):
            session_id = await adapter.create_session(config)

        queue = adapter._queues[session_id]
        session = adapter._sessions[session_id]
        adapter._schedule_db_write = lambda coro: coro.close()

        # Fire tool start to buffer metadata
        start_data = _FakeEventData(
            tool_call_id="tc-po",
            tool_name="bash",
            mcp_tool_name=None,
            mcp_server_name=None,
            arguments=None,
            turn_id=None,
            intention=None,
            tool_title=None,
        )
        session.fire_event(_FakeSdkSessionEvent("tool.execution_start", start_data))
        await asyncio.sleep(0)

        data = _FakeEventData(
            tool_call_id="tc-po",
            tool_name="bash",
            mcp_tool_name=None,
            success=True,
            result=SimpleNamespace(content=None),
            turn_id=None,
        )

        session.fire_event(_FakeSdkSessionEvent("tool.execution_complete", data))
        await asyncio.sleep(0)

        events = []
        while not queue.empty():
            e = queue.get_nowait()
            if e is not None:
                events.append(e)

        transcripts = [e for e in events if e.kind == EventKind.tool_call_completed]
        assert len(transcripts) == 1
        assert transcripts[0].payload["result"] == ""

    @pytest.mark.asyncio
    @patch("backend.services.tool_formatters.format_tool_display", return_value="tool: ok")
    async def test_result_string_content(self, mock_fmt: MagicMock, adapter: CopilotAdapter) -> None:
        """When result.content is a plain string (not list), should be stringified."""
        config = _make_config(job_id="job-str-res")
        fake_client = _FakeCopilotClient()

        with patch("copilot.CopilotClient", return_value=fake_client):
            session_id = await adapter.create_session(config)

        queue = adapter._queues[session_id]
        session = adapter._sessions[session_id]
        adapter._schedule_db_write = lambda coro: coro.close()

        # Fire tool start to buffer metadata
        start_data = _FakeEventData(
            tool_call_id="tc-sr",
            tool_name="grep",
            mcp_tool_name=None,
            mcp_server_name=None,
            arguments=None,
            turn_id=None,
            intention=None,
            tool_title=None,
        )
        session.fire_event(_FakeSdkSessionEvent("tool.execution_start", start_data))
        await asyncio.sleep(0)

        data = _FakeEventData(
            tool_call_id="tc-sr",
            tool_name="grep",
            mcp_tool_name=None,
            success=True,
            result=SimpleNamespace(content="plain string result"),
            partial_output=None,
            turn_id=None,
        )

        session.fire_event(_FakeSdkSessionEvent("tool.execution_complete", data))
        await asyncio.sleep(0)

        events = []
        while not queue.empty():
            e = queue.get_nowait()
            if e is not None:
                events.append(e)

        transcripts = [e for e in events if e.kind == EventKind.tool_call_completed]
        assert len(transcripts) == 1
        assert transcripts[0].payload["result"] == "plain string result"


# ---------------------------------------------------------------------------
# Tests: _handle_permission_request — git reset --hard hard block
# ---------------------------------------------------------------------------


class TestHandlePermissionRequestGitResetHard:
    """_handle_permission_request must block git reset --hard regardless of mode/trust."""

    _SESSION_ID = "test-session-1"

    def _make_adapter_with_approval(self) -> tuple[CopilotAdapter, MagicMock]:
        decision_service = MagicMock()
        decision_service.is_trusted = MagicMock(return_value=False)
        adapter = CopilotAdapter(decision_service=decision_service)
        # Register session→job so job_id is not None inside the handler
        adapter.set_job_id(self._SESSION_ID, "job-1")
        _install_auto_approve_router(adapter, "job-1")
        return adapter, decision_service

    def _make_request(self, cmd: str) -> _FakePermissionRequest:
        return _FakePermissionRequest(kind="shell", full_command_text=cmd)

    def _invocation(self) -> dict[str, str]:
        return {"session_id": self._SESSION_ID}

    @pytest.mark.asyncio
    async def test_git_reset_hard_requires_approval_in_auto_mode(self) -> None:
        adapter, decision_service = self._make_adapter_with_approval()
        config = _make_config()

        approval = MagicMock()
        approval.id = "apr-1"
        decision_service.create_request = AsyncMock(return_value=approval)
        decision_service.wait_for_resolution = AsyncMock(return_value="approved")

        result = await adapter._handle_permission_request(
            self._make_request("git reset --hard HEAD"),
            self._invocation(),
            config,
        )
        assert result.kind == "approve-once"
        decision_service.create_request.assert_called_once()
        call_kwargs = decision_service.create_request.call_args.kwargs
        assert call_kwargs["requires_explicit_approval"] is True

    @pytest.mark.asyncio
    async def test_git_reset_hard_cannot_be_bypassed_by_trust(self) -> None:
        """Trust grant must NOT bypass the git reset --hard block."""
        adapter, decision_service = self._make_adapter_with_approval()
        decision_service.is_trusted = MagicMock(return_value=True)  # trusted job
        config = _make_config()

        approval = MagicMock()
        approval.id = "apr-trust"
        decision_service.create_request = AsyncMock(return_value=approval)
        decision_service.wait_for_resolution = AsyncMock(return_value="approved")

        result = await adapter._handle_permission_request(
            self._make_request("git reset --hard origin/main"),
            self._invocation(),
            config,
        )
        # Still routes to approval even though job is trusted
        assert result.kind == "approve-once"
        decision_service.create_request.assert_called_once()

    @pytest.mark.asyncio
    async def test_git_reset_hard_rejected_by_operator(self) -> None:
        adapter, decision_service = self._make_adapter_with_approval()
        config = _make_config()

        approval = MagicMock()
        approval.id = "apr-2"
        decision_service.create_request = AsyncMock(return_value=approval)
        decision_service.wait_for_resolution = AsyncMock(return_value="rejected")

        result = await adapter._handle_permission_request(
            self._make_request("git reset --hard HEAD"),
            self._invocation(),
            config,
        )
        assert result.kind == "reject"

    @pytest.mark.asyncio
    async def test_git_reset_hard_denied_when_no_infra(self) -> None:
        adapter = CopilotAdapter(decision_service=None)
        config = _make_config()

        result = await adapter._handle_permission_request(
            self._make_request("git reset --hard HEAD"),
            {"session_id": ""},
            config,
        )
        assert result.kind == "reject"

    @pytest.mark.asyncio
    async def test_normal_shell_in_auto_mode_not_affected(self) -> None:
        """Regular shell commands still go through normal path (policy router)."""
        adapter, decision_service = self._make_adapter_with_approval()
        _install_auto_approve_router(adapter, "job-1")
        config = _make_config()

        result = await adapter._handle_permission_request(
            self._make_request("git status"),
            self._invocation(),
            config,
        )
        # In auto mode, non-git-reset-hard commands are approved without hitting approval service
        assert result.kind == "approve-once"
        decision_service.create_request.assert_not_called()


@pytest.fixture()
async def accounting_sessions(adapter: CopilotAdapter) -> AsyncIterator[tuple[str, str]]:
    clients = [_FakeCopilotClient(), _FakeCopilotClient()]
    for client in clients:
        client.stop = AsyncMock()
        client.force_stop = AsyncMock()
    with patch("copilot.CopilotClient", side_effect=clients):
        scout_id = await adapter.create_session(
            _make_config(job_id="job-accounting", session_kind="preflight", model="gpt-4o-mini")
        )
        primary_id = await adapter.create_session(_make_config(job_id="job-accounting", model="primary-heavy-model"))
    try:
        yield scout_id, primary_id
    finally:
        await adapter.abort_session(scout_id)
        await adapter.abort_session(primary_id)


class TestScoutAccounting:
    @pytest.mark.parametrize("role", ["job", "preflight"])
    @pytest.mark.parametrize("requested_model", ["", "requested-model"])
    @pytest.mark.parametrize("event_kind", ["assistant.usage", "session.model_change"])
    async def test_attempt_model_is_recorded_from_provider_event(
        self, adapter, role, requested_model, event_kind
    ) -> None:
        sid = "actual-session"
        adapter._queues[sid] = asyncio.Queue()
        adapter._accepting_events.add(sid)
        adapter.set_job_id(sid, "job-1")
        adapter.set_session_kind(sid, role)
        adapter.set_session_metadata(sid, _make_config(attempt_id="attempt", execution_epoch="epoch"))
        adapter._job_main_models["job-1"] = "job-default"
        await adapter._process_sdk_event_inner(
            _FakeSdkSessionEvent(
                event_kind,
                _FakeEventData(
                    model="reported-model",
                    new_model="reported-model",
                    input_tokens=1,
                    output_tokens=1,
                    cache_read_tokens=0,
                    cache_write_tokens=0,
                    cost=0,
                    duration=timedelta(milliseconds=1),
                    quota_snapshots=None,
                ),
            ),
            sid,
            "job-1",
            requested_model,
            [False],
            adapter._queues[sid],
        )
        events = []
        while not adapter._queues[sid].empty():
            events.append(adapter._queues[sid].get_nowait())
        observed = [event for event in events if event and event.kind == EventKind.model_observed]
        assert len(observed) == 1
        assert observed[0].payload == {
            "requested_model": requested_model or None,
            "actual_model": "reported-model",
            "model_match": False if requested_model else None,
        }
        assert observed[0].metadata.attempt_id == "attempt"
        assert observed[0].metadata.run_id == sid
        assert adapter.get_reported_model(sid) == "reported-model"
        assert adapter._job_main_models["job-1"] == "job-default"

    @pytest.mark.asyncio
    async def test_scout_usage_keeps_primary_model_unset_until_primary_usage(
        self, adapter: CopilotAdapter, accounting_sessions: tuple[str, str]
    ) -> None:
        scout_id, primary_id = accounting_sessions
        adapter._db_write_set_model = AsyncMock()
        adapter._schedule_db_write = lambda coro: coro.close()
        usage = _FakeEventData(
            model="gpt-4o-mini",
            input_tokens=120,
            output_tokens=30,
            cache_read_tokens=0,
            cache_write_tokens=0,
            cost=0.0015,
            duration=timedelta(milliseconds=15),
            quota_snapshots=None,
        )

        await adapter._process_sdk_event_inner(
            _FakeSdkSessionEvent("assistant.usage", usage),
            scout_id,
            "job-accounting",
            "gpt-4o-mini",
            [False],
            adapter._queues[scout_id],
        )

        assert "job-accounting" not in adapter._job_main_models, "Scout usage must not claim the primary model"
        adapter._db_write_set_model.assert_not_called()
        event = adapter._queues[scout_id].get_nowait()
        assert event is not None
        assert event.kind == EventKind.telemetry_usage
        assert event.payload["model"] == "gpt-4o-mini"
        assert event.payload["input_tokens"] == 120
        assert event.payload["output_tokens"] == 30
        assert event.payload["copilot_cost_unit"] == pytest.approx(0.0015)
        assert "cost_usd" not in event.payload
        assert adapter.get_session_kind(scout_id) == "preflight"

        usage.model = "primary-heavy-model"
        await adapter._process_sdk_event_inner(
            _FakeSdkSessionEvent("assistant.usage", usage),
            primary_id,
            "job-accounting",
            "primary-heavy-model",
            [False],
            adapter._queues[primary_id],
        )
        assert adapter._job_main_models["job-accounting"] == "primary-heavy-model"
        adapter._db_write_set_model.assert_called_once_with(job_id="job-accounting", model="primary-heavy-model")

    @pytest.mark.asyncio
    async def test_scout_model_change_does_not_overwrite_primary_model(
        self, adapter: CopilotAdapter, accounting_sessions: tuple[str, str]
    ) -> None:
        scout_id, primary_id = accounting_sessions
        adapter._job_main_models["job-accounting"] = "primary-heavy-model"
        adapter._db_write_set_model = AsyncMock()
        adapter._schedule_db_write = lambda coro: coro.close()

        await adapter._process_sdk_event_inner(
            _FakeSdkSessionEvent("session.model_change", _FakeEventData(new_model="utility-fallback")),
            scout_id,
            "job-accounting",
            "gpt-4o-mini",
            [True],
            adapter._queues[scout_id],
        )

        assert adapter._job_main_models["job-accounting"] == "primary-heavy-model"
        adapter._db_write_set_model.assert_not_called()

        await adapter._process_sdk_event_inner(
            _FakeSdkSessionEvent("session.model_change", _FakeEventData(new_model="primary-selected-next")),
            primary_id,
            "job-accounting",
            "primary-heavy-model",
            [True],
            adapter._queues[primary_id],
        )
        assert adapter._job_main_models["job-accounting"] == "primary-selected-next"
        adapter._db_write_set_model.assert_called_once_with(job_id="job-accounting", model="primary-selected-next")


class TestScoutPermissions:
    @pytest.mark.parametrize(("tool", "outside"), [("view", True), ("grep", True), ("grep", False)])
    async def test_actual_scout_hook_checks_scope_before_standalone_policy(
        self, adapter: CopilotAdapter, tmp_path: Path, tool: str, outside: bool
    ) -> None:
        class Policy:
            execution_epoch = "fixture-epoch"

            def __init__(self) -> None:
                self.requests: list[PermissionInvocation] = []

            async def authorize_permission(self, invocation: PermissionInvocation) -> bool:
                self.requests.append(invocation)
                return True

        policy = Policy()
        adapter._policy_router["job-1"] = policy
        session = _FakeCopilotSession("scout-hook")
        client = SimpleNamespace(
            create_session=AsyncMock(return_value=session), stop=AsyncMock(), force_stop=AsyncMock()
        )
        with patch("backend.services.copilot_adapter._adapter.create_copilot_client", return_value=client):
            sid = await adapter.create_session(
                _make_config(
                    job_id="job-1",
                    workspace_path=str(tmp_path),
                    session_kind="preflight",
                )
            )
        try:
            hook = client.create_session.call_args.kwargs["hooks"]["on_pre_tool_use"]
            path = str(tmp_path.parent / "outside") if outside else str(tmp_path)
            arguments = {"paths": path, "pattern": "fixture"} if tool == "grep" else {"path": path}
            result = await hook(
                {"toolName": tool, "toolArgs": arguments, "cwd": str(tmp_path), "timestamp": 0},
                {"session_id": sid},
            )
            assert result["permissionDecision"] == ("deny" if outside else "allow")
            assert len(policy.requests) == (0 if outside else 1)
            if not outside:
                assert policy.requests[0].request.possible_paths == [path]
        finally:
            await adapter.abort_session(sid)

    async def test_recipe_grant_blocks_actual_hook_before_permission_policy(self, adapter, tmp_path) -> None:
        client = MagicMock()
        session = _FakeCopilotSession("capability-session")
        client.create_session = AsyncMock(return_value=session)
        client.stop = AsyncMock()
        client.force_stop = AsyncMock()
        config = _make_config(workspace_path=str(tmp_path), execution_capabilities=frozenset({"read", "shell"}))
        with patch("backend.services.copilot_adapter._adapter.create_copilot_client", return_value=client):
            sid = await adapter.create_session(config)
        hook = client.create_session.call_args.kwargs["hooks"]["on_pre_tool_use"]
        denied = await hook(
            {"toolName": "bash", "toolArgs": {"command": "echo changed > file"}, "cwd": str(tmp_path), "timestamp": 0},
            {"session_id": sid},
        )
        assert denied["permissionDecision"] == "deny"
        allowed = await hook(
            {"toolName": "view", "toolArgs": {"path": "file"}, "cwd": str(tmp_path), "timestamp": 0},
            {"session_id": sid},
        )
        assert allowed is None, "Capability approval must not override ordinary permission policy"
        await adapter.abort_session(sid)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("request_fields", "expected"),
        [
            ({"kind": "read", "path": "src.py"}, "approve-once"),
            ({"kind": "write", "file_name": "src.py"}, "reject"),
            ({"kind": "shell", "full_command_text": "cat src.py"}, "reject"),
        ],
    )
    async def test_scout_handles_sdk_permission_variants_without_unrelated_fields(
        self, adapter: CopilotAdapter, tmp_path: Path, request_fields: dict[str, Any], expected: str
    ) -> None:
        from backend.services.adapters.base_adapter import PermissionDecision

        adapter._evaluate_permission = AsyncMock(return_value=PermissionDecision.allow)
        result = await adapter._handle_permission_request(
            SimpleNamespace(**request_fields),
            {"session_id": "scout"},
            _make_config(workspace_path=str(tmp_path), session_kind="preflight"),
        )
        assert result.kind == expected
        assert adapter._evaluate_permission.await_count == (1 if expected == "approve-once" else 0)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("content", ["Let me create a temporary script.", ""])
    async def test_scout_preserves_tool_request_intent_before_execution(
        self, adapter: CopilotAdapter, accounting_sessions: tuple[str, str], content: str
    ) -> None:
        scout_id, _ = accounting_sessions
        queue = adapter._queues[scout_id]
        await adapter._process_sdk_event_inner(
            _FakeSdkSessionEvent(
                "assistant.message",
                _FakeEventData(content=content, tool_requests=[{"name": "create", "arguments": "{}"}]),
            ),
            scout_id,
            "job-accounting",
            "gpt-4o-mini",
            [False],
            queue,
        )
        assert not queue.empty(), "A tool-only message must invalidate earlier brief candidates"
        event = queue.get_nowait()
        assert event is not None
        assert event.payload.get("has_tool_requests") is True
        assert event.payload["content"] == content

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "request_fields",
        [
            {"tool_name": "view", "path": "src.py"},
            {"tool_name": "read_file", "file_name": "src.py"},
            {"tool_name": "glob", "path": "."},
            {"tool_name": "grep", "path": "."},
            {"tool_name": "list_dir", "path": "."},
            {"tool_name": "glob"},
            {"tool_name": "grep"},
        ],
    )
    async def test_scout_read_search_reaches_policy_and_sdk_allow(
        self, adapter: CopilotAdapter, tmp_path: Path, request_fields: dict[str, Any]
    ) -> None:
        from backend.services.adapters.base_adapter import PermissionDecision

        adapter.set_job_id("scout", "job-1")
        adapter._evaluate_permission = AsyncMock(return_value=PermissionDecision.allow)
        config = _make_config(workspace_path=str(tmp_path), session_kind="preflight")
        result = await adapter._handle_permission_request(
            _FakePermissionRequest(kind="read", **request_fields), {"session_id": "scout"}, config
        )
        assert result.kind == "approve-once"
        adapter._evaluate_permission.assert_awaited_once()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "request_fields",
        [
            {"kind": "write", "tool_name": "create_file", "path": "src.py"},
            {"kind": "write", "tool_name": "view", "path": "src.py", "read_only": True},
            {"kind": "shell", "tool_name": "bash", "full_command_text": "echo hello", "read_only": True},
            {"kind": "shell", "tool_name": "powershell", "full_command_text": "Get-Content src.py"},
            {"kind": "shell", "tool_name": "view", "path": "src.py", "read_only": True},
            {"kind": "url", "tool_name": "web_fetch", "url": "https://example.test"},
            {"kind": "mcp", "tool_name": "view", "path": "src.py", "read_only": True},
            {"kind": "custom-tool", "tool_name": "mcp__repo__read", "path": "src.py", "read_only": True},
            {"kind": "custom-tool", "tool_name": "task", "read_only": True},
            {"kind": "read", "tool_name": "future_reader", "path": "src.py", "read_only": True},
            {"kind": "unknown", "tool_name": "view", "path": "src.py"},
            {"kind": "read", "tool_name": "view"},
            {"kind": "read", "tool_name": "view", "path": "..\\outside.py"},
            {"kind": "read", "tool_name": "grep", "path": ".."},
            {"kind": "read", "tool_name": "view", "file_name": "src.py", "path": "..\\outside.py"},
            {"kind": "read", "tool_name": "view", "possible_paths": ["src.py", "..\\outside.py"]},
            {"kind": "read", "tool_name": "view", "path": "https://example.test/source.py"},
        ],
    )
    async def test_scout_denies_unsafe_requests_before_general_allow(
        self, adapter: CopilotAdapter, tmp_path: Path, request_fields: dict[str, Any]
    ) -> None:
        from backend.services.adapters.base_adapter import PermissionDecision

        adapter.set_job_id("scout", "job-1")
        adapter._evaluate_permission = AsyncMock(return_value=PermissionDecision.allow)
        config = _make_config(workspace_path=str(tmp_path), session_kind="preflight")
        result = await adapter._handle_permission_request(
            _FakePermissionRequest(**request_fields), {"session_id": "scout"}, config
        )
        assert result.kind == "reject"
        adapter._evaluate_permission.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_scout_denies_absolute_sibling_path(self, adapter: CopilotAdapter, tmp_path: Path) -> None:
        from backend.services.adapters.base_adapter import PermissionDecision

        adapter._evaluate_permission = AsyncMock(return_value=PermissionDecision.allow)
        result = await adapter._handle_permission_request(
            _FakePermissionRequest(kind="read", tool_name="view", path=str(tmp_path.parent / "other" / "src.py")),
            {"session_id": "scout"},
            _make_config(workspace_path=str(tmp_path), session_kind="preflight"),
        )
        assert result.kind == "reject"
        adapter._evaluate_permission.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_scout_read_does_not_override_policy_denial(self, adapter: CopilotAdapter, tmp_path: Path) -> None:
        from backend.services.adapters.base_adapter import PermissionDecision

        adapter._evaluate_permission = AsyncMock(return_value=PermissionDecision.deny)
        result = await adapter._handle_permission_request(
            _FakePermissionRequest(kind="read", tool_name="view", path="src.py"),
            {"session_id": "scout"},
            _make_config(workspace_path=str(tmp_path), session_kind="preflight"),
        )
        assert result.kind == "reject"
        adapter._evaluate_permission.assert_awaited_once()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("session_kind", ["job", "sidecar"])
    async def test_scout_guard_does_not_restrict_other_sessions(
        self, adapter: CopilotAdapter, tmp_path: Path, session_kind: str
    ) -> None:
        from backend.services.adapters.base_adapter import PermissionDecision

        adapter._evaluate_permission = AsyncMock(return_value=PermissionDecision.allow)
        result = await adapter._handle_permission_request(
            _FakePermissionRequest(kind="shell", tool_name="powershell", full_command_text="Get-Content src.py"),
            {"session_id": "ordinary"},
            _make_config(workspace_path=str(tmp_path), session_kind=session_kind),
        )
        assert result.kind == "approve-once"
        adapter._evaluate_permission.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_scout_sdk_configuration_keeps_reads_and_excludes_mutations(
        self, adapter: CopilotAdapter, tmp_path: Path
    ) -> None:
        from backend.services.tools.preflight_curator import _DISALLOWED_BUILTIN_TOOLS

        fake_client = _FakeCopilotClient()
        fake_client.create_session = AsyncMock(wraps=fake_client.create_session)
        fake_client.stop = AsyncMock()
        fake_client.force_stop = AsyncMock()
        config = _make_config(
            workspace_path=str(tmp_path),
            model="gpt-4o-mini",
            session_kind="preflight",
            disallowed_tools=_DISALLOWED_BUILTIN_TOOLS,
        )
        with patch("copilot.CopilotClient", return_value=fake_client):
            session_id = await adapter.create_session(config)
        try:
            assert adapter.get_session_kind(session_id) == "preflight"
            assert adapter._session_to_job[session_id] == config.job_id
            options = fake_client.create_session.call_args.kwargs
            assert options["model"] == "gpt-4o-mini"
            assert options["working_directory"] == str(tmp_path)
            excluded = set(options["excluded_tools"])
            assert {"bash", "powershell", "create_file", "str_replace_editor", "run_in_terminal"} <= excluded
            assert not excluded.intersection({"view", "glob", "grep", "read_file", "list_dir", "grep_search"})
            available = set(options.get("available_tools") or [])
            assert {"view", "glob", "grep"} <= available
            assert not available.intersection({"create", "write_powershell", "list_powershell", "task", "web_fetch"})
            assert callable(options["on_permission_request"])
        finally:
            await adapter.abort_session(session_id)

    @pytest.mark.asyncio
    async def test_scout_resume_restricts_sdk_to_read_search_tools(self, adapter: CopilotAdapter) -> None:
        fake_client = _FakeCopilotClient()
        fake_client.resume_session = AsyncMock(wraps=fake_client.resume_session)
        fake_client.stop = AsyncMock()
        fake_client.force_stop = AsyncMock()
        with patch("copilot.CopilotClient", return_value=fake_client):
            session_id = await adapter.create_session(
                _make_config(session_kind="preflight", resume_sdk_session_id="resumed-scout")
            )
        try:
            options = fake_client.resume_session.call_args.kwargs
            available = set(options.get("available_tools") or [])
            assert {"view", "glob", "grep"} <= available
            assert not available.intersection({"create", "write_powershell", "list_powershell", "task", "web_fetch"})
        finally:
            await adapter.abort_session(session_id)


# ---------------------------------------------------------------------------
# Tests: pause_tools / resume_tools — tool blocking
# ---------------------------------------------------------------------------


class TestPauseTools:
    _SESSION_ID = "test-session-pause"

    @pytest.mark.asyncio
    async def test_paused_session_denies_all_tools(self) -> None:
        """When a session is paused, all permission requests are immediately denied."""
        adapter = CopilotAdapter()
        adapter.set_job_id(self._SESSION_ID, "job-pause")
        adapter.pause_tools(self._SESSION_ID)

        config = _make_config()

        for kind in ("shell", "write", "url"):
            request = _FakePermissionRequest(kind=kind, full_command_text="echo hello")
            result = await adapter._handle_permission_request(
                request,
                {"session_id": self._SESSION_ID},
                config,
            )
            assert result.kind == "reject", f"{kind} should be denied while paused"

    @pytest.mark.asyncio
    async def test_resume_tools_lifts_block(self) -> None:
        """After resume_tools, permission requests go through the normal path."""
        adapter = CopilotAdapter()
        adapter.set_job_id(self._SESSION_ID, "job-pause")
        _install_auto_approve_router(adapter, "job-pause")

        adapter.pause_tools(self._SESSION_ID)
        adapter.resume_tools(self._SESSION_ID)

        config = _make_config()
        request = _FakePermissionRequest(kind="shell", full_command_text="echo hello")
        result = await adapter._handle_permission_request(
            request,
            {"session_id": self._SESSION_ID},
            config,
        )
        assert result.kind == "approve-once"

    @pytest.mark.asyncio
    async def test_cleanup_clears_paused_state(self) -> None:
        """_cleanup_session removes the session from the paused set."""
        adapter = CopilotAdapter()
        adapter.pause_tools(self._SESSION_ID)
        assert self._SESSION_ID in adapter._paused_sessions

        await adapter._cleanup_session(self._SESSION_ID)
        assert self._SESSION_ID not in adapter._paused_sessions
