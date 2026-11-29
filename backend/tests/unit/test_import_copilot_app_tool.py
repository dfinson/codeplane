from __future__ import annotations

import importlib.util
import sqlite3
from pathlib import Path

import pytest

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
