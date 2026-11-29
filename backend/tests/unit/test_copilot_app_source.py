"""Tests for the Copilot app source loader helpers."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from backend.services.ingest.copilot_app_source import session_start_cwd

if TYPE_CHECKING:
    from pathlib import Path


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
