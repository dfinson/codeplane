"""Application-owned policy reload and preserved approval-batcher behavior."""

from __future__ import annotations

import contextlib
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from backend.models.events import EventKind, SessionEvent, new_event
from backend.services.action_policy.batcher import ApprovalBatcher
from backend.services.action_policy.classifier import Preset
from backend.services.action_policy.standalone_router import StandalonePolicyRouter
from backend.services.events.event_bus import EventBus

# ---------------------------------------------------------------------------
# ApprovalBatcher.set_batch_window
# ---------------------------------------------------------------------------


class TestBatcherSetWindow:
    def test_set_batch_window_updates_value(self) -> None:
        bus = EventBus()
        batcher = ApprovalBatcher(event_bus=bus, batch_window_seconds=5.0)
        assert batcher._batch_window == 5.0
        batcher.set_batch_window(10.0)
        assert batcher._batch_window == 10.0

    def test_set_batch_window_affects_new_batches(self) -> None:
        bus = EventBus()
        batcher = ApprovalBatcher(event_bus=bus, batch_window_seconds=5.0)
        batcher.set_batch_window(2.0)
        assert batcher._batch_window == 2.0


# ---------------------------------------------------------------------------
# _on_policy_settings_changed
# ---------------------------------------------------------------------------


class TestOnPolicySettingsChanged:
    """Tests for RuntimeService._on_policy_settings_changed (governance rewire)."""

    async def test_ignores_non_policy_events(self) -> None:
        svc = _make_runtime_service()
        event = new_event(session_id="j1", kind=EventKind.job_created, payload={})
        await svc._on_policy_settings_changed(event)
        svc._session_factory.assert_not_called()

    async def test_no_op_when_no_running_jobs(self) -> None:
        svc = _make_runtime_service()
        event = _make_policy_event()
        # Empty _policy_routers → returns before any DB access or rebuild.
        await svc._on_policy_settings_changed(event)
        svc._session_factory.assert_not_called()

    async def test_reloads_policy_for_running_jobs(self) -> None:
        svc = _make_runtime_service()

        router = StandalonePolicyRouter(
            pin=MagicMock(),
            execution_epoch="epoch",
            policy=MagicMock(),
            authority=MagicMock(),
            contracts=MagicMock(),
            events=svc._event_bus,
            checkpoint=MagicMock(),
            git=MagicMock(),
            job_is_current=AsyncMock(),
        )
        svc._policy_routers["job-1"] = router

        mock_batcher = MagicMock()
        svc._policy_batchers["job-1"] = mock_batcher

        mock_adapter = MagicMock()
        svc._adapter_registry._adapters = {"claude": mock_adapter}

        mock_repo = _make_policy_repo(preset="locked", batch_window=3.0)
        mock_job_repo = _make_job_repo(preset="locked")

        with (
            patch("backend.persistence.policy_repo.PolicyRepository", return_value=mock_repo),
            patch("backend.persistence.job_repo.JobRepository", return_value=mock_job_repo),
        ):
            svc._session_factory = _make_session_factory(AsyncMock())
            await svc._on_policy_settings_changed(_make_policy_event())

        mock_repo.get_usd_ceilings.assert_awaited_once()
        # Batcher window updated + adapter policy pushed with the new preset.
        mock_batcher.set_batch_window.assert_called_once_with(3.0)
        mock_adapter.update_repo_policy.assert_called_once()
        call_args = mock_adapter.update_repo_policy.call_args
        assert call_args[0][0] == "job-1"
        policy = call_args[0][1]
        assert policy.preset == Preset.locked
        assert router._policy is policy
        assert svc._repo_policies["job-1"] is policy

    async def test_skips_jobs_that_finish_mid_reload(self) -> None:
        svc = _make_runtime_service()

        mock_adapter = MagicMock()
        svc._adapter_registry._adapters = {"claude": mock_adapter}
        svc._policy_routers["job-1"] = MagicMock()

        mock_repo = _make_policy_repo(preset="supervised", batch_window=5.0)

        # The per-job preset lookup removes the job from the registry mid-handler
        # (it finished) — the enforcement loop must then skip it.
        def _pop_job(jid: str) -> Any:
            svc._policy_routers.pop(jid, None)
            job = MagicMock()
            job.preset = "supervised"
            return job

        mock_job_repo = MagicMock()
        mock_job_repo.get = AsyncMock(side_effect=_pop_job)

        with (
            patch("backend.persistence.policy_repo.PolicyRepository", return_value=mock_repo),
            patch("backend.persistence.job_repo.JobRepository", return_value=mock_job_repo),
        ):
            svc._session_factory = _make_session_factory(AsyncMock())
            await svc._on_policy_settings_changed(_make_policy_event())

        mock_adapter.update_repo_policy.assert_not_called()


