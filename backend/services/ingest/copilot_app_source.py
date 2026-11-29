"""Read-only access to the Copilot desktop app's local state.

Only named columns are read. Settings, script, trust, account and credential
columns are never selected. Every connection is opened read-only with
``query_only`` set, so this module cannot write to the app's databases.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import stat
import subprocess
import urllib.parse
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

SAFE_ID = re.compile(r"^[A-Za-z0-9._-]{1,200}$")
_REPARSE_POINT = 0x400
_CHUNK = 8 * 1024 * 1024


@dataclass(frozen=True)
class SourcePaths:
    copilot_home: Path
    app_db: Path
    store_db: Path
    state_root: Path
    snapshot_root: Path
    repos_root: Path
    chat_roots: tuple[Path, ...]

    @classmethod
    def for_home(cls, copilot_home: Path, *, artifacts_root: Path | None = None) -> SourcePaths:
        chat_roots = [copilot_home / "chats"]
        if artifacts_root is not None:
            chat_roots.append(artifacts_root)
        return cls(
            copilot_home=copilot_home,
            app_db=copilot_home / "data.db",
            store_db=copilot_home / "session-store.db",
            state_root=copilot_home / "session-state",
            snapshot_root=copilot_home / "session-state-snapshots",
            repos_root=copilot_home / "repos",
            chat_roots=tuple(chat_roots),
        )


@dataclass(frozen=True)
class AppProject:
    id: str
    name: str
    repo_path: str
    default_branch: str | None
    slug: str | None


@dataclass(frozen=True)
class AppWorktree:
    id: str
    project_id: str | None
    path: str | None
    branch: str | None
    base_branch: str | None


@dataclass(frozen=True)
class AppWorkspace:
    id: str
    project_id: str | None
    worktree_id: str | None
    branch: str | None
    pr_url: str | None
    pr_state: str | None
    pr_merged_at: datetime | None
    last_diff_base_ref: str | None
    creator_session_id: str | None
    coordinating_creator_session_id: str | None
    archived_at: datetime | None
    session_id: str | None
    provisional_base_ref: str | None
    updated_at: datetime | None


@dataclass(frozen=True)
class AppSession:
    id: str
    title: str | None
    session_type: str | None
    model: str | None
    is_running: bool
    was_interrupted: bool
    interruption_reason: str | None
    created_at: datetime
    updated_at: datetime
    agent: str | None
    archived_at: datetime | None


@dataclass(frozen=True)
class StoreSession:
    id: str
    cwd: str | None
    repository: str | None


@dataclass
class SourceSnapshot:
    captured_at: datetime
    projects: dict[str, AppProject]
    sessions: dict[str, AppSession]
    workspaces: dict[str, AppWorkspace]
    worktrees: dict[str, AppWorktree]
    session_workspace: dict[str, str]
    chat_parents: dict[str, str]
    workspace_parents: dict[str, str]
    side_chat_parents: dict[str, str]
    account_projects: dict[str, str]
    deletion_intents: set[str]
    store: dict[str, StoreSession]
    project_count_skipped: dict[str, str] = field(default_factory=dict)

    def workspace_for(self, session_id: str) -> AppWorkspace | None:
        workspace_id = self.session_workspace.get(session_id)
        return self.workspaces.get(workspace_id) if workspace_id else None


def parse_time(value: object) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        seconds = value / 1000 if value > 10_000_000_000 else value
        return datetime.fromtimestamp(seconds, UTC)
    text = str(value).strip().replace("Z", "+00:00")
    parsed = datetime.fromisoformat(text)
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def normalize_path(value: str | None) -> str | None:
    if not value:
        return None
    return str(Path(value.replace("/", os.sep)).expanduser().resolve(strict=False))


def is_under(path: str | None, root: str | Path | None) -> bool:
    if not path or not root:
        return False
    child = os.path.normcase(normalize_path(path) or "")
    parent = os.path.normcase(normalize_path(str(root)) or "")
    return child == parent or child.startswith(parent.rstrip(os.sep) + os.sep)


def strip_extended_prefix(text: str) -> str:
    r"""Drop a Windows ``\\?\`` or ``\\?\UNC\`` prefix, which ``as_uri`` turns into a URI sqlite rejects."""
    if text.startswith("\\\\?\\UNC\\"):
        return "\\\\" + text[len("\\\\?\\UNC\\") :]
    if text.startswith("\\\\?\\"):
        return text[len("\\\\?\\") :]
    return text


def read_only_uri(path: Path) -> str:
    resolved = path.resolve()
    text = strip_extended_prefix(str(resolved))
    if text.startswith("\\\\"):
        # ``as_uri`` puts a UNC server in the URI authority, which sqlite rejects; an empty
        # authority with the server in the path (``file:////server/share/...``) opens it.
        unc = urllib.parse.quote(text[2:].replace("\\", "/"), safe="/:")
        return f"file:////{unc}?mode=ro"
    return f"{type(resolved)(text).as_uri()}?mode=ro"


def connect_read_only(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(read_only_uri(path), uri=True)
    connection.execute("PRAGMA query_only=ON")
    return connection


def _rows(connection: sqlite3.Connection, sql: str) -> list[tuple[Any, ...]]:
    return connection.execute(sql).fetchall()


def load_snapshot(paths: SourcePaths, *, captured_at: datetime | None = None) -> SourceSnapshot:
    """Read app and session-store metadata, each in one short read transaction."""
    captured = captured_at or datetime.now(UTC)
    app = connect_read_only(paths.app_db)
    try:
        app.execute("BEGIN")
        projects: dict[str, AppProject] = {}
        skipped: dict[str, str] = {}
        for pid, name, kind, repo, branch, owner, repo_name in _rows(
            app,
            "SELECT id, name, container_kind, main_repo_path, default_branch, github_owner, github_repo FROM projects",
        ):
            normalized = normalize_path(repo)
            if kind != "repository" or not normalized:
                skipped[pid] = f"container_kind={kind}"
                continue
            slug = f"{owner}/{repo_name}".lower() if owner and repo_name else None
            projects[pid] = AppProject(pid, name, normalized, branch, slug)
        sessions = {
            row[0]: AppSession(
                id=row[0],
                title=row[1],
                session_type=row[2],
                model=row[3],
                is_running=bool(row[4]),
                was_interrupted=bool(row[5]),
                interruption_reason=row[6],
                created_at=parse_time(row[7]) or captured,
                updated_at=parse_time(row[8]) or parse_time(row[7]) or captured,
                agent=row[9],
                archived_at=parse_time(row[10]),
            )
            for row in _rows(
                app,
                "SELECT id, title, session_type, model, is_running, was_interrupted, interruption_reason,"
                " created_at, updated_at, agent, archived_at FROM sessions",
            )
        }
        worktrees = {
            row[0]: AppWorktree(row[0], row[1], row[2], row[3], row[4])
            for row in _rows(app, "SELECT id, project_id, path, branch, base_branch FROM worktrees")
        }
        workspaces: dict[str, AppWorkspace] = {}
        for row in _rows(
            app,
            "SELECT id, project_id, worktree_id, branch, created_pr_html_url, created_pr_state,"
            " created_pr_merged_at, last_diff_base_ref, creator_session_id, coordinating_creator_session_id,"
            " archived_at, session_id, provisional_base_ref, updated_at FROM workspaces",
        ):
            workspaces[row[0]] = AppWorkspace(
                id=row[0],
                project_id=row[1],
                worktree_id=row[2],
                branch=row[3],
                pr_url=row[4],
                pr_state=row[5],
                pr_merged_at=parse_time(row[6]),
                last_diff_base_ref=row[7],
                creator_session_id=row[8],
                coordinating_creator_session_id=row[9],
                archived_at=parse_time(row[10]),
                session_id=row[11],
                provisional_base_ref=row[12],
                updated_at=parse_time(row[13]),
            )
        session_workspace: dict[str, str] = {}
        ordered = sorted(
            workspaces.values(), key=lambda w: w.updated_at or datetime.min.replace(tzinfo=UTC), reverse=True
        )
        for workspace in ordered:
            if workspace.session_id:
                session_workspace.setdefault(workspace.session_id, workspace.id)
        for session_id, workspace_id in _rows(app, "SELECT session_id, workspace_id FROM workspace_session_aliases"):
            if workspace_id in workspaces:
                session_workspace.setdefault(session_id, workspace_id)
        chat_parents = dict(_rows(app, "SELECT session_id, parent_session_id FROM chat_parent_links"))
        workspace_parents = dict(
            _rows(app, "SELECT child_workspace_id, parent_workspace_id FROM workspace_parent_links")
        )
        side_chat_sql = "SELECT parent_session_id, session_id FROM session_side_chats"
        side_chat_parents = {child: parent for parent, child in _rows(app, side_chat_sql)}
        account_projects = dict(_rows(app, "SELECT session_id, project_id FROM session_account_projects"))
        deletion_intents = {row[0] for row in _rows(app, "SELECT session_id FROM session_deletion_intents")}
        app.execute("COMMIT")
    finally:
        app.close()

    store: dict[str, StoreSession] = {}
    if paths.store_db.exists():
        connection = connect_read_only(paths.store_db)
        try:
            connection.execute("BEGIN")
            for sid, cwd, repository in _rows(connection, "SELECT id, cwd, repository FROM sessions"):
                store[sid] = StoreSession(sid, cwd, repository.lower() if repository else None)
            connection.execute("COMMIT")
        finally:
            connection.close()

    return SourceSnapshot(
        captured_at=captured,
        projects=projects,
        sessions=sessions,
        workspaces=workspaces,
        worktrees=worktrees,
        session_workspace=session_workspace,
        chat_parents={k: v for k, v in chat_parents.items() if k and v},
        workspace_parents={k: v for k, v in workspace_parents.items() if k and v},
        side_chat_parents={k: v for k, v in side_chat_parents.items() if k and v},
        account_projects={k: v for k, v in account_projects.items() if k and v},
        deletion_intents=deletion_intents,
        store=store,
        project_count_skipped=skipped,
    )


@dataclass(frozen=True)
class StoreTurn:
    user_message: str | None
    assistant_response: str | None
    timestamp: datetime | None


def load_turns(paths: SourcePaths, session_id: str) -> list[StoreTurn]:
    if not paths.store_db.exists():
        return []
    connection = connect_read_only(paths.store_db)
    try:
        rows = connection.execute(
            "SELECT user_message, assistant_response, timestamp FROM turns WHERE session_id = ? ORDER BY turn_index",
            (session_id,),
        ).fetchall()
    finally:
        connection.close()
    return [StoreTurn(user, assistant, parse_time(ts)) for user, assistant, ts in rows]


def safe_events_file(root: Path, source_id: str) -> tuple[Path | None, str | None]:
    """Return ``root/<id>/events.jsonl`` only if it is a regular file inside ``root``."""
    if not SAFE_ID.match(source_id) or source_id in {".", ".."}:
        return None, "unsafe_source_id"
    folder = root / source_id
    path = folder / "events.jsonl"
    try:
        folder_stat = os.lstat(folder)
    except FileNotFoundError:
        return None, None
    if getattr(folder_stat, "st_file_attributes", 0) & _REPARSE_POINT or not stat.S_ISDIR(folder_stat.st_mode):
        return None, "folder_not_regular_directory"
    try:
        file_stat = os.lstat(path)
    except FileNotFoundError:
        return None, None
    if getattr(file_stat, "st_file_attributes", 0) & _REPARSE_POINT or not stat.S_ISREG(file_stat.st_mode):
        return None, "events_not_regular_file"
    if path.resolve().parent != folder.resolve() or folder.resolve().parent != root.resolve():
        return None, "path_escapes_root"
    return path, None


def _is_prefix(shorter: Path, longer: Path) -> bool:
    with shorter.open("rb") as a, longer.open("rb") as b:
        while True:
            chunk = a.read(_CHUNK)
            if not chunk:
                return True
            if b.read(len(chunk)) != chunk:
                return False


@dataclass(frozen=True)
class TranscriptChoice:
    path: Path | None
    tier: str | None
    problems: tuple[str, ...] = ()


def choose_transcript(paths: SourcePaths, source_id: str) -> TranscriptChoice:
    """Prefer the primary file. Use the snapshot copy only when it is a proven superset."""
    primary, primary_problem = safe_events_file(paths.state_root, source_id)
    snapshot, snapshot_problem = safe_events_file(paths.snapshot_root, source_id)
    problems = tuple(p for p in (primary_problem, snapshot_problem) if p)
    if primary is None:
        return TranscriptChoice(snapshot, "snapshot" if snapshot else None, problems)
    if snapshot is not None and snapshot.stat().st_size > primary.stat().st_size and _is_prefix(primary, snapshot):
        return TranscriptChoice(snapshot, "snapshot", problems)
    return TranscriptChoice(primary, "primary", problems)


def first_user_message(path: Path) -> str | None:
    with path.open("rb") as source:
        for line in source:
            try:
                record = json.loads(line)
            except (UnicodeDecodeError, ValueError):
                continue
            if isinstance(record, dict) and record.get("type") == "user.message":
                data = record.get("data")
                content = data.get("content") if isinstance(data, dict) else None
                if isinstance(content, str) and content.strip():
                    return content
    return None


def session_start_cwd(path: Path) -> str | None:
    """Return ``data.context.cwd`` from the transcript's first session.start record."""
    with path.open("rb") as source:
        for line in source:
            try:
                record = json.loads(line)
            except (UnicodeDecodeError, ValueError):
                continue
            if not isinstance(record, dict) or record.get("type") != "session.start":
                continue
            data = record.get("data")
            context = data.get("context") if isinstance(data, dict) else None
            cwd = context.get("cwd") if isinstance(context, dict) else None
            return cwd if isinstance(cwd, str) and cwd.strip() else None
    return None


