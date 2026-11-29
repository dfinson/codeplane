"""Copilot app sessions plan and stage as native CodePlane jobs, chats and projects."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import event as sa_event
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.models.db import Base
from backend.models.domain import JobState, Resolution
from backend.persistence.chat_repo import ChatRepository
from backend.persistence.database import _set_sqlite_pragmas
from backend.persistence.event_repo import EventRepository
from backend.persistence.job_repo import JobRepository
from backend.persistence.project_repo import ProjectRepository
from backend.persistence.source_session_link_repo import RollbackRefusedError, SourceSessionLinkRepository
from backend.services.ingest import copilot_app_import
from backend.services.ingest.copilot_app_import import (
    SOURCE_SYSTEM,
    WORKTREES_DIRNAME,
    StageScope,
    TargetState,
    build_plan,
    default_cutoff,
    load_target_state,
    rollback_run,
    stage_import,
)
from backend.services.ingest.copilot_app_source import (
    AppProject,
    AppSession,
    AppWorkspace,
    AppWorktree,
    SourcePaths,
    SourceSnapshot,
    StoreSession,
    normalize_path,
)
from backend.tests.unit.conftest import make_job

if TYPE_CHECKING:
    from pathlib import Path

NOW = datetime(2026, 11, 26, 12, 0, tzinfo=UTC)
RECENT = NOW - timedelta(days=2)
OLD = NOW - timedelta(days=40)


class FakeGit:
    def __init__(self, ahead: dict[str, int] | None = None) -> None:
        self.ahead = ahead or {}

    def branch_exists(self, repo: str, branch: str) -> bool:
        return branch in self.ahead

    def commits_ahead(self, repo: str, base: str, branch: str) -> int | None:
        return self.ahead.get(branch)

    def remote_slug(self, repo: str) -> str | None:
        return None

    def common_repo(self, path: str) -> str | None:
        return None


class Source:
    """A synthetic app home: snapshot metadata plus transcripts on disk."""

    def __init__(self, tmp_path: Path) -> None:
        self.home = tmp_path / "home"
        self.paths = SourcePaths.for_home(self.home)
        self.paths.state_root.mkdir(parents=True)
        self.repo = tmp_path / "repo"
        self.repo.mkdir()
        self.other_repo = tmp_path / "other"
        self.other_repo.mkdir()
        self.projects = {
            "app-p1": AppProject("app-p1", "Repo", normalize_path(str(self.repo)) or "", "main", "o/repo"),
            "app-p2": AppProject("app-p2", "Other", normalize_path(str(self.other_repo)) or "", "main", "o/other"),
        }
        self.sessions: dict[str, AppSession] = {}
        self.workspaces: dict[str, AppWorkspace] = {}
        self.worktrees: dict[str, AppWorktree] = {}
        self.chat_parents: dict[str, str] = {}
        self.deletion_intents: set[str] = set()
        self.store: dict[str, StoreSession] = {}

    def session(
        self,
        sid: str,
        *,
        kind: str = "project",
        created: datetime = RECENT,
        transcript: bool = True,
        cwd: str | None = None,
        **fields: Any,
    ) -> None:
        values: dict[str, Any] = {
            "id": sid,
            "title": f"Task {sid}",
            "session_type": kind,
            "model": "model-x",
            "is_running": False,
            "was_interrupted": False,
            "interruption_reason": None,
            "created_at": created,
            "updated_at": created + timedelta(hours=1),
            "agent": None,
            "archived_at": None,
        }
        values.update(fields)
        self.sessions[sid] = AppSession(**values)
        if transcript:
            self.write(sid, [("user.message", f"Prompt for {sid}"), ("assistant.message", f"Reply for {sid}")], cwd)

    def workspace(self, sid: str, project: str = "app-p1", **fields: Any) -> None:
        values: dict[str, Any] = {
            "id": f"ws-{sid}",
            "project_id": project,
            "worktree_id": None,
            "branch": None,
            "pr_url": None,
            "pr_state": None,
            "pr_merged_at": None,
            "last_diff_base_ref": None,
            "creator_session_id": None,
            "coordinating_creator_session_id": None,
            "archived_at": None,
            "session_id": sid,
            "provisional_base_ref": None,
            "updated_at": RECENT,
        }
        values.update(fields)
        self.workspaces[values["id"]] = AppWorkspace(**values)

    def write(self, sid: str, messages: list[tuple[str, str]], cwd: str | None = None, *, append: bool = False) -> None:
        folder = self.paths.state_root / sid
        folder.mkdir(exist_ok=True)
        path = folder / "events.jsonl"
        records: list[dict[str, Any]] = []
        if not append:
            context = {"cwd": cwd} if cwd else {}
            records.append(_record("session.start", {"context": context}, f"{sid}-start", 0))
        offset = len(path.read_text(encoding="utf-8").splitlines()) if append else 1
        for index, (kind, content) in enumerate(messages, start=offset):
            records.append(_record(kind, {"content": content}, f"{sid}-{index}", index))
        with path.open("a" if append else "w", encoding="utf-8") as handle:
            handle.writelines(json.dumps(record) + "\n" for record in records)

    def snapshot(self) -> SourceSnapshot:
        return SourceSnapshot(
            captured_at=NOW,
            projects=dict(self.projects),
            sessions=dict(self.sessions),
            workspaces=dict(self.workspaces),
            worktrees=dict(self.worktrees),
            session_workspace={w.session_id: w.id for w in self.workspaces.values() if w.session_id},
            chat_parents=dict(self.chat_parents),
            workspace_parents={},
            side_chat_parents={},
            account_projects={},
            deletion_intents=set(self.deletion_intents),
            store=dict(self.store),
        )


def _record(kind: str, data: dict[str, Any], record_id: str, second: int) -> dict[str, Any]:
    stamp = (RECENT + timedelta(seconds=second)).isoformat().replace("+00:00", "Z")
    return {"type": kind, "id": record_id, "timestamp": stamp, "data": data}


@pytest.fixture
async def factory(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'target.db'}")
    sa_event.listen(engine.sync_engine, "connect", _set_sqlite_pragmas)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


async def _plan(factory, source: Source, git: FakeGit | None = None):
    target = await load_target_state(factory)
    return build_plan(
        source.snapshot(),
        target,
        cutoff=default_cutoff(NOW),
        git=git or FakeGit(),
        paths=source.paths,
        turns_for=lambda sid: [],
    )


async def test_plan_classifies_sessions_and_maps_states(factory, tmp_path):
    source = Source(tmp_path)
    source.session("merged")
    source.workspace("merged", pr_url="https://x/pull/1", pr_state="merged", pr_merged_at=RECENT)
    source.session("open")
    source.workspace("open", pr_url="https://x/pull/2", pr_state="open")
    source.session("closed")
    source.workspace("closed", pr_url="https://x/pull/3", pr_state="closed")
    source.session("crashed", was_interrupted=True, interruption_reason="Process exited")
    source.workspace("crashed")
    source.session("ahead")
    source.workspace("ahead", branch="feature", last_diff_base_ref="origin/develop")
    source.session("archived", archived_at=RECENT)
    source.workspace("archived")
    source.session("idle")
    source.workspace("idle")
    source.session("chat", kind="general_chat")
    source.session("agent", kind="agent")
    source.session("nowhere", cwd=str(tmp_path / "elsewhere"))
    source.session("running", is_running=True)
    source.session("deleting")
    source.deletion_intents.add("deleting")
    source.session("silent", transcript=False)
    source.workspace("silent")
    source.session("old", created=OLD, updated_at=OLD)
    source.workspace("old")

    plan = await _plan(factory, source, FakeGit({"feature": 2}))

    jobs = {job.source_id: job for job in plan.jobs}
    assert {sid: (job.state, job.resolution) for sid, job in jobs.items()} == {
        "merged": (JobState.completed, Resolution.merged),
        "open": (JobState.review, Resolution.pr_created),
        "closed": (JobState.completed, Resolution.unresolved),
        "crashed": (JobState.failed, Resolution.unresolved),
        "ahead": (JobState.review, Resolution.unresolved),
        "archived": (JobState.completed, Resolution.unresolved),
        "idle": (JobState.completed, Resolution.unresolved),
    }
    assert jobs["crashed"].failure_reason == "Process exited"
    assert jobs["ahead"].base_ref == "develop"
    assert jobs["open"].completed_at is None
    assert jobs["merged"].completed_at == jobs["merged"].updated_at
    assert jobs["merged"].prompt == "Prompt for merged"
    assert jobs["merged"].transcript_tier == "primary"
    assert {chat.source_id for chat in plan.chats} == {"chat", "agent"}
    assert plan.unresolved == {"nowhere": "project"}
    assert plan.skipped == {"running": "running", "deleting": "deletion_pending", "silent": "no_transcript"}
    assert [p.name for p in plan.projects.values()] == ["Repo"]
    assert all(p.create for p in plan.projects.values())
    summary = plan.summary()
    assert summary["jobs"] == 7
    assert summary["projects_created"] == ["Repo"]


class CloneGit(FakeGit):
    """Only the surviving main clone of a removed project is a git repo."""

    def __init__(self, clone: Path, slug: str) -> None:
        super().__init__()
        self.clone, self.slug = clone, slug

    def common_repo(self, path: str) -> str | None:
        return str(self.clone) if normalize_path(path) == normalize_path(str(self.clone)) else None

    def remote_slug(self, repo: str) -> str | None:
        return self.slug if repo == str(self.clone) else None


async def test_plan_resolves_removed_worktree_through_surviving_clone(factory, tmp_path):
    source = Source(tmp_path)
    clone = source.paths.repos_root / "tool"
    clone.mkdir(parents=True)
    worktrees = source.paths.repos_root / "copilot-worktrees" / "tool"
    for sid in ("gone", "mismatch"):
        source.session(sid, transcript=False)
    source.store["gone"] = StoreSession("gone", str(worktrees / "dfinson-gone"), "o/tool")
    source.store["mismatch"] = StoreSession("mismatch", str(worktrees / "dfinson-other"), "o/elsewhere")

    plan = await _plan(factory, source, CloneGit(clone, "o/tool"))

    assert [job.source_id for job in plan.jobs] == ["gone"]
    assert plan.unresolved == {"mismatch": "project"}
    assert [(p.name, p.repo_path, p.create) for p in plan.projects.values()] == [
        ("tool", normalize_path(str(clone)), True)
    ]


async def test_plan_titles_slugs_and_worktree_paths(factory, tmp_path):
    source = Source(tmp_path)
    live = tmp_path / "live-worktree"
    live.mkdir()
    source.worktrees["wt-1"] = AppWorktree("wt-1", "app-p1", str(live), "b1", "origin/release")
    source.session("a", title="Fix the parser")
    source.workspace("a", worktree_id="wt-1")
    source.worktrees["wt-2"] = AppWorktree("wt-2", "app-p1", str(tmp_path / "gone"), "b2", None)
    source.session("b", title="Fix the parser")
    source.workspace("b", worktree_id="wt-2")
    source.session("c", title="  ")
    source.workspace("c")

    plan = await _plan(factory, source)

    jobs = {job.source_id: job for job in plan.jobs}
    assert jobs["a"].worktree_path == normalize_path(str(live))
    assert jobs["a"].base_ref == "release"
    assert jobs["a"].branch == "b1"
    assert jobs["a"].job_id != jobs["b"].job_id
    assert jobs["b"].worktree_path == str(source.repo.resolve() / WORKTREES_DIRNAME / jobs["b"].job_id)
    assert jobs["c"].title == "Prompt for c"


async def test_plan_links_parents_closure_lost_parents_and_cycles(factory, tmp_path):
    source = Source(tmp_path)
    source.session("root", created=OLD, updated_at=OLD)
    source.workspace("root")
    source.session("child", created=RECENT)
    source.workspace("child", creator_session_id="root", coordinating_creator_session_id=None)
    source.session("from-chat")
    source.workspace("from-chat")
    source.session("hub", kind="general_chat")
    source.chat_parents["from-chat"] = "hub"
    source.session("orphan")
    source.workspace("orphan", creator_session_id="vanished")
    source.session("cross")
    source.workspace("cross", project="app-p2", creator_session_id="child")
    source.session("loop-a", created=RECENT - timedelta(hours=5))
    source.workspace("loop-a", creator_session_id="loop-b")
    source.session("loop-b", created=RECENT - timedelta(hours=4))
    source.workspace("loop-b", creator_session_id="loop-a")

    plan = await _plan(factory, source)

    jobs = {job.source_id: job for job in plan.jobs}
    assert plan.closure_added == ["root"]
    assert jobs["child"].parent_job_id == jobs["root"].job_id
    order = [job.source_id for job in plan.jobs]
    assert order.index("root") < order.index("child")
    assert plan.chat_parents == {"from-chat": "hub"}
    assert jobs["from-chat"].parent_job_id is None
    assert plan.lost_parents["orphan"] == ("vanished", "missing")
    assert plan.lost_parents["cross"] == ("child", "other_project")
    assert plan.cycles == [("loop-a", "loop-b")]
    assert plan.lost_parents["loop-a"] == ("loop-b", "cycle")
    assert jobs["loop-a"].parent_job_id is None
    assert jobs["loop-b"].parent_job_id == jobs["loop-a"].job_id


async def test_stage_then_rerun_appends_and_updates_state(factory, tmp_path):
    source = Source(tmp_path)
    source.session("parent")
    source.workspace("parent", pr_url="https://x/pull/1", pr_state="open")
    source.session("kid", was_interrupted=True, interruption_reason="Crashed")
    source.workspace("kid", creator_session_id="parent")
    source.session("hub", kind="general_chat")
    source.chat_parents["parent"] = "hub"

    plan = await _plan(factory, source)
    first = await stage_import(factory, plan, run_id="run-1", paths=source.paths)

    assert (first.projects_created, first.jobs_created, first.chats_created) == (1, 2, 1)
    assert first.problems == {}
    jobs = {job.source_id: job for job in plan.jobs}
    async with factory() as session:
        parent = await JobRepository(session).get(jobs["parent"].job_id)
        kid = await JobRepository(session).get(jobs["kid"].job_id)
        events = await EventRepository(session).list_all_events_by_job(jobs["parent"].job_id)
        chat_id = plan.chats[0].chat_id
        messages = await ChatRepository(session).list_messages(chat_id)
        links = await SourceSessionLinkRepository(session).list_for_system(SOURCE_SYSTEM)
    assert parent is not None and kid is not None
    assert parent.state == JobState.review
    assert parent.sdk_session_id == "parent"
    assert parent.session_id is None
    assert kid.state == JobState.failed
    assert kid.failure_reason == "Crashed"
    assert kid.parent_job_id == parent.id
    assert any(event.payload.get("content") == "Prompt for parent" for event in events)
    assert [m.role for m in messages] == ["user", "assistant"]
    assert {link.target_kind for link in links} == {"project", "job", "chat", "chat_parent"}

    rerun = await stage_import(factory, await _plan(factory, source), run_id="run-2", paths=source.paths)
    assert rerun.jobs_created == 0
    assert rerun.jobs_state_updated == 0
    assert rerun.transcript_records == 0
    assert rerun.problems == {}

    source.write("parent", [("user.message", "Follow up")], append=True)
    source.write("hub", [("user.message", "More chat")], append=True)
    source.sessions["parent"] = replace(source.sessions["parent"], updated_at=RECENT + timedelta(hours=3))
    source.workspaces["ws-parent"] = replace(source.workspaces["ws-parent"], pr_state="merged", pr_merged_at=RECENT)
    source.sessions["hub"] = replace(source.sessions["hub"], updated_at=RECENT + timedelta(hours=3))

    second = await stage_import(factory, await _plan(factory, source), run_id="run-3", paths=source.paths)

    assert second.problems == {}
    assert (second.jobs_created, second.jobs_appended, second.jobs_state_updated) == (0, 1, 1)
    assert (second.chats_created, second.chats_appended) == (0, 1)
    async with factory() as session:
        parent = await JobRepository(session).get(jobs["parent"].job_id)
        events = await EventRepository(session).list_all_events_by_job(jobs["parent"].job_id)
        messages = await ChatRepository(session).list_messages(chat_id)
        link = await SourceSessionLinkRepository(session).get(SOURCE_SYSTEM, "parent", "job")
    assert parent is not None
    assert (parent.state, parent.resolution) == (JobState.completed, Resolution.merged)
    assert any(event.payload.get("content") == "Follow up" for event in events)
    assert [m.content for m in messages][-1] == "More chat"
    assert link is not None and link.run_id == "run-1"


def test_scoped_plan_reproduces_the_stage_while_the_source_moves_on(tmp_path):
    source = Source(tmp_path)
    for sid in ("done", "busy", "kept"):
        source.session(sid)
        source.workspace(sid)
    source.sessions["busy"] = replace(source.sessions["busy"], is_running=True)
    source.session("hub", kind="general_chat")
    baseline = TargetState(frozenset(), (), {})

    def plan_with(scope: StageScope | None = None):
        snapshot = source.snapshot()
        return build_plan(
            snapshot,
            baseline,
            cutoff=default_cutoff(NOW),
            git=FakeGit(),
            paths=source.paths,
            turns_for=lambda sid: [],
            scope=scope,
        )

    staged = plan_with()
    assert staged.skipped == {"busy": "running"}
    scope = StageScope.from_dict(json.loads(json.dumps(staged.scope().to_dict())))

    source.sessions["busy"] = replace(source.sessions["busy"], is_running=False)
    source.sessions["done"] = replace(source.sessions["done"], is_running=True)
    del source.sessions["kept"]
    source.session("fresh")
    source.workspace("fresh")
    source.session("future", created=NOW + timedelta(minutes=5))
    source.workspace("future")

    unscoped = plan_with()
    assert unscoped.skipped["done"] == "running"
    assert unscoped.skipped["future"] == "created_after_capture"

    rerun = plan_with(scope)
    assert {job.source_id: job.job_id for job in rerun.jobs} == {
        job.source_id: job.job_id for job in staged.jobs if job.source_id != "kept"
    }
    assert [chat.source_id for chat in rerun.chats] == ["hub"]
    assert rerun.skipped == {"busy": "running"}
    assert rerun.outside_scope == {
        "busy": "running_at_stage",
        "kept": "gone_from_source",
        "fresh": "not_staged",
        "future": "not_staged",
    }


def test_reserved_ids_keep_later_same_titled_jobs_stable(tmp_path):
    source = Source(tmp_path)
    for sid in ("a", "b"):
        source.session(sid, title="Same work")
        source.workspace(sid)
    baseline = TargetState(frozenset(), (), {})

    def plan_with(scope: StageScope | None = None, reserved: frozenset[str] = frozenset()):
        return build_plan(
            source.snapshot(),
            baseline,
            cutoff=default_cutoff(NOW),
            git=FakeGit(),
            paths=source.paths,
            turns_for=lambda sid: [],
            scope=scope,
            reserved_ids=reserved,
        )

    staged = {job.source_id: job.job_id for job in plan_with().jobs}
    assert sorted(staged.values()) == ["same-work", "same-work-2"]
    first = next(sid for sid, job_id in staged.items() if job_id == "same-work")
    survivor = next(sid for sid in staged if sid != first)
    scope = StageScope(frozenset({survivor}), {}, {})

    assert {job.job_id for job in plan_with(scope).jobs} == {"same-work"}
    kept = plan_with(scope, frozenset({"same-work"}))
    assert {job.source_id: job.job_id for job in kept.jobs} == {survivor: staged[survivor]}


async def test_chat_streams_in_batches_and_resumes_after_the_recorded_prefix(factory, tmp_path, monkeypatch):
    monkeypatch.setattr(copilot_app_import, "_CHAT_BATCH", 2)
    source = Source(tmp_path)
    source.session("hub", kind="general_chat", transcript=False)
    source.write("hub", [("user.message", f"m{i}") for i in range(5)])

    first = await stage_import(factory, await _plan(factory, source), run_id="run-1", paths=source.paths)
    assert (first.chats_created, first.chats_appended, first.problems) == (1, 0, {})

    source.write("hub", [("user.message", f"m{i}") for i in range(5, 8)], append=True)
    source.sessions["hub"] = replace(source.sessions["hub"], updated_at=RECENT + timedelta(hours=3))
    second = await stage_import(factory, await _plan(factory, source), run_id="run-2", paths=source.paths)
    assert (second.chats_created, second.chats_appended, second.problems) == (0, 1, {})

    source.write("hub", [("user.message", "rewritten")] + [("user.message", f"m{i}") for i in range(1, 8)])
    source.sessions["hub"] = replace(source.sessions["hub"], updated_at=RECENT + timedelta(hours=4))
    diverged = await stage_import(factory, await _plan(factory, source), run_id="run-3", paths=source.paths)
    assert diverged.problems == {"hub": "chat_transcript_diverged"}

    async with factory() as session:
        link = await SourceSessionLinkRepository(session).get(SOURCE_SYSTEM, "hub", "chat")
        assert link is not None
        messages = await ChatRepository(session).list_messages(link.target_id)
    assert [m.content for m in messages] == [f"m{i}" for i in range(8)]
    assert link.transcript_records == 8
    stamps = [m.created_at for m in messages]
    assert stamps == sorted(stamps)


async def test_rerun_leaves_jobs_changed_in_codeplane(factory, tmp_path):
    source = Source(tmp_path)
    source.session("work")
    source.workspace("work", pr_url="https://x/pull/1", pr_state="open")
    plan = await _plan(factory, source)
    await stage_import(factory, plan, run_id="run-1", paths=source.paths)
    job_id = plan.jobs[0].job_id
    async with factory() as session:
        await JobRepository(session)._update_row(job_id, state=JobState.running, updated_at=NOW)
        await session.commit()

    source.sessions["work"] = replace(source.sessions["work"], updated_at=RECENT + timedelta(hours=3))
    source.workspaces["ws-work"] = replace(source.workspaces["ws-work"], pr_state="merged", pr_merged_at=RECENT)
    report = await stage_import(factory, await _plan(factory, source), run_id="run-2", paths=source.paths)

    assert report.problems == {"work": "changed_in_codeplane"}
    assert report.jobs_state_updated == 0
    async with factory() as session:
        job = await JobRepository(session).get(job_id)
    assert job is not None and job.state == JobState.running


async def test_rollback_refuses_outside_children_and_keeps_used_projects(factory, tmp_path):
    source = Source(tmp_path)
    source.session("work")
    source.workspace("work")
    source.session("hub", kind="general_chat")
    plan = await _plan(factory, source)
    await stage_import(factory, plan, run_id="run-1", paths=source.paths)
    job_id = plan.jobs[0].job_id
    project_id = next(iter(plan.projects.values())).project_id

    async with factory() as session:
        await JobRepository(session).create(make_job(id="native", project_id=project_id, parent_job_id=job_id))
        await session.commit()
    with pytest.raises(RollbackRefusedError):
        await rollback_run(factory, "run-1")

    async with factory() as session:
        await JobRepository(session)._update_row("native", parent_job_id=None)
        await session.commit()
    result = await rollback_run(factory, "run-1")

    assert result.kept_projects == [project_id]
    assert result.deleted["jobs"] == 1
    assert result.deleted["chats"] == 1
    async with factory() as session:
        assert await JobRepository(session).get(job_id) is None
        assert await ChatRepository(session).get(plan.chats[0].chat_id) is None
        assert await ProjectRepository(session).get(project_id) is not None
        assert await JobRepository(session).get("native") is not None
        assert await SourceSessionLinkRepository(session).list_for_system(SOURCE_SYSTEM) == []
