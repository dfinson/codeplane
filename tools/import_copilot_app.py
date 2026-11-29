"""Bring recent Copilot desktop app sessions into a CodePlane home.

Runs outside the server process. Every write happens on a staged copy under
the run directory until ``promote``, which replaces the target database only
with ``--confirm``, while holding the runtime lease, and only if the target
still matches the baseline the stage was built from.

Usage:
    uv run python tools/import_copilot_app.py preflight --home HOME --runs DIR
    uv run python tools/import_copilot_app.py stage --home HOME --runs DIR --run-id ID
    uv run python tools/import_copilot_app.py verify --runs DIR --run-id ID
    uv run python tools/import_copilot_app.py promote --home HOME --runs DIR --run-id ID --confirm
    uv run python tools/import_copilot_app.py rollback --run-id ID (--db PATH | --home HOME --confirm)
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import shutil
import sqlite3
import sys
from contextlib import AbstractContextManager, nullcontext
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.models.domain import StateConflictError
from backend.persistence.database import create_engine, create_session_factory, run_migrations
from backend.persistence.governance_ownership import GovernanceRuntimeLease
from backend.persistence.source_session_link_repo import RollbackRefusedError
from backend.services.ingest.copilot_app_import import (
    SOURCE_SYSTEM,
    ImportPlan,
    StageScope,
    build_plan,
    default_cutoff,
    load_target_state,
    rollback_run,
    stage_import,
)
from backend.services.ingest.copilot_app_source import SourcePaths, SubprocessGit, load_snapshot, read_only_uri

DEFAULT_COPILOT_HOME = Path.home() / ".copilot"


class ImportToolError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# SQLite file helpers (plain sqlite3, never the app engine on the target)
# ---------------------------------------------------------------------------


def backup_database(source: Path, destination: Path) -> None:
    """Copy a database with the SQLite backup API, reading the source read-only."""
    if not source.is_file():
        raise ImportToolError(f"database not found: {source}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        raise ImportToolError(f"refusing to overwrite {destination}")
    src = sqlite3.connect(read_only_uri(source), uri=True)
    try:
        dst = sqlite3.connect(destination)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()


def _tables(connection: sqlite3.Connection) -> list[str]:
    rows = connection.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    ).fetchall()
    return [row[0] for row in rows]


def _rows_by_rowid(connection: sqlite3.Connection, table: str) -> Iterator[tuple[Any, tuple[Any, ...]]]:
    """Yield ``(rowid, row)`` in rowid order, or ``(index, row)`` for a table without a rowid."""
    try:
        cursor = connection.execute(f'SELECT rowid, * FROM "{table}" ORDER BY rowid')
    except sqlite3.OperationalError:
        cursor = connection.execute(f'SELECT * FROM "{table}" ORDER BY 1')
        yield from enumerate(cursor)
        return
    for row in cursor:
        yield row[0], row[1:]


def fingerprint(path: Path) -> dict[str, dict[str, Any]]:
    """Per-table row count and a hash of every row in rowid order."""
    connection = sqlite3.connect(read_only_uri(path), uri=True)
    try:
        result: dict[str, dict[str, Any]] = {}
        for table in _tables(connection):
            digest = hashlib.sha256()
            count = 0
            for key, row in _rows_by_rowid(connection, table):
                digest.update(repr((key, row)).encode("utf-8"))
                count += 1
            result[table] = {"rows": count, "sha256": digest.hexdigest()}
        return result
    finally:
        connection.close()


def integrity_problems(path: Path) -> list[str]:
    connection = sqlite3.connect(path)
    try:
        problems = [row[0] for row in connection.execute("PRAGMA integrity_check") if row[0] != "ok"]
        problems += [f"foreign_key_check: {row}" for row in connection.execute("PRAGMA foreign_key_check")]
        return problems
    finally:
        connection.close()


def checkpoint_and_close(path: Path) -> None:
    """Fold any WAL content into the main file. Leaves no WAL bytes behind."""
    connection = sqlite3.connect(path)
    try:
        busy, _, _ = connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        if busy:
            raise ImportToolError(f"checkpoint of {path} was blocked by another connection")
    finally:
        connection.close()


def _sidecars(path: Path) -> list[Path]:
    return [path.with_name(path.name + suffix) for suffix in ("-wal", "-shm", "-journal")]


def remove_sidecars(path: Path) -> None:
    """Delete a closed database's sidecars. Refuses when a WAL still holds data."""
    for sidecar in _sidecars(path):
        if sidecar.exists():
            if sidecar.name.endswith("-wal") and sidecar.stat().st_size:
                raise ImportToolError(f"{sidecar} still holds data after the checkpoint")
            sidecar.unlink()