class LocalGit(Protocol):
    def branch_exists(self, repo: str, branch: str) -> bool: ...

    def commits_ahead(self, repo: str, base: str, branch: str) -> int | None: ...

    def remote_slug(self, repo: str) -> str | None: ...

    def common_repo(self, path: str) -> str | None: ...


_REMOTE = re.compile(r"github\.com[:/]+([^/]+)/([^/]+?)(?:\.git)?/?$", re.IGNORECASE)


class SubprocessGit:
    """Local-only git queries. Never fetches or contacts a remote."""

    @staticmethod
    def _run(cwd: str, *args: str) -> str | None:
        if not Path(cwd).is_dir():
            return None
        try:
            result = subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, timeout=30, check=False)
        except (OSError, subprocess.TimeoutExpired):
            return None
        return result.stdout.strip() if result.returncode == 0 else None

    def branch_exists(self, repo: str, branch: str) -> bool:
        return self._run(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}") is not None

    def commits_ahead(self, repo: str, base: str, branch: str) -> int | None:
        for candidate in (base, f"origin/{base}"):
            out = self._run(repo, "rev-list", "--count", f"{candidate}..refs/heads/{branch}")
            if out is not None and out.isdigit():
                return int(out)
        return None

    def remote_slug(self, repo: str) -> str | None:
        url = self._run(repo, "remote", "get-url", "origin")
        match = _REMOTE.search(url or "")
        return f"{match.group(1)}/{match.group(2)}".lower() if match else None

    def common_repo(self, path: str) -> str | None:
        out = self._run(path, "rev-parse", "--path-format=absolute", "--git-common-dir")
        if not out:
            return None
        common = Path(out)
        return normalize_path(str(common.parent if common.name == ".git" else common))
