from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, patch

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.models.db import JobRow, ProjectRow
from backend.models.domain import JobState
from backend.models.events import EventKind, EventMetadata, new_event
from backend.persistence.catalog_repo import CatalogRepository
from backend.persistence.event_repo import EventRepository
from backend.persistence.execution_profile_repo import ExecutionProfileRepository
from backend.persistence.job_repo import JobRepository
from backend.services.catalog import CatalogService
from backend.services.catalog.factories import discover
from backend.services.events.event_bus import EventBus
from backend.services.events.factory_phases import FactoryObserver, native_stage, observe_signal
from backend.services.events.tool_pairing import ToolPairing
from backend.tests.schema import create_schema
from backend.tests.unit.conftest import make_job

if TYPE_CHECKING:
    from pathlib import Path


async def test_native_record_and_phase_reports_are_bound_to_the_workspace(tmp_path: Path) -> None:
    agents = tmp_path / "agents"
    agents.mkdir()
    (agents / "factory.agent.md").write_text(
        "---\nname: factory\n---\n## Run record\n`~/.cohortex/factory/runs/<owner>/<repo>/<branch>.json`\n"
        "- `stage`: `specify`, `approve`, `build`, `review`, `hold` or `done`;\n"
    )
    skill = tmp_path / "skills/lanes"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "Call `report` with kind `phase` when each stage starts: "
        "`Specify`, `Review spec`, `Implement`, `Spar`, `PR open` and `Done`."
    )
    definition = await discover(tmp_path)
    assert definition
    (flow,) = definition.workflows
    assert flow.phases == ["specify", "approve", "build", "review", "hold", "done"]
    job = make_job(agent="factory", worktree_path=str(tmp_path), branch="one")
    record = tmp_path / "owner/test/one.json"
    record.parent.mkdir(parents=True)
    data = dict(repository="owner/test", branch="one", worktree=str(tmp_path), stage="build")
    record.write_text(json.dumps(data))
    assert native_stage(tmp_path, job) == "build"
    job.branch = "feature/one"
    nested = record.parent / "feature/one.json"
    nested.parent.mkdir()
    nested.write_text(json.dumps({**data, "branch": job.branch}))
    assert native_stage(tmp_path, job) == "build"
    job.branch = "one"
    record.write_text(json.dumps({**data, "branch": "other"}))
    assert native_stage(tmp_path, job) is None
    job.branch = "../one"
    assert native_stage(tmp_path, job) is None
    job.branch = "one"
    for report, expected in [("Spar", "review"), ("Implement", "build"), ("PR open", "hold"), ("new", None)]:
        event = new_event(
            job.id,
            EventKind.tool_call_started,
            {
                "tool_name": "foreman-lane-tools-report",
                "arguments": {"kind": "phase", "phase": report, "lane": "a"},
            },
        )
        assert observe_signal(flow, event, bound=True) == (expected, "a")
        assert observe_signal(flow, event, bound=False) is None


async def test_skill_workflow_requires_an_invocation_not_a_mention(tmp_path: Path) -> None:
    (tmp_path / "README.md").write_text(
        "## The Basic Workflow\n1. **design** - start\n2. **dispatch** or **execute** - code\n3. **finish** - end\n"
    )
    for name in ("design", "dispatch", "execute", "finish"):
        skill = tmp_path / "skills" / name
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text(f"---\nname: {name}\n---\n")
    definition = await discover(tmp_path)
    assert definition
    (flow,) = definition.workflows
    assert flow.phases == ["design", "dispatch", "finish"]
    assert observe_signal(flow, new_event("j", "message.user", {"content": "finish"}), bound=False) is None
    event = new_event(
        "j",
        "tool.call.started",
        {"tool_name": "skill", "arguments": {"skill": "execute"}},
        metadata=EventMetadata(run_id="session"),
    )
    assert observe_signal(flow, event, bound=False) == ("dispatch", None)
    pairing = ToolPairing()
    start = new_event("j", "tool.call.started", {**event.payload, "tool_call_id": "1"})
    assert pairing.process(start) is None
    paired = pairing.process(new_event("j", "tool.call.completed", {"tool_call_id": "1", "success": True}))
    assert paired and not isinstance(paired, list)
    assert observe_signal(flow, paired, bound=False) == ("dispatch", None)
    failed = new_event("j", "tool.call.completed", {**event.payload, "success": False})
    assert observe_signal(flow, failed, bound=False) is None
    orphan = pairing.process(start.model_copy(update={"kind": "tool.call.completed"}))
    assert orphan and not isinstance(orphan, list)
    assert observe_signal(flow, orphan, bound=False) is None