class _StopAuthorizeError(Exception):
    pass


class TestNativeTrustedRead:
    """Native read classification decides whether the model review runs at all."""

    @staticmethod
    async def _local_for(tmp_path: Any, tool_name: str, **request: Any) -> Any:
        from types import SimpleNamespace

        from backend.models.session_event import EventMetadata
        from backend.services.action_policy.classifier import RepoPolicy
        from backend.services.action_policy.session_policy import PermissionInvocation
        from backend.services.auth.permission_policy import PermissionRequest

        captured: dict[str, Any] = {}

        async def authorize(**kwargs: Any) -> Any:
            captured.update(kwargs)
            raise _StopAuthorizeError

        router = StandalonePolicyRouter(
            pin=SimpleNamespace(job_id="job-1"),
            execution_epoch="epoch",
            policy=RepoPolicy(),
            authority=SimpleNamespace(authorize=authorize),
            contracts=SimpleNamespace(require_available=MagicMock(), bind_handle=AsyncMock()),
            events=EventBus(),
            checkpoint=MagicMock(),
            git=MagicMock(),
            job_is_current=AsyncMock(return_value=True),
        )
        invocation = PermissionInvocation(
            job_id="job-1",
            session_id="session",
            provider="copilot",
            metadata=EventMetadata(run_id="session", execution_epoch="epoch", execution_token="token"),
            workspace=str(tmp_path),
            protected_paths=(),
            request=PermissionRequest(kind="read", workspace_path=str(tmp_path), **request),
            tool_name=tool_name,
            arguments_json='{"pattern": "codeplane"}',
            is_current=AsyncMock(return_value=True),
        )
        with contextlib.suppress(_StopAuthorizeError):
            await router.authorize_permission(invocation)
        return captured["local"]

    async def test_tool_discovery_is_a_trusted_read(self, tmp_path: Any) -> None:
        assert (await self._local_for(tmp_path, "tool_search_tool")).trusted_file_read

    async def test_tool_discovery_with_a_command_or_path_is_not_trusted(self, tmp_path: Any) -> None:
        assert not (await self._local_for(tmp_path, "tool_search_tool", full_command_text="ls")).trusted_file_read
        outside = str(tmp_path.parent / "elsewhere")
        assert not (await self._local_for(tmp_path, "tool_search_tool", path=outside)).trusted_file_read

    async def test_pathless_file_read_still_needs_review(self, tmp_path: Any) -> None:
        assert not (await self._local_for(tmp_path, "read")).trusted_file_read


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_policy_event() -> SessionEvent:
    return new_event(session_id="", kind=EventKind.policy_settings_changed, payload={})


def _make_policy_repo(*, preset: str, batch_window: float) -> MagicMock:
    """A PolicyRepository stub for the slimmed reload (config + mcp + usd only)."""
    repo = MagicMock()
    repo.get_config = AsyncMock(return_value={"preset": preset, "batch_window_seconds": batch_window})
    repo.list_mcp_configs = AsyncMock(return_value=[])
    repo.get_usd_ceilings = AsyncMock(return_value={})
    return repo


def _make_job_repo(*, preset: str) -> MagicMock:
    job = MagicMock()
    job.preset = preset
    repo = MagicMock()
    repo.get = AsyncMock(return_value=job)
    return repo


def _make_session_factory(mock_session: AsyncMock) -> Any:
    """Create a mock async session factory."""
    factory = MagicMock()

    class _FakeCtx:
        async def __aenter__(self) -> AsyncMock:
            return mock_session

        async def __aexit__(self, *args: Any) -> None:
            pass

    factory.return_value = _FakeCtx()
    factory.side_effect = None
    return factory


def _make_runtime_service() -> Any:
    """Create a minimal RuntimeService for testing event handlers."""
    from backend.services.runtime import RuntimeService

    svc = object.__new__(RuntimeService)
    svc._event_bus = EventBus()
    svc._policy_routers = {}
    svc._repo_policies = {}
    svc._policy_batchers = {}
    svc._adapter_registry = MagicMock()
    svc._adapter_registry._adapters = {}
    svc._session_factory = MagicMock()
    svc._standalone_governance = None
    return svc
