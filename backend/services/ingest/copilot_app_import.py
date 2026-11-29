"""Bring recent Copilot desktop app work into CodePlane as ordinary projects, jobs and chats.

``build_plan`` is pure: it decides every target row from a read-only source
snapshot and the current CodePlane state. ``stage_import`` writes the plan into
a CodePlane database, and reruns append only what changed. Nothing written here
is marked as imported. The ``source_session_links`` ledger is the only record
of where a row came from, and it exists for reruns and rollback.
"""

from __future__ import annotations

import hashlib
import itertools
import os
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from backend.models.domain import Chat, ChatMessage, Job, JobState, Resolution
from backend.persistence.chat_repo import ChatRepository
from backend.persistence.database import serialized_write
from backend.persistence.job_repo import JobRepository
from backend.persistence.project_repo import ProjectRepository
from backend.persistence.source_session_link_repo import (
    RunDeletion,
    SourceSessionLink,
    SourceSessionLinkRepository,
)
from backend.services.completers.naming_service import heuristic_slug
from backend.services.ingest.copilot_app_source import (
    AppSession,
    LocalGit,
    SourcePaths,
    SourceSnapshot,
    choose_transcript,
    first_user_message,
    is_under,
    load_turns,
    normalize_path,
    session_start_cwd,
)
from backend.services.ingest.session_import import (
    TranscriptDivergedError,
    import_transcript,
    import_turns,
    transcript_messages,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from backend.models.domain import Project
    from backend.services.ingest.copilot_app_source import StoreTurn

SOURCE_SYSTEM = "copilot_app"
WORKTREES_DIRNAME = ".codeplane-worktrees"
CHAT_TYPES = frozenset({"general_chat", "side_chat"})
FLEXIBLE_TYPES = frozenset({"workflow", "workflow_workspace", "agent"})
_TERMINAL = frozenset({JobState.completed, JobState.failed})


def _key(path: str) -> str:
    return os.path.normcase(normalize_path(path) or path)


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


@dataclass
class PlannedProject:
    key: str
    project_id: str
    name: str
    repo_path: str
    default_branch: str | None
    create: bool
    source_key: str


@dataclass
class PlannedJob:
    source_id: str
    job_id: str
    project_key: str
    repo: str
    title: str
    prompt: str
    model: str | None
    base_ref: str
    branch: str | None
    worktree_path: str
    state: JobState
    resolution: Resolution
    failure_reason: str | None
    pr_url: str | None
    created_at: datetime
    updated_at: datetime
    completed_at: datetime | None
    archived_at: datetime | None
    transcript: Path | None
    transcript_tier: str | None
    existing: bool = False
    parent_source_id: str | None = None
    parent_job_id: str | None = None


@dataclass
class PlannedChat:
    source_id: str
    chat_id: str
    project_key: str | None
    title: str
    created_at: datetime
    updated_at: datetime
    transcript: Path | None
    existing: bool = False


@dataclass
class ImportPlan:
    captured_at: datetime
    cutoff: datetime
    projects: dict[str, PlannedProject] = field(default_factory=dict)
    jobs: list[PlannedJob] = field(default_factory=list)
    chats: list[PlannedChat] = field(default_factory=list)
    skipped: dict[str, str] = field(default_factory=dict)
    unresolved: dict[str, str] = field(default_factory=dict)
    closure_added: list[str] = field(default_factory=list)
    lost_parents: dict[str, tuple[str, str]] = field(default_factory=dict)
    chat_parents: dict[str, str] = field(default_factory=dict)
    cycles: list[tuple[str, str]] = field(default_factory=list)
    extra_parents: dict[str, list[str]] = field(default_factory=dict)
    conflicts: dict[str, list[str]] = field(default_factory=dict)
    unrepresented_chat_parents: dict[str, str] = field(default_factory=dict)
    outside_scope: dict[str, str] = field(default_factory=dict)

    def scope(self) -> StageScope:
        """The session decisions this plan made, so a later plan can reproduce them exactly."""
        return StageScope(
            planned=frozenset([job.source_id for job in self.jobs] + [chat.source_id for chat in self.chats]),
            skipped=dict(self.skipped),
            unresolved=dict(self.unresolved),
        )

    def summary(self) -> dict[str, Any]:
        states: dict[str, int] = {}
        for job in self.jobs:
            name = f"{job.state.value}/{job.resolution.value}"
            states[name] = states.get(name, 0) + 1
        return {
            "captured_at": self.captured_at.isoformat(),
            "cutoff": self.cutoff.isoformat(),
            "projects_created": sorted(p.name for p in self.projects.values() if p.create),
            "projects_reused": sorted(p.name for p in self.projects.values() if not p.create),
            "jobs": len(self.jobs),
            "jobs_existing": sum(job.existing for job in self.jobs),
            "job_states": dict(sorted(states.items())),
            "jobs_with_parent": sum(job.parent_job_id is not None for job in self.jobs),
            "chats": len(self.chats),
            "chats_existing": sum(chat.existing for chat in self.chats),
            "skipped": _count_reasons(self.skipped),
            "unresolved": dict(sorted(self.unresolved.items())),
            "closure_added": len(self.closure_added),
            "lost_parents": _count_reasons({k: v[1] for k, v in self.lost_parents.items()}),
            "chat_parents": len(self.chat_parents),
            "cycles": [list(edge) for edge in self.cycles],
            "extra_parents": dict(sorted(self.extra_parents.items())),
            "conflicts": dict(sorted(self.conflicts.items())),
            "unrepresented_chat_parents": len(self.unrepresented_chat_parents),
            "transcript_tiers": _count_reasons({job.source_id: job.transcript_tier or "turns" for job in self.jobs}),
            "outside_scope": _count_reasons(self.outside_scope),
        }


@dataclass(frozen=True)
class StageScope:
    """Which sessions a stage imported, and why it left the others out.

    Verification re-plans against a live source that keeps changing: sessions finish, start,
    resume or appear. Planning within the stage's scope keeps those changes from altering
    which sessions are compared, and reports them in ``ImportPlan.outside_scope`` instead.
    """

    planned: frozenset[str]
    skipped: dict[str, str]
    unresolved: dict[str, str]

    def to_dict(self) -> dict[str, Any]:
        return {"planned": sorted(self.planned), "skipped": self.skipped, "unresolved": self.unresolved}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> StageScope:
        return cls(frozenset(data["planned"]), dict(data["skipped"]), dict(data["unresolved"]))


def _count_reasons(values: dict[str, str]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for reason in values.values():
        counts[reason] = counts.get(reason, 0) + 1
    return dict(sorted(counts.items()))


@dataclass(frozen=True)
class TargetState:
    job_ids: frozenset[str]
    projects: tuple[Project, ...]
    links: dict[tuple[str, str], SourceSessionLink]


async def load_target_state(session_factory: async_sessionmaker[AsyncSession]) -> TargetState:
    async with session_factory() as session:
        job_ids = frozenset(await JobRepository(session).list_ids())
        projects = tuple(await ProjectRepository(session).list())
        links = await SourceSessionLinkRepository(session).list_for_system(SOURCE_SYSTEM)
    return TargetState(job_ids, projects, {(link.source_id, link.target_kind): link for link in links})


def _parent_candidates(snapshot: SourceSnapshot, session_id: str) -> list[str]:
    candidates: list[str | None] = [
        snapshot.chat_parents.get(session_id),
        snapshot.side_chat_parents.get(session_id),
    ]
    workspace = snapshot.workspace_for(session_id)
    if workspace is not None:
        candidates += [workspace.coordinating_creator_session_id, workspace.creator_session_id]
        parent_workspace = snapshot.workspaces.get(snapshot.workspace_parents.get(workspace.id, ""))
        if parent_workspace is not None:
            candidates.append(parent_workspace.session_id)
    ordered: list[str] = []
    for candidate in candidates:
        if candidate and candidate != session_id and candidate not in ordered:
            ordered.append(candidate)
    return ordered


class _Planner:
    def __init__(
        self,
        snapshot: SourceSnapshot,
        target: TargetState,
        cutoff: datetime,
        git: LocalGit,
        paths: SourcePaths,
        scope: StageScope | None = None,
        reserved_ids: frozenset[str] = frozenset(),
    ) -> None:
        self.snapshot = snapshot
        self.target = target
        self.git = git
        self.paths = paths
        self.scope = scope
        self.plan = ImportPlan(captured_at=snapshot.captured_at, cutoff=cutoff)
        self.owned: dict[str, str] = {}
        ambiguous: set[str] = set()
        for project in target.projects:
            for repo_path in project.repo_paths:
                key = _key(repo_path)
                if key in self.owned and self.owned[key] != project.id:
                    ambiguous.add(key)
                self.owned[key] = project.id
        for key in ambiguous:
            del self.owned[key]
        self.names = {project.id: project.name for project in target.projects}
        self.app_repo = {pid: _key(p.repo_path) for pid, p in snapshot.projects.items()}
        self.slug_repo: dict[str, str] = {}
        for app_project in snapshot.projects.values():
            if app_project.slug:
                self.slug_repo.setdefault(app_project.slug, _key(app_project.repo_path))
        self.used_ids = set(target.job_ids) | reserved_ids
        self.transcripts: dict[str, tuple[Path | None, str | None]] = {}
        self.synthesized: dict[str, tuple[str, str]] = {}

    def transcript(self, session_id: str) -> tuple[Path | None, str | None]:
        if session_id not in self.transcripts:
            choice = choose_transcript(self.paths, session_id)
            self.transcripts[session_id] = (choice.path, choice.tier)
        return self.transcripts[session_id]

    def select(self) -> list[str]:
        snapshot = self.snapshot
        cutoff = self.plan.cutoff
        if self.scope is not None:
            return self._select_in_scope(self.scope)
        selected: list[str] = []
        for session in snapshot.sessions.values():
            if session.created_at < cutoff and session.updated_at < cutoff:
                continue
            if session.created_at > snapshot.captured_at:
                self.plan.skipped[session.id] = "created_after_capture"
                continue
            if self._admissible(session.id):
                selected.append(session.id)
        pending = list(selected)
        chosen = set(selected)
        while pending:
            for parent in _parent_candidates(snapshot, pending.pop()):
                if parent in chosen or parent not in snapshot.sessions:
                    continue
                if self._admissible(parent):
                    chosen.add(parent)
                    pending.append(parent)
                    self.plan.closure_added.append(parent)
        return sorted(chosen, key=lambda sid: (snapshot.sessions[sid].created_at, sid))

    def _select_in_scope(self, scope: StageScope) -> list[str]:
        """Re-select exactly the staged sessions and carry the stage's reasons for the rest."""
        snapshot = self.snapshot
        plan = self.plan
        for sid, reason in scope.skipped.items():
            if sid not in scope.planned:
                plan.skipped[sid] = reason
                session = snapshot.sessions.get(sid)
                if reason == "running" and session is not None and not session.is_running:
                    plan.outside_scope[sid] = "running_at_stage"
        for sid, kind in scope.unresolved.items():
            if sid not in scope.planned:
                plan.unresolved[sid] = kind
        for sid in scope.planned - snapshot.sessions.keys():
            plan.outside_scope[sid] = "gone_from_source"
        known = scope.planned | scope.skipped.keys() | scope.unresolved.keys()
        for session in snapshot.sessions.values():
            if session.id in known:
                continue
            if session.created_at >= plan.cutoff or session.updated_at >= plan.cutoff:
                plan.outside_scope[session.id] = "not_staged"
        chosen = scope.planned & snapshot.sessions.keys()
        return sorted(chosen, key=lambda sid: (snapshot.sessions[sid].created_at, sid))

    def _admissible(self, session_id: str) -> bool:
        if session_id in self.snapshot.deletion_intents:
            self.plan.skipped[session_id] = "deletion_pending"
            return False
        if self.snapshot.sessions[session_id].is_running:
            self.plan.skipped[session_id] = "running"
            return False
        return True

    def cwds(self, session_id: str) -> list[str]:
        found: list[str] = []
        store = self.snapshot.store.get(session_id)
        if store is not None and store.cwd:
            found.append(store.cwd)
        path, _ = self.transcript(session_id)
        if path is not None:
            start = session_start_cwd(path)
            if start and start not in found:
                found.append(start)
        return found

    def repo_for(self, session_id: str) -> tuple[str | None, str | None]:
        """Return ``(repo key, app project id or None)`` following the owner rules in order."""
        snapshot = self.snapshot
        evidence: list[tuple[str, str, str | None]] = []
        workspace = snapshot.workspace_for(session_id)
        if workspace is not None and workspace.project_id in self.app_repo:
            evidence.append(("workspace", self.app_repo[workspace.project_id], workspace.project_id))
        account = snapshot.account_projects.get(session_id)
        if account in self.app_repo:
            evidence.append(("account_project", self.app_repo[account], account))
        store = snapshot.store.get(session_id)
        if store is not None and store.repository in self.slug_repo:
            repo = self.slug_repo[store.repository]
            evidence.append(("store_repository", repo, self._app_project_for(repo)))
        if not evidence:
            for cwd in self.cwds(session_id):
                common = self.git.common_repo(cwd)
                if common is None:
                    continue
                key = _key(common)
                if key in self.app_repo.values() or key in self.owned:
                    evidence.append(("cwd", key, self._app_project_for(key)))
                    break
                slug = self.git.remote_slug(common)
                wanted = store.repository if store is not None else None
                if slug is not None and (wanted is None or slug == wanted):
                    evidence.append(("cwd_remote", key, None))
                    self.synthesized[key] = (common, slug)
                    break
        if not evidence and store is not None and store.repository:
            found = self._worktree_clone(store.repository, self.cwds(session_id))
            if found is not None:
                common, slug = found
                key = _key(common)
                evidence.append(("worktree_clone", key, self._app_project_for(key)))
                if key not in self.owned and key not in self.app_repo.values():
                    self.synthesized[key] = (common, slug)
        if not evidence:
            return None, None
        repos = {repo for _, repo, _ in evidence}
        if len(repos) > 1:
            self.plan.conflicts[session_id] = [f"{rule}:{repo}" for rule, repo, _ in evidence]
        return evidence[0][1], evidence[0][2]

    def _worktree_clone(self, repository: str, cwds: list[str]) -> tuple[str, str] | None:
        """Map a removed app worktree (``repos/copilot-worktrees/<repo>/<branch>``) to its surviving clone."""
        worktrees_root = self.paths.repos_root / "copilot-worktrees"
        for cwd in cwds:
            if not is_under(cwd, worktrees_root):
                continue
            relative = os.path.relpath(_key(cwd), _key(str(worktrees_root)))
            repo_name = relative.split(os.sep)[0]
            if repo_name in ("", ".", ".."):
                continue
            common = self.git.common_repo(str(self.paths.repos_root / repo_name))
            slug = self.git.remote_slug(common) if common is not None else None
            if common is not None and slug is not None and slug == repository.lower():
                return common, slug
        return None

    def _app_project_for(self, key: str) -> str | None:
        return next((pid for pid, repo in self.app_repo.items() if repo == key), None)

    def project(self, key: str, app_project_id: str | None) -> PlannedProject:
        if key in self.plan.projects:
            return self.plan.projects[key]
        app = self.snapshot.projects.get(app_project_id or "")
        synthesized = self.synthesized.get(key)
        repo_path = app.repo_path if app else normalize_path(synthesized[0]) if synthesized else key
        assert repo_path is not None
        source_key = app.id if app else f"repo:{key}"
        default_branch = app.default_branch if app else None
        if key in self.owned:
            project_id = self.owned[key]
            planned = PlannedProject(
                key, project_id, self.names[project_id], repo_path, default_branch, False, source_key
            )
        else:
            link = self.target.links.get((source_key, "project"))
            name = app.name if app else (synthesized[1].split("/")[-1] if synthesized else Path(repo_path).name)
            project_id = link.target_id if link else str(uuid.uuid4())
            planned = PlannedProject(key, project_id, name, repo_path, default_branch, link is None, source_key)
        self.plan.projects[key] = planned
        return planned

    def is_chat_location(self, session_id: str) -> bool:
        home = self.paths.copilot_home
        for cwd in self.cwds(session_id):
            if _key(cwd) == _key(str(home)) or any(is_under(cwd, root) for root in self.paths.chat_roots):
                return True
        return False

    def slug(self, title: str) -> str:
        base = heuristic_slug(title, fallback="task")
        candidate, n = base, 2
        while candidate in self.used_ids:
            candidate, n = f"{base}-{n}", n + 1
        self.used_ids.add(candidate)
        return candidate


def build_plan(
    snapshot: SourceSnapshot,
    target: TargetState,
    *,
    cutoff: datetime,
    git: LocalGit,
    paths: SourcePaths,
    turns_for: Callable[[str], list[StoreTurn]] | None = None,
    scope: StageScope | None = None,
    reserved_ids: frozenset[str] = frozenset(),
) -> ImportPlan:
    """Decide every project, job, chat and parent link without writing anything.

    With ``scope``, re-plan exactly the sessions an earlier stage imported (see ``StageScope``).
    ``reserved_ids`` are job ids new jobs must not take, as if they already existed in the target.
    """
    planner = _Planner(snapshot, target, cutoff, git, paths, scope, reserved_ids)
    plan = planner.plan
    turns_for = turns_for or (lambda sid: load_turns(paths, sid))
    jobs: dict[str, PlannedJob] = {}
    chats: dict[str, PlannedChat] = {}
    for session_id in planner.select():
        session = snapshot.sessions[session_id]
        transcript, tier = planner.transcript(session_id)
        if transcript is None and session_id not in snapshot.store:
            plan.skipped[session_id] = "no_transcript"
            continue
        kind = session.session_type or ""
        repo_key: str | None = None
        app_project: str | None = None
        if kind not in CHAT_TYPES:
            repo_key, app_project = planner.repo_for(session_id)
        if repo_key is None:
            if kind in CHAT_TYPES or kind in FLEXIBLE_TYPES or planner.is_chat_location(session_id):
                chats[session_id] = _plan_chat(planner, session, transcript)
            else:
                plan.unresolved[session_id] = kind or "unknown"
            continue
        project = planner.project(repo_key, app_project)
        jobs[session_id] = _plan_job(planner, session, project, transcript, tier, turns_for)
    _link_parents(planner, jobs, chats)
    plan.jobs = _parents_first(jobs)
    plan.chats = sorted(chats.values(), key=lambda c: (c.created_at, c.source_id))
    return plan


def _strip_ref(ref: str | None) -> str | None:
    if not ref:
        return None
    for prefix in ("refs/heads/", "refs/remotes/origin/", "origin/"):
        if ref.startswith(prefix):
            ref = ref[len(prefix) :]
    return ref or None


def _plan_job(
    planner: _Planner,
    session: AppSession,
    project: PlannedProject,
    transcript: Path | None,
    tier: str | None,
    turns_for: Callable[[str], list[StoreTurn]],
) -> PlannedJob:
    snapshot = planner.snapshot
    workspace = snapshot.workspace_for(session.id)
    worktree = snapshot.worktrees.get(workspace.worktree_id or "") if workspace else None
    prompt = first_user_message(transcript) if transcript else None
    if not prompt:
        prompt = next((t.user_message for t in turns_for(session.id) if t.user_message), None)
    title = (session.title or "").strip()
    if not title:
        lines = (prompt or "").strip().splitlines()
        title = lines[0][:80] if lines else "Untitled"
    prompt = prompt or title
    base_ref = (
        _strip_ref(workspace.last_diff_base_ref if workspace else None)
        or _strip_ref(worktree.base_branch if worktree else None)
        or _strip_ref(workspace.provisional_base_ref if workspace else None)
        or _strip_ref(project.default_branch)
        or "main"
    )
    branch = (workspace.branch if workspace else None) or (worktree.branch if worktree else None)
    link = planner.target.links.get((session.id, "job"))
    job_id = link.target_id if link else planner.slug(title)
    if worktree is not None and worktree.path and Path(worktree.path).is_dir():
        worktree_path = normalize_path(worktree.path) or worktree.path
    else:
        worktree_path = str(Path(project.repo_path) / WORKTREES_DIRNAME / job_id)
    state, resolution, failure = _state_for(planner, session, project, base_ref, branch)
    archived_at = session.archived_at or (workspace.archived_at if workspace else None)
    return PlannedJob(
        source_id=session.id,
        job_id=job_id,
        project_key=project.key,
        repo=project.repo_path,
        title=title,
        prompt=prompt,
        model=session.model,
        base_ref=base_ref,
        branch=branch,
        worktree_path=worktree_path,
        state=state,
        resolution=resolution,
        failure_reason=failure,
        pr_url=workspace.pr_url if workspace else None,
        created_at=session.created_at,
        updated_at=session.updated_at,
        completed_at=session.updated_at if state in _TERMINAL else None,
        archived_at=archived_at,
        transcript=transcript,
        transcript_tier=tier,
        existing=link is not None,
    )


def _state_for(
    planner: _Planner,
    session: AppSession,
    project: PlannedProject,
    base_ref: str,
    branch: str | None,
) -> tuple[JobState, Resolution, str | None]:
    workspace = planner.snapshot.workspace_for(session.id)
    pr_state = (workspace.pr_state or "").lower() if workspace else ""
    if workspace is not None and (workspace.pr_merged_at is not None or pr_state == "merged"):
        return JobState.completed, Resolution.merged, None
    if workspace is not None and workspace.pr_url:
        if pr_state == "closed":
            return JobState.completed, Resolution.unresolved, None
        return JobState.review, Resolution.pr_created, None
    if session.archived_at is not None or (workspace is not None and workspace.archived_at is not None):
        return JobState.completed, Resolution.unresolved, None
    if session.was_interrupted:
        return JobState.failed, Resolution.unresolved, session.interruption_reason or "Interrupted"
    if branch and planner.git.branch_exists(project.repo_path, branch):
        ahead = planner.git.commits_ahead(project.repo_path, base_ref, branch)
        if ahead:
            return JobState.review, Resolution.unresolved, None
    return JobState.completed, Resolution.unresolved, None


def _plan_chat(planner: _Planner, session: AppSession, transcript: Path | None) -> PlannedChat:
    snapshot = planner.snapshot
    project_key: str | None = None
    workspace = snapshot.workspace_for(session.id)
    for app_project in (snapshot.account_projects.get(session.id), workspace.project_id if workspace else None):
        if app_project in planner.app_repo:
            project_key = planner.project(planner.app_repo[app_project], app_project).key
            break
    link = planner.target.links.get((session.id, "chat"))
    return PlannedChat(
        source_id=session.id,
        chat_id=link.target_id if link else str(uuid.uuid4()),
        project_key=project_key,
        title=(session.title or "").strip() or "Untitled chat",
        created_at=session.created_at,
        updated_at=session.updated_at,
        transcript=transcript,
        existing=link is not None,
    )


def _link_parents(planner: _Planner, jobs: dict[str, PlannedJob], chats: dict[str, PlannedChat]) -> None:
    plan = planner.plan
    snapshot = planner.snapshot
    for session_id in list(jobs) + list(chats):
        candidates = _parent_candidates(snapshot, session_id)
        if not candidates:
            continue
        parent, extra = candidates[0], candidates[1:]
        if extra:
            plan.extra_parents[session_id] = extra
        if session_id in chats:
            plan.unrepresented_chat_parents[session_id] = parent
            continue
        job = jobs[session_id]
        if parent in jobs:
            if jobs[parent].project_key == job.project_key:
                job.parent_source_id = parent
            else:
                plan.lost_parents[session_id] = (parent, "other_project")
        elif parent in chats:
            if chats[parent].project_key in (None, job.project_key):
                plan.chat_parents[session_id] = parent
            else:
                plan.lost_parents[session_id] = (parent, "chat_other_project")
        else:
            reason = plan.skipped.get(parent) or ("unresolved" if parent in plan.unresolved else "missing")
            plan.lost_parents[session_id] = (parent, reason)
    for job in sorted(jobs.values(), key=lambda j: (j.created_at, j.source_id)):
        seen: list[str] = []
        current: str | None = job.source_id
        while current is not None and current not in seen:
            seen.append(current)
            current = jobs[current].parent_source_id
        if current is None:
            continue
        cycle = seen[seen.index(current) :]
        oldest = min(cycle, key=lambda sid: (jobs[sid].created_at, sid))
        broken = jobs[oldest].parent_source_id
        assert broken is not None
        plan.cycles.append((oldest, broken))
        plan.lost_parents[oldest] = (broken, "cycle")
        jobs[oldest].parent_source_id = None
    for job in jobs.values():
        if job.parent_source_id is not None:
            job.parent_job_id = jobs[job.parent_source_id].job_id


def _parents_first(jobs: dict[str, PlannedJob]) -> list[PlannedJob]:
    def depth(job: PlannedJob) -> int:
        n = 0
        while job.parent_source_id is not None:
            job = jobs[job.parent_source_id]
            n += 1
        return n

    return sorted(jobs.values(), key=lambda j: (depth(j), j.created_at, j.source_id))


@dataclass
class StageReport:
    run_id: str
    projects_created: int = 0
    jobs_created: int = 0
    jobs_appended: int = 0
    jobs_state_updated: int = 0
    chats_created: int = 0
    chats_appended: int = 0
    events: int = 0
    transcript_records: int = 0
    malformed_lines: int = 0
    unterminated_tails: int = 0
    problems: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


def _link(kind: str, source_id: str, target_id: str, run_id: str, **extra: Any) -> SourceSessionLink:
    return SourceSessionLink(SOURCE_SYSTEM, source_id, kind, target_id, run_id, **extra)


def _new_job(planned: PlannedJob, project_id: str) -> Job:
    return Job(
        id=planned.job_id,
        repo=planned.repo,
        project_id=project_id,
        prompt=planned.prompt,
        state=planned.state,
        base_ref=planned.base_ref,
        branch=planned.branch,
        worktree_path=planned.worktree_path,
        session_id=None,
        created_at=planned.created_at,
        updated_at=planned.updated_at,
        completed_at=planned.completed_at,
        pr_url=planned.pr_url,
        resolution=planned.resolution,
        archived_at=planned.archived_at,
        title=planned.title,
        failure_reason=planned.failure_reason,
        worktree_name=planned.job_id,
        sdk_session_id=planned.source_id,
        model=planned.model,
        sdk="copilot",
        parent_job_id=planned.parent_job_id,
        source="managed",
    )


async def stage_import(
    session_factory: async_sessionmaker[AsyncSession],
    plan: ImportPlan,
    *,
    run_id: str,
    paths: SourcePaths,
    turns_for: Callable[[str], list[StoreTurn]] | None = None,
) -> StageReport:
    """Write a plan. New rows get ``run_id``. Existing targets append and update in place."""
    turns_for = turns_for or (lambda sid: load_turns(paths, sid))
    report = StageReport(run_id=run_id)
    async with serialized_write(session_factory) as session:
        projects = ProjectRepository(session)
        links = SourceSessionLinkRepository(session)
        for project in plan.projects.values():
            if project.create:
                await projects.create(project.project_id, project.name, [project.repo_path])
                await links.add(_link("project", project.source_key, project.project_id, run_id))
                report.projects_created += 1
        jobs = JobRepository(session)
        for planned in plan.jobs:
            if planned.existing:
                continue
            await jobs.create(_new_job(planned, plan.projects[planned.project_key].project_id))
            if planned.failure_reason:
                # JobRepository.create does not persist failure_reason.
                await jobs.apply_source_lifecycle(
                    planned.job_id,
                    state=planned.state,
                    resolution=planned.resolution,
                    failure_reason=planned.failure_reason,
                    pr_url=planned.pr_url,
                    archived_at=planned.archived_at,
                    completed_at=planned.completed_at,
                    updated_at=planned.updated_at,
                )
            await links.add(_link("job", planned.source_id, planned.job_id, run_id, job_id=planned.job_id))
            report.jobs_created += 1
        await _record_parent_links(links, plan, run_id)

    for planned in plan.jobs:
        try:
            await _stage_transcript(session_factory, planned, report, turns_for)
        except TranscriptDivergedError as exc:
            report.problems[planned.source_id] = f"transcript_diverged: {exc}"
    for chat in plan.chats:
        await _stage_chat(session_factory, plan, chat, run_id, report, turns_for)
    return report


async def _record_parent_links(links: SourceSessionLinkRepository, plan: ImportPlan, run_id: str) -> None:
    job_ids = {job.source_id: job.job_id for job in plan.jobs}
    chat_ids = {chat.source_id: chat.chat_id for chat in plan.chats}
    for child, (parent, reason) in plan.lost_parents.items():
        if child in job_ids and await links.get(SOURCE_SYSTEM, child, "lost_parent") is None:
            await links.add(_link("lost_parent", child, parent, run_id, job_id=job_ids[child], detail=reason))
    for child, parent in plan.chat_parents.items():
        if await links.get(SOURCE_SYSTEM, child, "chat_parent") is None:
            await links.add(_link("chat_parent", child, chat_ids[parent], run_id, job_id=job_ids[child]))


async def _stage_transcript(
    session_factory: async_sessionmaker[AsyncSession],
    planned: PlannedJob,
    report: StageReport,
    turns_for: Callable[[str], list[StoreTurn]],
) -> None:
    async with session_factory() as session:
        link = await SourceSessionLinkRepository(session).get(SOURCE_SYSTEM, planned.source_id, "job")
        job = await JobRepository(session).get(planned.job_id)
    if link is None or job is None:
        report.problems[planned.source_id] = "target_missing"
        return
    recorded = _utc(link.source_updated_at)
    # A job counts as untouched while its updated_at still equals the source time the ledger recorded.
    untouched = recorded is None or _utc(job.updated_at) == recorded
    newer = recorded is None or planned.updated_at > recorded
    if planned.existing and not untouched:
        # CodePlane owns this job now. Appending source history would interleave with its own events.
        if newer:
            report.problems[planned.source_id] = "changed_in_codeplane"
        return
    skip = link.transcript_records
    prefix = link.transcript_prefix_sha256 if skip else None
    anchor = _utc(job.created_at) or planned.created_at
    if planned.transcript is not None:
        result = await import_transcript(
            session_factory,
            job_id=planned.job_id,
            source_id=planned.source_id,
            path=planned.transcript,
            anchor=anchor,
            skip_records=skip,
            expected_prefix=prefix,
        )
    else:
        turns = [(t.user_message, t.assistant_response, t.timestamp) for t in turns_for(planned.source_id)]
        result = await import_turns(
            session_factory,
            job_id=planned.job_id,
            source_id=planned.source_id,
            turns=turns,
            anchor=anchor,
            skip_records=skip,
            expected_prefix=prefix,
        )
    report.events += result.events
    report.transcript_records += result.records - skip
    report.malformed_lines += result.malformed_lines
    report.unterminated_tails += int(result.unterminated_tail)
    if planned.existing and result.records > skip:
        report.jobs_appended += 1
    async with serialized_write(session_factory) as session:
        jobs = JobRepository(session)
        if planned.existing and newer:
            await jobs.apply_source_lifecycle(
                planned.job_id,
                state=planned.state,
                resolution=planned.resolution,
                failure_reason=planned.failure_reason,
                pr_url=planned.pr_url,
                archived_at=planned.archived_at,
                completed_at=planned.completed_at,
                updated_at=planned.updated_at,
            )
            report.jobs_state_updated += 1
        await jobs.update_session_count(planned.job_id, result.session_count)
        await jobs.finish_artifact_collection(
            planned.job_id,
            status="completed",
            error=None,
            session_count=result.session_count,
            updated_at=planned.updated_at,
        )
        await SourceSessionLinkRepository(session).update_progress(
            SOURCE_SYSTEM,
            planned.source_id,
            "job",
            transcript_records=result.records,
            transcript_prefix_sha256=result.prefix_sha256,
            source_updated_at=planned.updated_at,
        )


_CHAT_BATCH = 500


def _chat_messages(
    chat: PlannedChat, turns_for: Callable[[str], list[StoreTurn]]
) -> Iterator[tuple[str, str, datetime]]:
    if chat.transcript is not None:
        for m in transcript_messages(chat.transcript, chat.source_id, chat.created_at):
            yield m.role, m.content, m.timestamp
        return
    for turn in turns_for(chat.source_id):
        stamp = turn.timestamp or chat.created_at
        if turn.user_message and turn.user_message.strip():
            yield "user", turn.user_message, stamp
        if turn.assistant_response and turn.assistant_response.strip():
            yield "assistant", turn.assistant_response, stamp


def _hash_message(digest: Any, role: str, content: str) -> None:
    encoded = content.encode("utf-8")
    digest.update(f"{role}:{len(encoded)}:".encode())
    digest.update(encoded)


async def _stage_chat(
    session_factory: async_sessionmaker[AsyncSession],
    plan: ImportPlan,
    chat: PlannedChat,
    run_id: str,
    report: StageReport,
    turns_for: Callable[[str], list[StoreTurn]],
) -> None:
    """Stream a chat transcript into CodePlane, committing messages and ledger progress per batch."""
    async with session_factory() as session:
        link = await SourceSessionLinkRepository(session).get(SOURCE_SYSTEM, chat.source_id, "chat")
    messages = _chat_messages(chat, turns_for)
    digest = hashlib.sha256()
    start = link.transcript_records if link is not None else 0
    count = 0
    previous = chat.created_at
    for role, content, stamp in itertools.islice(messages, start):
        _hash_message(digest, role, content)
        count += 1
        previous = max(previous, stamp)
    if link is not None and (count < start or digest.hexdigest() != link.transcript_prefix_sha256):
        report.problems[chat.source_id] = "chat_transcript_diverged"
        return
    chat_id = link.target_id if link is not None else chat.chat_id
    batch = list(itertools.islice(messages, _CHAT_BATCH))
    if link is not None and batch:
        report.chats_appended += 1
    created = link is not None
    while True:
        async with serialized_write(session_factory) as session:
            links = SourceSessionLinkRepository(session)
            chats = ChatRepository(session)
            if not created:
                project_id = plan.projects[chat.project_key].project_id if chat.project_key else None
                first = batch[0][2] if batch else chat.created_at
                await chats.create(Chat(chat_id, project_id, chat.title, chat.created_at, first))
                await links.add(_link("chat", chat.source_id, chat_id, run_id))
                report.chats_created += 1
                created = True
            for role, content, stamp in batch:
                _hash_message(digest, role, content)
                count += 1
                previous = max(previous, stamp)
                await chats.add_message(ChatMessage(str(uuid.uuid4()), chat_id, role, content, previous))
            await links.update_progress(
                SOURCE_SYSTEM,
                chat.source_id,
                "chat",
                transcript_records=count,
                transcript_prefix_sha256=digest.hexdigest(),
                source_updated_at=chat.updated_at,
            )
        batch = list(itertools.islice(messages, _CHAT_BATCH))
        if not batch:
            return


async def rollback_run(session_factory: async_sessionmaker[AsyncSession], run_id: str) -> RunDeletion:
    async with serialized_write(session_factory) as session:
        return await SourceSessionLinkRepository(session).delete_run(SOURCE_SYSTEM, run_id)


def default_cutoff(captured_at: datetime, days: int = 21) -> datetime:
    return captured_at - timedelta(days=days)
