"""Anchor code-review story references to hunks in the job's current diff."""

from __future__ import annotations

from typing import TYPE_CHECKING

from backend.models.api_schemas import StoryAnchor, hunk_content_hash
from backend.services.artifacts.diff_service import DiffService
from backend.services.artifacts.motivation_anchors import match_edit_hunk

if TYPE_CHECKING:
    from backend.models.api_schemas import DiffFileModel, DiffHunkModel, StoryBlock


def _hunk_anchor(file_path: str, hunk: DiffHunkModel) -> StoryAnchor:
    if hunk.new_lines > 0:
        return StoryAnchor(
            file_path=file_path,
            hunk_key=hunk.hunk_key,
            side="new",
            start_line=hunk.new_start,
            end_line=hunk.new_start + hunk.new_lines - 1,
        )
    # Deletion-only hunk: the lines exist only on the old side.
    return StoryAnchor(
        file_path=file_path,
        hunk_key=hunk.hunk_key,
        side="old",
        start_line=hunk.old_start,
        end_line=hunk.old_start + max(hunk.old_lines, 1) - 1,
    )


def _hunks_from_git_diff(file: DiffFileModel, snippet: str) -> list[DiffHunkModel]:
    snippet_hashes = {hunk_content_hash(h.lines) for f in DiffService._parse_unified_diff(snippet) for h in f.hunks}
    return [h for h in file.hunks if h.hunk_key.split("-", 1)[0] in snippet_hashes]


def _hunk_from_edit_snippet(file: DiffFileModel, snippet: str) -> DiffHunkModel | None:
    # Trail snippets are "- old" / "+ new" lines (see trail.node_builder._extract_snippet).
    removed: list[str] = []
    added: list[str] = []
    for line in snippet.splitlines():
        if line.startswith("-"):
            removed.append(line[1:])
        elif line.startswith("+"):
            added.append(line[1:])
    return match_edit_hunk(file, {"old_str": "\n".join(removed), "new_str": "\n".join(added)})


def story_reference_anchors(file_path: str, snippet: str | None, file: DiffFileModel | None) -> list[StoryAnchor]:
    """Return the diff anchors for one story reference.

    An empty list means the file is not in the current diff. A single anchor
    with ``hunk_key`` None means the file changed but the reference could not
    be narrowed to a hunk.
    """
    if file is None:
        return []
    hunks: list[DiffHunkModel] = []
    if snippet:
        if "\n@@ " in f"\n{snippet}":
            hunks = _hunks_from_git_diff(file, snippet)
        else:
            matched = _hunk_from_edit_snippet(file, snippet)
            hunks = [matched] if matched is not None else []
    elif len(file.hunks) == 1:
        hunks = list(file.hunks)
    if not hunks:
        return [StoryAnchor(file_path=file_path)]
    return [_hunk_anchor(file_path, h) for h in hunks]


def anchor_story_blocks(blocks: list[StoryBlock], files_by_path: dict[str, DiffFileModel]) -> None:
    """Set ``anchors`` on every reference block that names a file."""
    for block in blocks:
        if block.type != "reference" or not block.file:
            continue
        block.anchors = story_reference_anchors(block.file, block.snippet, files_by_path.get(block.file))
