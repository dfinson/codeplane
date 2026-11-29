"""Finished Copilot transcripts import whole through the canonical event pipeline."""

from __future__ import annotations

import hashlib
import json
import struct
from datetime import UTC, datetime

import pytest
from sqlalchemy import event as sa_event
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.models.db import Base, StepRow
from backend.persistence.database import _set_sqlite_pragmas
from backend.persistence.event_repo import EventRepository
from backend.persistence.job_repo import JobRepository
from backend.persistence.project_repo import ProjectRepository
from backend.services.ingest._base import _NativeIdentity
from backend.services.ingest.session_import import (
    TranscriptDivergedError,
    decode_record,
    import_transcript,
    import_turns,
    next_session_number,
    transcript_messages,
)
from backend.tests.unit.conftest import make_job

_ANCHOR = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)


def _record(kind: str, data: dict, second: int) -> dict:
    return {"type": kind, "id": f"{kind}-{second}", "timestamp": f"2026-11-20T12:00:{second:02d}Z", "data": data}


def _transcript() -> list[dict]:
    return [
        _record("session.start", {"context": {"cwd": "/repos/test"}}, 0),
        _record("user.message", {"content": "Inspect the fixture"}, 1),
        _record("assistant.message", {"content": "Reading it now"}, 2),
        _record("tool.execution_start", {"toolCallId": "c1", "toolName": "view", "arguments": {"path": "a.py"}}, 3),
        _record("tool.execution_complete", {"toolCallId": "c1", "success": True, "result": {"content": "body"}}, 4),
        _record("session.shutdown", {"shutdownType": "normal"}, 5),
        _record("session.resume", {}, 6),
        _record("user.message", {"content": "Continue"}, 7),
        _record("assistant.message", {"content": "Done"}, 8),
        _record("session.shutdown", {"shutdownType": "normal"}, 9),
    ]


@pytest.fixture
async def factory(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'import.db'}")
    sa_event.listen(engine.sync_engine, "connect", _set_sqlite_pragmas)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_factory() as session:
        await ProjectRepository(session).create("proj-1", "Fixture", ["/repos/test"])
        await JobRepository(session).create(make_job(state="completed", sdk_session_id="app-1"))
        await session.commit()
    try:
        yield session_factory
    finally:
        await engine.dispose()


def test_decode_record_matches_bounded_decoder_for_ordinary_records():
    bounded = _NativeIdentity("copilot", "app-1", "job-1", _ANCHOR).decoder
    unbounded = _NativeIdentity("copilot", "app-1", "job-1", _ANCHOR).decoder
    for index, raw in enumerate(_transcript()):
        assert decode_record(unbounded, raw, index) == bounded.decode(raw, index)


def test_run_numbers_follow_resume_and_start_after_shutdown():
    assert next_session_number(0, False, "user.message") == 1
    assert next_session_number(1, False, "session.start") == 1
    assert next_session_number(1, True, "session.start") == 2
    assert next_session_number(2, False, "session.resume") == 3
    assert next_session_number(3, True, "session.shutdown_metrics") == 3


async def test_transcript_imports_events_steps_and_run_numbers(factory, tmp_path):
    path = tmp_path / "events.jsonl"
    path.write_text("".join(json.dumps(item) + "\n" for item in _transcript()), encoding="utf-8")

    result = await import_transcript(factory, job_id="job-1", source_id="app-1", path=path, anchor=_ANCHOR)

    async with factory() as session:
        events = await EventRepository(session).list_all_events_by_job("job-1")
        steps = (await session.execute(select(StepRow).where(StepRow.job_id == "job-1"))).scalars().all()
    assert result.records == 10
    assert result.session_count == 2
    assert result.events == len(events)
    assert len({event.id for event in events}) == len(events)
    numbers = {
        event.payload["content"]: event.payload["session_number"]
        for event in events
        if event.kind in {"message.user", "message.assistant"}
    }
    assert numbers["Inspect the fixture"] == 1
    assert numbers["Continue"] == 2
    completion = next(event for event in events if event.kind == "tool.call.completed")
    assert completion.payload["tool_name"] == "view"
    assert steps
    assert {step.timing_source for step in steps} == {"source"}
    assert all(step.status != "running" for step in steps)


async def test_oversized_record_is_stored_whole(factory, tmp_path):
    content = "x" * (3 * 1024 * 1024)
    path = tmp_path / "events.jsonl"
    records = [_record("user.message", {"content": "Large"}, 1), _record("assistant.message", {"content": content}, 2)]
    path.write_text("".join(json.dumps(item) + "\n" for item in records), encoding="utf-8")

    await import_transcript(factory, job_id="job-1", source_id="app-1", path=path, anchor=_ANCHOR)

    async with factory() as session:
        events = await EventRepository(session).list_all_events_by_job("job-1")
    assistant = next(event for event in events if event.kind == "message.assistant")
    assert assistant.payload["content"] == content
    assert assistant.raw_event == records[1]


