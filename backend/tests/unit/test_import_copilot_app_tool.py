from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import sqlite3
from pathlib import Path

import pytest

from backend.persistence.governance_ownership import GovernanceRuntimeLease
from backend.persistence.source_session_link_repo import RollbackRefusedError

_TOOL = Path(__file__).resolve().parents[3] / "tools" / "import_copilot_app.py"
_spec = importlib.util.spec_from_file_location("import_copilot_app", _TOOL)
assert _spec is not None and _spec.loader is not None
tool = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tool)


def _db(path: Path, rows: list[tuple[str, str]]) -> Path:
    connection = sqlite3.connect(path)
    connection.execute("CREATE TABLE jobs (id TEXT PRIMARY KEY, title TEXT)")
    connection.executemany("INSERT INTO jobs VALUES (?, ?)", rows)
    connection.commit()
    connection.close()
    return path


def test_fingerprint_tracks_row_content_not_just_counts(tmp_path: Path) -> None:
    first = _db(tmp_path / "a.db", [("j1", "one")])
    same = _db(tmp_path / "b.db", [("j1", "one")])
    edited = _db(tmp_path / "c.db", [("j1", "changed")])

    assert tool.fingerprint(first) == tool.fingerprint(same)
    assert tool.fingerprint(first)["jobs"]["rows"] == tool.fingerprint(edited)["jobs"]["rows"] == 1
    assert tool.fingerprint(first) != tool.fingerprint(edited)