# ---------------------------------------------------------------------------
# Ownership of a target home
# ---------------------------------------------------------------------------


def require_runtime_stopped(home: Path) -> None:
    run_file = home / "run.json"
    if not run_file.exists():
        return
    from backend.services.dev_restart.launch_profile import LaunchProfile, LaunchProfileInvalidError
    from backend.services.dev_restart.restart_protocol import is_identity_alive

    try:
        profile = LaunchProfile.from_dict(json.loads(run_file.read_text(encoding="utf-8")))
    except (ValueError, LaunchProfileInvalidError):
        # An unreadable run file proves nothing either way; the exclusive lease taken next is the real guard.
        return
    if is_identity_alive(profile.started_pid, profile.started_process_time):
        raise ImportToolError(f"the CodePlane runtime for {home} is running (pid {profile.started_pid}); stop it first")


def own_home(home: Path) -> AbstractContextManager[Any]:
    require_runtime_stopped(home)
    return GovernanceRuntimeLease(home, exclusive=True)


# ---------------------------------------------------------------------------
# Run directory
# ---------------------------------------------------------------------------


class Run:
    def __init__(self, runs: Path, run_id: str) -> None:
        self.run_id = run_id
        self.root = runs / run_id

    @property
    def manifest_path(self) -> Path:
        return self.root / "manifest.json"

    def manifest(self) -> dict[str, Any]:
        if not self.manifest_path.is_file():
            raise ImportToolError(f"no stage for run {self.run_id} under {self.root}")
        manifest: dict[str, Any] = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        return manifest

    def write(self, name: str, payload: Any) -> Path:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, indent=2, sort_keys=True, default=str), encoding="utf-8")
        return path

    def db(self, name: str) -> Path:
        return self.root / name / "data.db"


def isolate_codeplane_home(directory: Path) -> None:
    """Point the backend config at a scratch home before anything resolves it."""
    directory.mkdir(parents=True, exist_ok=True)
    os.environ["CODEPLANE_HOME"] = str(directory)
    import backend.config as backend_config

    backend_config._codeplane_dir = directory


async def plan_against(
    db_path: Path,
    paths: SourcePaths,
    *,
    captured_at: datetime,
    cutoff: datetime,
    scope: StageScope | None = None,
    reserved_ids: frozenset[str] = frozenset(),
) -> ImportPlan:
    engine = create_engine(db_path)
    try:
        target = await load_target_state(create_session_factory(engine))
    finally:
        await engine.dispose()
    snapshot = load_snapshot(paths, captured_at=captured_at)
    return build_plan(
        snapshot, target, cutoff=cutoff, git=SubprocessGit(), paths=paths, scope=scope, reserved_ids=reserved_ids
    )


async def stage_into(db_path: Path, plan: ImportPlan, paths: SourcePaths, run_id: str) -> dict[str, Any]:
    engine = create_engine(db_path)
    try:
        report = await stage_import(create_session_factory(engine), plan, run_id=run_id, paths=paths)
    finally:
        await engine.dispose()
    checkpoint_and_close(db_path)
    return report.to_dict()


def migrated_copy(source: Path, destination: Path) -> None:
    backup_database(source, destination)
    run_migrations(destination)
    checkpoint_and_close(destination)


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


async def cmd_preflight(args: argparse.Namespace) -> dict[str, Any]:
    run = Run(args.runs, args.run_id or f"preflight-{datetime.now(UTC):%Y%m%dT%H%M%SZ}")
    isolate_codeplane_home(run.root / "home")
    live = args.home / "data.db"
    with own_home(args.home):
        backup_database(live, run.root / "preflight-raw.db")
    migrated_copy(run.root / "preflight-raw.db", run.db("preflight"))
    paths = SourcePaths.for_home(args.copilot_home)
    captured_at = datetime.now(UTC)
    plan = await plan_against(
        run.db("preflight"), paths, captured_at=captured_at, cutoff=default_cutoff(captured_at, args.days)
    )
    summary = plan.summary()
    usage = shutil.disk_usage(run.root)
    transcript_bytes = sum(job.transcript.stat().st_size for job in plan.jobs if job.transcript is not None)
    summary["space"] = {"free_bytes": usage.free, "selected_transcript_bytes": transcript_bytes}
    run.write("plan-summary.json", summary)
    return summary