async def test_blank_and_malformed_lines_are_kept_in_order_and_torn_tail_is_deferred(factory, tmp_path):
    first = _record("user.message", {"content": "Before"}, 1)
    second = _record("assistant.message", {"content": "After"}, 2)
    path = tmp_path / "events.jsonl"
    path.write_bytes(
        json.dumps(first).encode() + b"\n\n{not json\n" + json.dumps(second).encode() + b"\n" + b'{"type": "user.mes'
    )

    result = await import_transcript(factory, job_id="job-1", source_id="app-1", path=path, anchor=_ANCHOR)

    async with factory() as session:
        events = await EventRepository(session).list_all_events_by_job("job-1")
    logs = [event for event in events if event.kind == "log"]
    assert result.records == 4
    assert result.malformed_lines == 1
    assert result.unterminated_tail is True
    assert [event.payload["context"]["record_index"] for event in logs] == [2]
    assert "{not json" in logs[0].payload["message"]
    prefix = bytes(32)
    for canonical in (
        json.dumps(first, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(),
        b"",
        b"{not json",
        json.dumps(second, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(),
    ):
        prefix = hashlib.sha256(prefix + struct.pack(">Q", len(canonical)) + canonical).digest()
    assert result.prefix_sha256 == prefix.hex()


async def test_rerun_appends_only_new_records_after_a_matching_prefix(factory, tmp_path):
    records = _transcript()
    path = tmp_path / "events.jsonl"
    path.write_text("".join(json.dumps(item) + "\n" for item in records[:6]), encoding="utf-8")
    first = await import_transcript(factory, job_id="job-1", source_id="app-1", path=path, anchor=_ANCHOR)
    async with factory() as session:
        before = await EventRepository(session).list_all_events_by_job("job-1")
        steps_before = (await session.execute(select(StepRow).where(StepRow.job_id == "job-1"))).scalars().all()

    path.write_text("".join(json.dumps(item) + "\n" for item in records), encoding="utf-8")
    second = await import_transcript(
        factory,
        job_id="job-1",
        source_id="app-1",
        path=path,
        anchor=_ANCHOR,
        skip_records=first.records,
        expected_prefix=first.prefix_sha256,
    )
    unchanged = await import_transcript(
        factory,
        job_id="job-1",
        source_id="app-1",
        path=path,
        anchor=_ANCHOR,
        skip_records=second.records,
        expected_prefix=second.prefix_sha256,
    )

    async with factory() as session:
        after = await EventRepository(session).list_all_events_by_job("job-1")
        steps = (await session.execute(select(StepRow).where(StepRow.job_id == "job-1"))).scalars().all()
    full = await import_transcript(
        factory, job_id="job-1", source_id="app-1", path=path, anchor=_ANCHOR, skip_records=10
    )
    assert (first.records, second.records, unchanged.events) == (6, 10, 0)
    assert second.session_count == 2
    assert full.prefix_sha256 == second.prefix_sha256
    assert [event.id for event in after[: len(before)]] == [event.id for event in before]
    continued = next(event for event in after if event.payload.get("content") == "Continue")
    assert continued.payload["session_number"] == 2
    assert len({step.step_number for step in steps}) == len(steps) > len(steps_before)

    path.write_text("".join(json.dumps(item) + "\n" for item in records[1:]), encoding="utf-8")
    with pytest.raises(TranscriptDivergedError):
        await import_transcript(
            factory,
            job_id="job-1",
            source_id="app-1",
            path=path,
            anchor=_ANCHOR,
            skip_records=second.records,
            expected_prefix=second.prefix_sha256,
        )


async def test_saved_turns_import_as_messages_and_rerun_appends(factory):
    turns = [
        ("Fix it", "Fixed", datetime(2026, 11, 20, 12, 1, tzinfo=UTC)),
        ("", "Only an answer", datetime(2026, 11, 20, 12, 2, tzinfo=UTC)),
    ]
    first = await import_turns(factory, job_id="job-1", source_id="app-1", turns=turns, anchor=_ANCHOR)
    turns.append(("More", None, datetime(2026, 11, 20, 12, 3, tzinfo=UTC)))
    second = await import_turns(
        factory,
        job_id="job-1",
        source_id="app-1",
        turns=turns,
        anchor=_ANCHOR,
        skip_records=first.records,
        expected_prefix=first.prefix_sha256,
    )

    async with factory() as session:
        events = await EventRepository(session).list_all_events_by_job("job-1")
    messages = [
        (event.kind, event.payload["content"], event.timestamp.astimezone(UTC).minute)
        for event in events
        if event.kind in {"message.user", "message.assistant"}
    ]
    assert (first.records, second.records) == (3, 4)
    assert messages == [
        ("message.user", "Fix it", 1),
        ("message.assistant", "Fixed", 1),
        ("message.assistant", "Only an answer", 2),
        ("message.user", "More", 3),
    ]


def test_transcript_messages_returns_user_and_assistant_text(tmp_path):
    path = tmp_path / "events.jsonl"
    path.write_text("".join(json.dumps(item) + "\n" for item in _transcript()), encoding="utf-8")

    messages = list(transcript_messages(path, "app-1", _ANCHOR))

    assert [(message.role, message.content) for message in messages] == [
        ("user", "Inspect the fixture"),
        ("assistant", "Reading it now"),
        ("user", "Continue"),
        ("assistant", "Done"),
    ]
