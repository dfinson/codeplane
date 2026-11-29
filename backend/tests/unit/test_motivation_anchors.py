"""Tests for stable hunk keys and edit-to-hunk motivation anchoring."""

from __future__ import annotations

import json

from backend.models.api_schemas import (
    DiffFileModel,
    DiffHunkModel,
    DiffLineModel,
    FileMotivation,
    HunkMotivation,
)
from backend.services.artifacts.motivation_anchors import anchor_span_edits, match_edit_hunk


def _hunk(start: int, *lines: tuple[str, str]) -> DiffHunkModel:
    return DiffHunkModel(
        old_start=start,
        old_lines=len(lines),
        new_start=start,
        new_lines=len(lines),
        lines=[DiffLineModel(type=t, content=c) for t, c in lines],
    )


def _file(*hunks: DiffHunkModel) -> DiffFileModel:
    return DiffFileModel(path="a.py", status="modified", additions=0, deletions=0, hunks=list(hunks))


class TestHunkKey:
    def test_key_survives_line_shift(self) -> None:
        body = (("deletion", "x = 1"), ("addition", "x = 2"))
        assert _file(_hunk(10, *body)).hunks[0].hunk_key == _file(_hunk(42, *body)).hunks[0].hunk_key

    def test_key_changes_with_content(self) -> None:
        a = _file(_hunk(1, ("addition", "x = 2"))).hunks[0].hunk_key
        b = _file(_hunk(1, ("addition", "x = 3"))).hunks[0].hunk_key
        assert a != b

    def test_duplicate_bodies_get_suffixes(self) -> None:
        body = (("addition", "pass"),)
        f = _file(_hunk(1, *body), _hunk(20, *body), _hunk(40, *body))
        base = f.hunks[0].hunk_key
        assert [h.hunk_key for h in f.hunks] == [base, f"{base}-2", f"{base}-3"]

    def test_round_trip_keeps_keys(self) -> None:
        body = (("addition", "pass"),)
        f = _file(_hunk(1, *body), _hunk(20, *body))
        again = DiffFileModel.model_validate(f.model_dump())
        assert [h.hunk_key for h in again.hunks] == [h.hunk_key for h in f.hunks]

    def test_serialized_as_camel_case(self) -> None:
        f = _file(_hunk(1, ("addition", "pass")))
        assert f.model_dump(by_alias=True)["hunks"][0]["hunkKey"] == f.hunks[0].hunk_key


class TestMatchEditHunk:
    def test_single_hunk_matches_directly(self) -> None:
        f = _file(_hunk(1, ("addition", "y")))
        assert match_edit_hunk(f, {}) is f.hunks[0]

    def test_best_hunk_by_old_and_new_content(self) -> None:
        f = _file(
            _hunk(1, ("deletion", "pass")),
            _hunk(30, ("deletion", "def foo():"), ("deletion", "    return 1"), ("addition", "    return 2")),
        )
        args = {"old_str": "def foo():\n    return 1", "new_str": "def foo():\n    return 2"}
        assert match_edit_hunk(f, args) is f.hunks[1]

    def test_no_match_below_threshold(self) -> None:
        f = _file(_hunk(1, ("deletion", "x")), _hunk(9, ("deletion", "y")))
        assert match_edit_hunk(f, {"oldString": "something else entirely"}) is None


class TestAnchorSpanEdits:
    def _span(self, args: dict[str, str], summary: str = "Fix\nBecause") -> dict[str, str]:
        return {
            "edit_motivations": json.dumps([{"edit_key": "k1", "summary": summary}]),
            "tool_args_json": json.dumps(args),
        }

    def test_matched_edit_keyed_by_file_and_hunk(self) -> None:
        f = _file(_hunk(1, ("deletion", "x")), _hunk(9, ("deletion", "y")))
        file_mots: dict[str, FileMotivation] = {}
        hunk_mots: dict[str, HunkMotivation] = {}
        anchor_span_edits(self._span({"old_str": "y"}), "a.py", f, file_mots, hunk_mots)
        key = f"a.py#{f.hunks[1].hunk_key}"
        assert list(hunk_mots) == [key]
        assert hunk_mots[key].title == "Fix"
        assert hunk_mots[key].why == "Because"
        assert file_mots == {}

    def test_unmatched_edit_kept_on_file(self) -> None:
        f = _file(_hunk(1, ("deletion", "x")), _hunk(9, ("deletion", "y")))
        file_mots: dict[str, FileMotivation] = {}
        hunk_mots: dict[str, HunkMotivation] = {}
        anchor_span_edits(self._span({"old_str": "zzz"}), "a.py", f, file_mots, hunk_mots)
        assert hunk_mots == {}
        unmatched = file_mots["a.py"].unmatched_edits
        assert [(m.edit_key, m.hunk_key, m.file_path) for m in unmatched] == [("k1", "", "a.py")]

    def test_missing_file_keeps_edit_unmatched(self) -> None:
        file_mots: dict[str, FileMotivation] = {}
        hunk_mots: dict[str, HunkMotivation] = {}
        anchor_span_edits(self._span({}), "gone.py", None, file_mots, hunk_mots)
        assert len(file_mots["gone.py"].unmatched_edits) == 1

    def test_ignores_malformed_edit_motivations(self) -> None:
        f = _file(_hunk(1, ("addition", "y")))
        for raw in (None, "", "not json", "[]", '{"a": 1}'):
            file_mots: dict[str, FileMotivation] = {}
            hunk_mots: dict[str, HunkMotivation] = {}
            anchor_span_edits({"edit_motivations": raw}, "a.py", f, file_mots, hunk_mots)
            assert (file_mots, hunk_mots) == ({}, {})
