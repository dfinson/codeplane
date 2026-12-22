"""Activity projection: the table of contents shown beside a job's transcript."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from backend.models.events import EventKind, EventMetadata, SessionEvent, new_event
from backend.services.events.activity_projection import ActivityProjection


class _RecordingBus:
    def __init__(self) -> None:
        self.events: list[SessionEvent] = []

    async def publish(self, event: SessionEvent) -> None:
        self.events.append(event)

    def summaries(self) -> list[dict]:
        return [event.payload for event in self.events if event.kind == EventKind.turn_summary]


_META = EventMetadata(execution_epoch="epoch")


def _event(kind: EventKind, payload: dict) -> SessionEvent:
    return new_event("job-1", kind, payload, metadata=_META)


@pytest.mark.asyncio
async def test_plan_step_names_activity_and_each_turn_is_titled_by_its_own_work() -> None:
    bus = _RecordingBus()
    projection = ActivityProjection(bus)  # type: ignore[arg-type]
    plan = {"plan_step_id": "ps-1", "plan_label": "Add the retry budget"}

    await projection.push(
        _event(
            EventKind.tool_call_completed,
            {
                **plan,
                "turn_id": "t1",
                "tool_name": "report_intent",
                "arguments": '{"intent": "Reading the retry code"}',
            },
        )
    )
    await projection.push(
        _event(EventKind.tool_call_completed, {**plan, "turn_id": "t2", "tool_name": "str_replace_editor"})
    )
    await projection.close("job-1", datetime.now(UTC))

    summaries = bus.summaries()
    assert {s["activity_label"] for s in summaries} == {"Add the retry budget"}
    assert [(s["turn_id"], s["title"]) for s in summaries if s["activity_status"] == "active"] == [
        ("t1", "Reading the retry code"),
        ("t2", "Editing files"),
    ]
    assert [s["is_new_activity"] for s in summaries if s["activity_status"] == "active"] == [True, False]
    closed = [s for s in summaries if s["activity_status"] == "done"]
    assert len(closed) == 1 and closed[0]["label_source"] == "plan"
    assert all(s["title"] != "Work in progress" for s in summaries)


@pytest.mark.asyncio
async def test_nameless_completion_after_restart_never_titles_a_turn() -> None:
    bus = _RecordingBus()
    projection = ActivityProjection(bus)  # type: ignore[arg-type]

    await projection.push(_event(EventKind.tool_call_completed, {"turn_id": "t1", "tool_name": "tool"}))
    await projection.push(_event(EventKind.tool_call_completed, {"turn_id": "t1", "tool_name": ""}))
    await projection.push(_event(EventKind.tool_call_completed, {"turn_id": "t1", "tool_name": "grep"}))

    titles = {s["title"] for s in bus.summaries()}
    assert not any(title.startswith("Using") for title in titles)
    assert "tool" not in titles


@pytest.mark.asyncio
async def test_turn_title_only_strengthens_and_operator_request_starts_a_new_activity() -> None:
    bus = _RecordingBus()
    projection = ActivityProjection(bus)  # type: ignore[arg-type]

    await projection.push(_event(EventKind.message_user, {"content": "Fix the flaky login test"}))
    await projection.push(_event(EventKind.tool_call_completed, {"turn_id": "t1", "tool_name": "grep"}))
    await projection.push(_event(EventKind.message_assistant, {"turn_id": "t1", "content": "The token expires early."}))
    await projection.push(_event(EventKind.tool_call_completed, {"turn_id": "t1", "tool_name": "bash"}))
    await projection.push(_event(EventKind.message_user, {"content": "Also update the changelog"}))

    summaries = bus.summaries()
    first, second = summaries[0]["activity_id"], summaries[-1]["activity_id"]
    assert first != second
    turn_titles = [s["title"] for s in summaries if s["turn_id"] == "t1" and s["activity_status"] == "active"]
    # A weaker tool action never replaces the prose the agent wrote for this turn.
    assert turn_titles == ["Searching the code", "The token expires early."]
    assert {s["activity_label"] for s in summaries if s["activity_id"] == first} == {"Fix the flaky login test"}
    assert any(s["activity_id"] == first and s["activity_status"] == "done" for s in summaries)


@pytest.mark.asyncio
async def test_replay_restores_state_without_reannouncing() -> None:
    bus = _RecordingBus()
    projection = ActivityProjection(bus)  # type: ignore[arg-type]
    request = _event(EventKind.message_user, {"content": "Fix the flaky login test"})

    await projection.push(request, replay=True)
    await projection.push(_event(EventKind.tool_call_completed, {"turn_id": "t1", "tool_name": "grep"}))

    summaries = bus.summaries()
    assert [s["is_new_activity"] for s in summaries] == [False]
    assert summaries[0]["activity_label"] == "Fix the flaky login test"


@pytest.mark.asyncio
async def test_checkpoint_saved_before_file_titles_existed_still_restores() -> None:
    projection = ActivityProjection(_RecordingBus())  # type: ignore[arg-type]
    await projection.push(_event(EventKind.message_user, {"content": "Fix the flaky login test"}))
    saved = projection.snapshot()
    for entry in saved:
        del entry["files"]

    restored = ActivityProjection(_RecordingBus())  # type: ignore[arg-type]
    restored.restore(saved)

    assert [entry["files"] for entry in restored.snapshot()] == [{}]


@pytest.mark.asyncio
async def test_turn_titles_name_the_specific_work_without_absolute_paths() -> None:
    bus = _RecordingBus()
    projection = ActivityProjection(bus)  # type: ignore[arg-type]

    await projection.push(
        _event(
            EventKind.tool_call_completed,
            {
                "turn_id": "t1",
                "tool_name": "powershell",
                "arguments": '{"command": "git status", "description": "Inspect repo"}',
            },
        )
    )
    for path in ("C:\\\\work\\\\README.md", "C:\\\\work\\\\src\\\\format.ts"):
        await projection.push(
            _event(
                EventKind.tool_call_completed,
                {"turn_id": "t2", "tool_name": "edit", "arguments": '{"path": "' + path + '"}'},
            )
        )
    await projection.push(
        _event(
            EventKind.tool_call_completed,
            {"turn_id": "t3", "tool_name": "bash", "arguments": '{"command": "node --test | tee out.log"}'},
        )
    )
    await projection.close("job-1", datetime.now(UTC))

    summaries = bus.summaries()
    latest = {s["turn_id"]: s["title"] for s in summaries if s["activity_status"] == "active"}
    assert latest == {"t1": "Inspect repo", "t2": "Edit README.md, format.ts", "t3": "Run node --test"}
    assert all("C:" not in s["title"] for s in summaries)
    # No operator request or agent plan named this work, so the heading is left for refinement.
    assert {s["activity_label"] for s in summaries} == {""}
    closed = [s for s in summaries if s["activity_status"] == "done"]
    assert len(closed) == 1 and closed[0]["turn_id"] == "t1"
