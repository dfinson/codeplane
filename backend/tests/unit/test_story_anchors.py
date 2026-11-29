"""Story reference anchoring to diff hunks."""

from __future__ import annotations

from backend.services.artifacts.diff_service import DiffService
from backend.services.artifacts.story_anchors import story_reference_anchors

_DIFF = (
    "diff --git a/m.py b/m.py\n--- a/m.py\n+++ b/m.py\n"
    "@@ -1,3 +1,3 @@\n a\n-b\n+B\n c\n"
    "@@ -10,3 +10,2 @@\n x\n-gone\n y\n"
    "@@ -30,1 +29,2 @@\n z\n+new_z\n"
)


def _file():
    return DiffService._parse_unified_diff(_DIFF)[0]


def test_git_diff_snippet_selects_its_hunks_by_content() -> None:
    file = _file()
    # The story service stores ``git diff`` output; line numbers may differ but bodies match.
    snippet = "diff --git a/m.py b/m.py\n--- a/m.py\n+++ b/m.py\n@@ -40,1 +41,2 @@\n z\n+new_z\n"
    anchors = story_reference_anchors("m.py", snippet, file)
    assert [(a.hunk_key, a.start_line, a.end_line) for a in anchors] == [(file.hunks[2].hunk_key, 29, 30)]


def test_edit_snippet_matches_hunk() -> None:
    file = _file()
    anchors = story_reference_anchors("m.py", "- b\n+ B", file)
    assert [a.hunk_key for a in anchors] == [file.hunks[0].hunk_key]
    assert anchors[0].side == "new"


def test_unmatched_snippet_falls_back_to_file_anchor() -> None:
    anchors = story_reference_anchors("m.py", "+ unrelated", _file())
    assert len(anchors) == 1
    assert anchors[0].file_path == "m.py"
    assert anchors[0].hunk_key is None


def test_file_absent_from_diff_has_no_anchors() -> None:
    assert story_reference_anchors("m.py", "+ x", None) == []


def test_deletion_only_hunk_anchors_old_side() -> None:
    file = DiffService._parse_unified_diff(
        "diff --git a/d.py b/d.py\n--- a/d.py\n+++ b/d.py\n@@ -5,2 +4,0 @@\n-one\n-two\n"
    )[0]
    (anchor,) = story_reference_anchors("d.py", None, file)
    assert (anchor.side, anchor.start_line, anchor.end_line) == ("old", 5, 6)
    assert anchor.hunk_key == file.hunks[0].hunk_key
