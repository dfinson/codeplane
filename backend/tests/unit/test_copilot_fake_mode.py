"""Tests for CI fake-agent mode."""

from __future__ import annotations

import pytest

from backend.models.domain import AgentSDK, SessionConfig
from backend.services.adapters.adapter_registry import AdapterRegistry
from backend.services.adapters.fake_adapter import E2EFakeCopilotAdapter
from backend.services.completers.naming_service import NamingService
from backend.services.sidecar.session import SidecarSessionManager


def test_registry_uses_fake_adapter_in_e2e_mode(monkeypatch) -> None:
    monkeypatch.setenv("CODEPLANE_E2E_FAKE_AGENT", "1")

    registry = AdapterRegistry()
    adapter = registry.get_adapter(AgentSDK.copilot)

    assert adapter.__class__.__name__ == "E2EFakeCopilotAdapter"


@pytest.mark.asyncio
async def test_fake_model_cache_returns_static_models(monkeypatch) -> None:
    monkeypatch.setenv("CODEPLANE_E2E_FAKE_AGENT", "1")

    from backend.services.copilot_adapter._models import fetch_copilot_models_raw

    models = await fetch_copilot_models_raw()

    assert models == [
        {
            "id": "claude-sonnet-4-5-20250514",
            "name": "Claude Sonnet 4.5",
            "billing": {"multiplier": 1.0},
        }
    ]


@pytest.mark.asyncio
async def test_fake_adapter_returns_naming_json() -> None:
    svc = NamingService(SidecarSessionManager(E2EFakeCopilotAdapter()))

    title, description, branch, worktree = await svc.generate("Fix the bug in auth module")

    assert title
    assert description
    assert branch.startswith("fix/")
    assert worktree


@pytest.mark.asyncio
async def test_fake_adapter_writes_readme_through_a_file_write_tool(tmp_path) -> None:
    from backend.models.events import EventKind
    from backend.services.steps.tracker import _WRITE_TOOLS, _extract_file_path, _tool_args_to_str

    adapter = E2EFakeCopilotAdapter()
    session_id = await adapter.create_session(SessionConfig(workspace_path=str(tmp_path), prompt="Edit the readme"))
    events = [event async for event in adapter.stream_events(session_id)]

    kinds = [event.kind for event in events]
    completed = next(event for event in events if event.kind == EventKind.tool_call_completed)
    assistant = next(event for event in events if event.kind == EventKind.message_assistant)
    assert kinds.index(EventKind.tool_call_started) < kinds.index(EventKind.tool_call_completed)
    assert kinds.index(EventKind.tool_call_completed) < kinds.index(EventKind.file_edited)
    # Recipe steps take the last assistant text with no tool event after it, so the reply must follow the tools.
    assert kinds.index(EventKind.file_edited) < kinds.index(EventKind.message_assistant)
    assert kinds.index(EventKind.message_assistant) < kinds.index(EventKind.session_idle)
    assert completed.payload["tool_name"] in _WRITE_TOOLS
    assert completed.payload["success"] is True
    assert completed.payload["turn_id"] == assistant.payload["turn_id"]
    tool_args = _tool_args_to_str(completed.payload["arguments"])
    assert _extract_file_path(completed.payload["tool_name"], tool_args) == "README.md"


@pytest.mark.asyncio
async def test_fake_adapter_records_recipe_attempt_metadata(tmp_path) -> None:
    adapter = E2EFakeCopilotAdapter()
    config = SessionConfig(
        workspace_path=str(tmp_path),
        prompt="Review one item",
        recipe_run_id="run-1",
        step_instance_id="step-1",
        attempt_id="attempt-1",
        execution_epoch="epoch-3",
        execution_token="token-1",
    )

    session_id = await adapter.create_session(config)
    try:
        metadata = adapter._event_metadata(session_id)
        assert (metadata.recipe_run_id, metadata.step_instance_id, metadata.attempt_id) == (
            "run-1",
            "step-1",
            "attempt-1",
        )
        assert (metadata.execution_epoch, metadata.execution_token) == ("epoch-3", "token-1")
        assert adapter._session_workspaces[session_id] == str(tmp_path)
    finally:
        await adapter.abort_session(session_id)