async def cmd_stage(args: argparse.Namespace) -> dict[str, Any]:
    run = Run(args.runs, args.run_id)
    if run.manifest_path.exists():
        raise ImportToolError(f"run {args.run_id} already has a stage; use a new run id")
    isolate_codeplane_home(run.root / "home")
    live = args.home / "data.db"
    with own_home(args.home):
        backup_database(live, run.root / "baseline.db")
    baseline = fingerprint(run.root / "baseline.db")
    migrated_copy(run.root / "baseline.db", run.db("baseline-migrated"))
    run.db("stage").parent.mkdir(parents=True)
    shutil.copyfile(run.db("baseline-migrated"), run.db("stage"))

    paths = SourcePaths.for_home(args.copilot_home)
    captured_at = datetime.now(UTC)
    cutoff = default_cutoff(captured_at, args.days)
    plan = await plan_against(run.db("stage"), paths, captured_at=captured_at, cutoff=cutoff)
    report = await stage_into(run.db("stage"), plan, paths, run.run_id)
    run.write("plan-summary.json", plan.summary())
    run.write("report.json", report)
    run.write(
        "manifest.json",
        {
            "run_id": run.run_id,
            "target_home": str(args.home.resolve()),
            "copilot_home": str(args.copilot_home.resolve()),
            "captured_at": captured_at.isoformat(),
            "cutoff": cutoff.isoformat(),
            "days": args.days,
            "baseline_fingerprint": baseline,
            "jobs": {job.source_id: job.job_id for job in plan.jobs},
            "sessions": plan.scope().to_dict(),
        },
    )
    return {"plan": plan.summary(), "report": report}


def _count(path: Path, sql: str, params: tuple[Any, ...] = ()) -> int:
    connection = sqlite3.connect(read_only_uri(path), uri=True)
    try:
        return int(connection.execute(sql, params).fetchone()[0])
    finally:
        connection.close()


def _missing_or_different(
    old: Iterator[tuple[Any, tuple[Any, ...]]], new: Iterator[tuple[Any, tuple[Any, ...]]]
) -> int:
    """Merge-walk two key-ordered row streams; count old rows absent or changed in ``new``."""
    differing = 0
    current = next(new, None)
    for key, row in old:
        while current is not None and current[0] < key:
            current = next(new, None)
        if current is None or current[0] != key or current[1] != row:
            differing += 1
    return differing


def changed_baseline_rows(baseline: Path, stage: Path) -> dict[str, int]:
    """Rows of the migrated baseline that are missing or different in the stage."""
    before = sqlite3.connect(read_only_uri(baseline), uri=True)
    after = sqlite3.connect(read_only_uri(stage), uri=True)
    try:
        changed: dict[str, int] = {}
        for table in _tables(before):
            if table == "alembic_version":
                continue
            differing = _missing_or_different(_rows_by_rowid(before, table), _rows_by_rowid(after, table))
            if differing:
                changed[table] = differing
        return changed
    finally:
        before.close()
        after.close()