def test_promote_refuses_without_confirm_and_leaves_target_untouched(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    live = _db(home / "data.db", [("j1", "one")])
    before = tool.fingerprint(live)

    args = tool.parse_args(["promote", "--home", str(home), "--runs", str(tmp_path / "runs"), "--run-id", "r1"])
    with pytest.raises(tool.ImportToolError, match="--confirm"):
        tool.cmd_promote(args)

    assert tool.fingerprint(live) == before
    assert not (home / "data.db.pending").exists()


def test_promote_replaces_target_and_leaves_no_pending_files(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    live = _db(home / "data.db", [("j1", "one")])
    run = tool.Run(tmp_path / "runs", "r1")
    run.db("stage").parent.mkdir(parents=True)
    stage = _db(run.db("stage"), [("j1", "one"), ("j2", "two")])
    connection = sqlite3.connect(stage)
    connection.execute("PRAGMA journal_mode=WAL").fetchone()
    connection.close()
    run.write("manifest.json", {"baseline_fingerprint": tool.fingerprint(live)})
    run.write("verify.json", {"ok": True})
    (home / "data.db.pending-wal").write_bytes(b"")
    (home / "data.db.pending-shm").write_bytes(b"stale")

    args = tool.parse_args(
        ["promote", "--home", str(home), "--runs", str(tmp_path / "runs"), "--run-id", "r1", "--confirm"]
    )
    journal = tool.cmd_promote(args)

    assert [entry["step"] for entry in journal["steps"]][0] == "removed_leftover_pending"
    assert journal["steps"][-1]["step"] == "verified"
    assert tool.fingerprint(live)["jobs"]["rows"] == 2
    assert sorted(path.name for path in home.glob("data.db.pending*")) == []


def test_fingerprint_digest_is_pinned(tmp_path: Path) -> None:
    db = _db(tmp_path / "a.db", [("j1", "one"), ("j2", "two")])
    expected = hashlib.sha256()
    for rowid, row in ((1, ("j1", "one")), (2, ("j2", "two"))):
        expected.update(repr((rowid, row)).encode("utf-8"))

    assert tool.fingerprint(db)["jobs"] == {"rows": 2, "sha256": expected.hexdigest()}


def test_missing_or_different_merge_walks_key_ordered_rows() -> None:
    old = [(1, ("a",)), (2, ("b",)), (4, ("d",)), (5, ("e",))]
    new = [(1, ("a",)), (2, ("B",)), (3, ("c",)), (5, ("e",)), (6, ("f",))]

    assert tool._missing_or_different(iter(old), iter(new)) == 2
    assert tool._missing_or_different(iter(old), iter([])) == 4
    assert tool._missing_or_different(iter([]), iter(new)) == 0


def _ready_run(tmp_path: Path, home: Path) -> Path:
    home.mkdir()
    live = _db(home / "data.db", [("j1", "one")])
    run = tool.Run(tmp_path / "runs", "r1")
    run.db("stage").parent.mkdir(parents=True)
    _db(run.db("stage"), [("j1", "one"), ("j2", "two")])
    run.write("manifest.json", {"baseline_fingerprint": tool.fingerprint(live)})
    run.write("verify.json", {"ok": True})
    return live


def test_main_reports_a_busy_home_as_a_refusal(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    home = tmp_path / "home"
    live = _ready_run(tmp_path, home)
    before = tool.fingerprint(live)
    lease = GovernanceRuntimeLease(home, exclusive=True).acquire()
    try:
        code = tool.main(
            ["promote", "--home", str(home), "--runs", str(tmp_path / "runs"), "--run-id", "r1", "--confirm"]
        )
    finally:
        lease.close()

    assert code == 2
    assert "StateConflictError" in capsys.readouterr().err
    assert tool.fingerprint(live) == before


def test_main_reports_a_refused_rollback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def refuse(*_: object) -> None:
        raise RollbackRefusedError("job j9 outside the run is a child of j1")

    monkeypatch.setattr(tool, "rollback_run", refuse)
    code = tool.main(["rollback", "--run-id", "r1", "--db", str(_db(tmp_path / "stage.db", []))])

    assert code == 2
    assert "RollbackRefusedError: job j9" in capsys.readouterr().err


def test_promote_replaces_a_stale_backup(tmp_path: Path) -> None:
    home = tmp_path / "home"
    live = _ready_run(tmp_path, home)
    baseline = tool.fingerprint(live)
    stale = _db(tmp_path / "runs" / "r1" / "live-backup.db", [("old", "stale")])

    args = tool.parse_args(
        ["promote", "--home", str(home), "--runs", str(tmp_path / "runs"), "--run-id", "r1", "--confirm"]
    )
    tool.cmd_promote(args)

    assert tool.fingerprint(stale) == baseline


def test_promote_refuses_when_target_changed_since_stage(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    live = _db(home / "data.db", [("j1", "one")])
    run = tool.Run(tmp_path / "runs", "r1")
    run.write("manifest.json", {"baseline_fingerprint": tool.fingerprint(live)})
    run.write("verify.json", {"ok": True})
    connection = sqlite3.connect(live)
    connection.execute("INSERT INTO jobs VALUES ('j2', 'two')")
    connection.commit()
    connection.close()

    args = tool.parse_args(
        ["promote", "--home", str(home), "--runs", str(tmp_path / "runs"), "--run-id", "r1", "--confirm"]
    )
    with pytest.raises(tool.ImportToolError, match="changed since the stage"):
        tool.cmd_promote(args)

    assert not (home / "data.db.pending").exists()


def test_verify_refuses_a_run_staged_before_scoped_verification(tmp_path: Path) -> None:
    run = tool.Run(tmp_path / "runs", "r1")
    run.root.mkdir(parents=True)
    run.write("manifest.json", {"copilot_home": str(tmp_path / "app"), "captured_at": "2026-11-26T12:00:00+00:00"})

    args = tool.parse_args(["verify", "--runs", str(tmp_path / "runs"), "--run-id", "r1"])
    with pytest.raises(tool.ImportToolError, match="predates scoped verification"):
        asyncio.run(tool.cmd_verify(args))

    assert not (run.root / "home").exists()


def test_changed_since_stage_names_sessions_whose_planning_inputs_moved() -> None:
    from types import SimpleNamespace

    from backend.services.ingest.copilot_app_import import StageScope

    staged_jobs = {"same": "same-job", "renamed": "old-title", "gone": "gone-job", "to-chat": "chat-job"}
    titles = {"same-job": "Same", "old-title": "Old", "gone-job": "Gone", "chat-job": "Chat"}
    scope = StageScope(frozenset({*staged_jobs, "hub", "to-job", "chat-gone"}), {}, {})
    current = SimpleNamespace(
        jobs=[
            SimpleNamespace(source_id="same", title="Same"),
            SimpleNamespace(source_id="renamed", title="New"),
            SimpleNamespace(source_id="to-job", title="Job"),
        ],
        chats=[SimpleNamespace(source_id="hub"), SimpleNamespace(source_id="to-chat")],
    )

    assert tool.changed_since_stage(staged_jobs, titles, scope, current) == {
        "chat-gone": "no_longer_planned",
        "gone": "no_longer_planned",
        "renamed": "renamed",
        "to-chat": "now_chat",
        "to-job": "now_job",
    }
