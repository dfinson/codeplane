"""Tests for the Copilot app source loader helpers."""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from pathlib import Path

import pytest

from backend.services.ingest.copilot_app_source import (
    connect_read_only,
    read_only_uri,
    session_start_cwd,
    strip_extended_prefix,
)


def _start(cwd: object) -> bytes:
    return json.dumps({"type": "session.start", "data": {"context": {"cwd": cwd}}}).encode() + b"\n"


def test_returns_first_session_start_cwd(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    path.write_bytes(
        b'{"type": "user.message", "data": {"content": "hi"}}\n' + _start("C:\\repo\\a") + _start("C:\\repo\\b")
    )
    assert session_start_cwd(path) == "C:\\repo\\a"


def test_skips_malformed_and_undecodable_lines(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    path.write_bytes(b"not json\n\xff\xfe\x00\n[1, 2]\n" + _start("/work/repo"))
    assert session_start_cwd(path) == "/work/repo"


def test_missing_start_record_returns_none(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    path.write_bytes(b'{"type": "user.message", "data": {"content": "hi"}}\n')
    assert session_start_cwd(path) is None


def test_blank_or_non_string_cwd_returns_none(tmp_path: Path) -> None:
    blank = tmp_path / "blank.jsonl"
    blank.write_bytes(_start("   ") + _start("/later"))
    assert session_start_cwd(blank) is None
    numeric = tmp_path / "numeric.jsonl"
    numeric.write_bytes(_start(5))
    assert session_start_cwd(numeric) is None


def test_strip_extended_prefix_handles_drive_and_unc_forms() -> None:
    assert strip_extended_prefix("\\\\?\\C:\\x\\data.db") == "C:\\x\\data.db"
    assert strip_extended_prefix("\\\\?\\UNC\\srv\\share\\data.db") == "\\\\srv\\share\\data.db"
    assert strip_extended_prefix("C:\\x\\data.db") == "C:\\x\\data.db"


@pytest.mark.skipif(sys.platform != "win32", reason="extended-length paths are Windows-only")
def test_connect_read_only_accepts_an_extended_length_path(tmp_path: Path) -> None:
    db = tmp_path / "app.db"
    writer = sqlite3.connect(db)
    writer.execute("CREATE TABLE t (v TEXT)")
    writer.execute("INSERT INTO t VALUES ('x')")
    writer.commit()
    writer.close()

    connection = connect_read_only(Path("\\\\?\\" + str(db.resolve())))
    try:
        assert connection.execute("SELECT v FROM t").fetchall() == [("x",)]
        with pytest.raises(sqlite3.OperationalError):
            connection.execute("INSERT INTO t VALUES ('y')")
    finally:
        connection.close()


@pytest.mark.skipif(sys.platform != "win32", reason="UNC paths are Windows-only")
def test_connect_read_only_opens_a_unc_path(tmp_path: Path) -> None:
    db = (tmp_path / "app.db").resolve()
    writer = sqlite3.connect(db)
    writer.execute("CREATE TABLE t (v TEXT)")
    writer.execute("INSERT INTO t VALUES ('x')")
    writer.commit()
    writer.close()
    unc = Path(f"\\\\{os.environ.get('COMPUTERNAME', 'localhost')}\\{db.drive[0]}$" + str(db)[2:])
    if not unc.exists():
        pytest.skip("administrative share is not reachable")

    assert read_only_uri(unc).startswith("file:////")
    connection = connect_read_only(unc)
    try:
        assert connection.execute("SELECT v FROM t").fetchall() == [("x",)]
    finally:
        connection.close()