def stage_checks(run: Run, report: dict[str, Any]) -> dict[str, Any]:
    stage, baseline = run.db("stage"), run.db("baseline-migrated")
    checks: dict[str, Any] = {"integrity": integrity_problems(stage)}
    checks["duplicate_sdk_session_ids"] = _count(
        stage,
        "SELECT COUNT(*) FROM (SELECT sdk_session_id FROM jobs WHERE sdk_session_id IS NOT NULL "
        "GROUP BY sdk_session_id HAVING COUNT(*) > 1)",
    )
    checks["changed_baseline_rows"] = changed_baseline_rows(baseline, stage)
    checks["invalid_imported_jobs"] = _count(
        stage,
        "SELECT COUNT(*) FROM jobs WHERE id IN "
        "(SELECT target_id FROM source_session_links WHERE target_kind = 'job' AND run_id = ?) "
        "AND (source != 'managed' OR sdk_session_id IS NULL "
        "OR project_id IS NULL OR project_id NOT IN (SELECT id FROM projects) "
        "OR (parent_job_id IS NOT NULL AND parent_job_id NOT IN (SELECT id FROM jobs)))",
        (run.run_id,),
    )
    deltas = {
        "jobs": ("SELECT COUNT(*) FROM jobs", report["jobs_created"]),
        "chats": ("SELECT COUNT(*) FROM chats", report["chats_created"]),
        "projects": ("SELECT COUNT(*) FROM projects", report["projects_created"]),
        "events": ("SELECT COUNT(*) FROM events", report["events"]),
    }
    checks["unreconciled_counts"] = {
        name: {"expected": expected, "actual": _count(stage, sql) - _count(baseline, sql)}
        for name, (sql, expected) in deltas.items()
        if _count(stage, sql) - _count(baseline, sql) != expected
    }
    return checks


def _job_ids(path: Path) -> dict[str, str]:
    connection = sqlite3.connect(read_only_uri(path), uri=True)
    try:
        return dict(connection.execute("SELECT sdk_session_id, id FROM jobs WHERE sdk_session_id IS NOT NULL"))
    finally:
        connection.close()


def _linked_sources(path: Path, kind: str) -> set[str]:
    """Source session ids linked to a target of ``kind``, from any run."""
    connection = sqlite3.connect(read_only_uri(path), uri=True)
    try:
        rows = connection.execute(
            "SELECT source_id FROM source_session_links WHERE source_system = ? AND target_kind = ?",
            (SOURCE_SYSTEM, kind),
        )
        return {row[0] for row in rows}
    finally:
        connection.close()