async def test_phase_replay_repair_and_unknown_do_not_resolve_approval(tmp_path: Path) -> None:
    root = tmp_path / "workflows"
    root.mkdir()
    path = root / "workflow.yml"
    path.write_text("workflow: {id: ship}\nsteps: [{id: plan}, {id: build}, {id: review}]")
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'board.db'}")
    async with engine.begin() as conn:
        await create_schema(conn)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    now = datetime.now(UTC)
    async with sessions.begin() as session:
        session.add(ProjectRow(id="proj-1", name="p", created_at=now, updated_at=now))
        await session.flush()
        await JobRepository(session).create(make_job(state=JobState.waiting_for_approval))
    async with sessions() as session:
        catalog = CatalogService(CatalogRepository(session))
        source = await catalog.add_source(kind="local", local_path=str(tmp_path))
        await catalog.sync_source(source.id)
        await session.commit()
    bus = EventBus()
    listener = AsyncMock()
    bus.subscribe(listener)
    host = SimpleNamespace(_session_factory=sessions, _event_bus=bus, execution_epoch="live", _agent_sessions={})
    observer = FactoryObserver(host, None)
    for phase, run, seq in [
        ("plan", "r", 1),
        ("review", "r", 3),
        ("build", "r", 4),
        ("plan", "old", 5),
        ("plan", "r", 2),
        ("build", "r", 6),
        ("review", "r", 5),
        ("unmapped", "r", 7),
    ]:
        await observer.process(
            new_event(
                "job-1",
                "workflow.node_started",
                {"workflow_id": "ship", "node_id": phase},
                metadata=EventMetadata(run_id=run, sequence=seq),
            )
        )
    assert [call.args[0].payload["factory"]["phase"] for call in listener.call_args_list] == [
        "plan",
        "review",
        "build",
        None,
    ]
    await engine.dispose()
    async with sessions() as session:
        last = (await EventRepository(session).factory_positions(["job-1"]))["job-1"]
        assert last.payload["factory"]["workflow_id"] == "ship"
        assert last.payload["factory"]["phase"] is None
        assert last.metadata.run_id == "r"
        job = await JobRepository(session).get("job-1")
        assert job and job.state == JobState.waiting_for_approval
    async with sessions.begin() as session:
        row = await session.get(JobRow, "job-1")
        assert row
        row.session_count += 1
    host._agent_sessions = {"job-1": SimpleNamespace(session_id="new")}
    for run in ["r", "new", "r"]:
        await observer.process(
            new_event(
                "job-1",
                "workflow.step_started",
                {
                    "workflow_id": "ship",
                    "step_id": "review" if run == "r" else "build",
                },
                metadata=EventMetadata(run_id=run, sequence=1),
            )
        )
    assert listener.call_count == 5 and listener.call_args.args[0].metadata.run_id == "new"
    host._agent_sessions.clear()
    async with sessions.begin() as session:
        row = await session.get(JobRow, "job-1")
        assert row
        row.session_count += 1
        row.external_session_id = "attached"
    for run in ["old-attachment", "attached"]:
        await observer.process(
            new_event(
                "job-1",
                "workflow.step_started",
                {
                    "workflow_id": "ship",
                    "step_id": "review",
                },
                metadata=EventMetadata(run_id=run),
            )
        )
    assert listener.call_count == 6 and listener.call_args.args[0].metadata.run_id == "attached"
    await engine.dispose()


async def test_profile_item_binding_and_first_activity_estimate(tmp_path: Path) -> None:
    (tmp_path / "workflow.yml").write_text("workflow: {id: ship}\nsteps: [{id: plan}, {id: build, skill: code}]")
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'profiles.db'}")
    async with engine.begin() as conn:
        await create_schema(conn)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    now = datetime.now(UTC)
    async with sessions() as session:
        session.add(ProjectRow(id="proj-1", name="p", created_at=now, updated_at=now))
        await session.flush()
        catalog = CatalogService(CatalogRepository(session))
        source = await catalog.add_source(kind="local", local_path=str(tmp_path), name="library")
        await catalog.sync_source(source.id)
        for item in ("unrelated", "code"):
            await ExecutionProfileRepository(session).create(
                profile_id=item,
                revision_id=item,
                name=item,
                builtin=False,
                is_default=False,
                spec_json=json.dumps({"skills": [{"source": "library", "item": item}]}),
                checksum=item,
                now=now,
            )
            await session.flush()
            await JobRepository(session).create(make_job(id=item, profile_id=item, profile_revision_id=item))
        await session.commit()
    host = SimpleNamespace(
        _session_factory=sessions, _event_bus=EventBus(), _agent_sessions={}, _job_contract_pins={"code": object()}
    )
    observer = FactoryObserver(host, AsyncMock())
    ready = asyncio.Event()

    async def infer(*args, **kwargs):
        await ready.wait()
        return SimpleNamespace(phase="build", quote="building now")

    with patch("backend.services.events.factory_phases.complete_structured", side_effect=infer):
        await observer.process(new_event("unrelated", EventKind.job_created, {}))
        await observer.process(
            new_event(
                "unrelated",
                EventKind.tool_call_completed,
                {
                    "tool_name": "skill",
                    "arguments": {"skill": "another-library:code"},
                    "success": True,
                },
            )
        )
        await observer.process(new_event("code", EventKind.message_assistant, {"content": "I am building now"}))
        ready.set()
        await asyncio.gather(*observer.estimates.values())
    async with sessions() as session:
        positions = await EventRepository(session).factory_positions(["code", "unrelated"])
        assert "unrelated" not in positions
        factory = positions["code"].payload["factory"]
        assert factory["phase"] == "build" and factory["inferred"]
    await engine.dispose()