def _job_titles(path: Path, job_ids: Iterable[str]) -> dict[str, str]:
    connection = sqlite3.connect(read_only_uri(path), uri=True)
    try:
        titles: dict[str, str] = {}
        for job_id in job_ids:
            row = connection.execute("SELECT title FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if row is not None:
                titles[job_id] = row[0]
        return titles
    finally:
        connection.close()


def changed_since_stage(
    staged_jobs: dict[str, str], staged_titles: dict[str, str], scope: StageScope, current: ImportPlan
) -> dict[str, str]:
    """Staged sessions the source has since changed in a way that alters planning.

    A fresh plan of a changed session would differ from the stage for reasons outside the
    planner (the session is gone, now skipped, became a chat or a job, or was renamed), so the
    determinism check leaves these sessions out instead of reporting them as mismatches.
    """
    current_jobs = {job.source_id: job for job in current.jobs}
    current_chats = {chat.source_id for chat in current.chats}
    changed: dict[str, str] = {}
    for sid in sorted(scope.planned):
        if sid in staged_jobs:
            job = current_jobs.get(sid)
            if job is None:
                changed[sid] = "now_chat" if sid in current_chats else "no_longer_planned"
            elif staged_titles.get(staged_jobs[sid]) != job.title:
                changed[sid] = "renamed"
        elif sid not in current_chats:
            changed[sid] = "now_job" if sid in current_jobs else "no_longer_planned"
    return changed


async def cmd_verify(args: argparse.Namespace) -> dict[str, Any]:
    run = Run(args.runs, args.run_id)
    manifest = run.manifest()
    if "sessions" not in manifest:
        raise ImportToolError(f"run {args.run_id} predates scoped verification; stage it again under a new run id")
    scope = StageScope.from_dict(manifest["sessions"])
    report = json.loads((run.root / "report.json").read_text(encoding="utf-8"))
    isolate_codeplane_home(run.root / "home")
    paths = SourcePaths.for_home(Path(manifest["copilot_home"]))
    captured_at = datetime.fromisoformat(manifest["captured_at"])
    cutoff = datetime.fromisoformat(manifest["cutoff"])
    result: dict[str, Any] = {"stage": stage_checks(run, report)}

    # Idempotence: running the same import again over the stage creates nothing. The source keeps
    # changing after capture, so both re-plans stay within the stage's sessions: appends from
    # sessions that kept running are source growth, and sessions that appeared, finished or were
    # resumed since are reported as outside the scope. Any other difference still fails.
    rerun = run.db("verify-rerun")
    if rerun.parent.exists():
        shutil.rmtree(rerun.parent)
    rerun.parent.mkdir(parents=True)
    shutil.copyfile(run.db("stage"), rerun)
    plan = await plan_against(rerun, paths, captured_at=captured_at, cutoff=cutoff, scope=scope)
    rerun_report = await stage_into(rerun, plan, paths, f"{run.run_id}-verify-rerun")
    staged_problems = report.get("problems", {})
    result["rerun"] = {key: rerun_report[key] for key in ("projects_created", "jobs_created", "chats_created")}
    result["rerun"]["source_growth"] = {key: rerun_report[key] for key in ("jobs_appended", "chats_appended", "events")}
    result["rerun"]["source_growth"]["sessions"] = dict(sorted(plan.outside_scope.items()))
    result["rerun"]["new_problems"] = {
        sid: problem for sid, problem in rerun_report["problems"].items() if staged_problems.get(sid) != problem
    }
    result["rerun"]["integrity"] = integrity_problems(rerun)

    # Determinism: a second stage from the same baseline yields the same job identities. Sessions
    # the source changed since the stage are left out of it, with their staged ids reserved so the
    # ids of later same-titled jobs do not shift, and reported instead of compared.
    staged_jobs: dict[str, str] = manifest["jobs"]
    changed = changed_since_stage(staged_jobs, _job_titles(run.db("stage"), staged_jobs.values()), scope, plan)
    second = run.db("verify-second")
    if second.parent.exists():
        shutil.rmtree(second.parent)
    second.parent.mkdir(parents=True)
    shutil.copyfile(run.db("baseline-migrated"), second)
    unchanged = scope.planned - changed.keys()
    second_scope = StageScope(unchanged, scope.skipped, scope.unresolved)
    reserved = frozenset(staged_jobs[sid] for sid in changed if sid in staged_jobs)
    second_plan = await plan_against(
        second, paths, captured_at=captured_at, cutoff=cutoff, scope=second_scope, reserved_ids=reserved
    )
    await stage_into(second, second_plan, paths, run.run_id)
    second_ids = _job_ids(second)
    staged_chats = {sid for sid in unchanged if sid not in staged_jobs}
    result["determinism"] = {
        "job_id_mismatches": sorted(
            sid for sid in unchanged if sid in staged_jobs and second_ids.get(sid) != staged_jobs[sid]
        ),
        "chat_mismatches": sorted(staged_chats ^ (_linked_sources(second, "chat") & unchanged)),
        "source_changed": changed,
    }
    stage = result["stage"]
    result["ok"] = (
        not stage["integrity"]
        and not stage["duplicate_sdk_session_ids"]
        and not stage["changed_baseline_rows"]
        and not stage["invalid_imported_jobs"]
        and not stage["unreconciled_counts"]
        and not result["rerun"]["integrity"]
        and not result["rerun"]["new_problems"]
        and result["rerun"]["projects_created"]
        == result["rerun"]["jobs_created"]
        == result["rerun"]["chats_created"]
        == 0
        and not result["determinism"]["job_id_mismatches"]
        and not result["determinism"]["chat_mismatches"]
    )
    run.write("verify.json", result)
    return result


def cmd_promote(args: argparse.Namespace) -> dict[str, Any]:
    if not args.confirm:
        raise ImportToolError("promote replaces the target database; pass --confirm to proceed")
    run = Run(args.runs, args.run_id)
    manifest = run.manifest()
    verify_path = run.root / "verify.json"
    if not verify_path.is_file() or not json.loads(verify_path.read_text(encoding="utf-8")).get("ok"):
        raise ImportToolError("run verify first; promotion needs a passing verify.json")
    live = args.home / "data.db"
    pending = live.with_name("data.db.pending")
    journal: dict[str, Any] = {"run_id": run.run_id, "target": str(live.resolve()), "steps": []}

    def step(name: str) -> None:
        journal["steps"].append({"step": name, "at": datetime.now(UTC).isoformat()})
        run.write("journal.json", journal)

    with own_home(args.home):
        if pending.exists() or any(sidecar.exists() for sidecar in _sidecars(pending)):
            pending.unlink(missing_ok=True)
            for sidecar in _sidecars(pending):
                sidecar.unlink(missing_ok=True)
            step("removed_leftover_pending")
        checkpoint_and_close(live)
        if fingerprint(live) != manifest["baseline_fingerprint"]:
            raise ImportToolError("the target changed since the stage was built; stage a new run")
        step("target_matches_baseline")
        candidate = run.root / "candidate.db"
        if candidate.exists():
            candidate.unlink()
        checkpoint_and_close(run.db("stage"))
        backup_database(run.db("stage"), candidate)
        if integrity_problems(candidate):
            raise ImportToolError("candidate failed integrity checks")
        expected = fingerprint(candidate)
        step("candidate_written")
        backup = run.root / "live-backup.db"
        # A backup left by an interrupted attempt is reused only when it still holds the baseline.
        if not backup.exists() or fingerprint(backup) != manifest["baseline_fingerprint"]:
            backup.unlink(missing_ok=True)
            backup_database(live, backup)
        step("target_backed_up")
        backup_database(candidate, pending)
        with open(pending, "rb+") as handle:
            os.fsync(handle.fileno())
        if fingerprint(pending) != expected:
            raise ImportToolError("pending copy does not match the candidate")
        remove_sidecars(pending)
        step("pending_written")
        if args.stop_before_replace:
            step("stopped_before_replace")
            return journal
        remove_sidecars(live)
        remove_sidecars(pending)
        os.replace(pending, live)
        step("replaced")
        problems = integrity_problems(live)
        if problems or fingerprint(live) != expected:
            raise ImportToolError(f"promoted file failed checks: {problems}; restore {backup}")
        step("verified")
    return journal


async def cmd_rollback(args: argparse.Namespace) -> dict[str, Any]:
    ownership: AbstractContextManager[Any]
    if args.db is not None:
        db_path, ownership = args.db, nullcontext()
    else:
        if not args.confirm:
            raise ImportToolError("rollback against a CodePlane home deletes rows there; pass --confirm to proceed")
        db_path, ownership = args.home / "data.db", own_home(args.home)
    with ownership:
        engine = create_engine(db_path)
        try:
            deletion = await rollback_run(create_session_factory(engine), args.run_id)
        finally:
            await engine.dispose()
    return {"deleted": deletion.deleted, "kept_projects": deletion.kept_projects}


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)

    def add(name: str, *, home: bool, runs: bool, run_id: bool) -> argparse.ArgumentParser:
        sub = commands.add_parser(name)
        if home:
            sub.add_argument("--home", type=Path, required=name != "rollback", help="target CodePlane home")
        if runs:
            sub.add_argument("--runs", type=Path, required=True, help="directory holding run directories")
        sub.add_argument("--run-id", required=run_id)
        return sub

    for name in ("preflight", "stage"):
        sub = add(name, home=True, runs=True, run_id=name == "stage")
        sub.add_argument("--copilot-home", type=Path, default=DEFAULT_COPILOT_HOME)
        sub.add_argument("--days", type=int, default=21)
    add("verify", home=False, runs=True, run_id=True)
    promote = add("promote", home=True, runs=True, run_id=True)
    promote.add_argument("--confirm", action="store_true")
    promote.add_argument("--stop-before-replace", action="store_true", help="rehearse a crash before the replace")
    rollback = add("rollback", home=True, runs=False, run_id=True)
    rollback.add_argument("--db", type=Path, help="a staged database; no lease is taken")
    rollback.add_argument("--confirm", action="store_true")
    args = parser.parse_args(argv)
    if args.command == "rollback" and (args.db is None) == (args.home is None):
        parser.error("rollback needs exactly one of --db or --home")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    handlers = {
        "preflight": cmd_preflight,
        "stage": cmd_stage,
        "verify": cmd_verify,
        "promote": cmd_promote,
        "rollback": cmd_rollback,
    }
    handler = handlers[args.command]
    try:
        result = asyncio.run(handler(args)) if asyncio.iscoroutinefunction(handler) else handler(args)
    except (ImportToolError, RollbackRefusedError, StateConflictError, sqlite3.Error, OSError, LookupError) as exc:
        print(f"error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, sort_keys=True, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
