"""Anchor edit motivations to diff hunks by (file path, hunk key)."""

from __future__ import annotations

import contextlib
import json
from typing import TYPE_CHECKING, Any

from backend.models.api_schemas import FileMotivation, HunkMotivation

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from backend.models.api_schemas import DiffFileModel, DiffHunkModel

_MATCH_THRESHOLD = 0.5


def hunk_anchor_key(file_path: str, hunk_key: str) -> str:
    """Key used in ``hunkMotivations`` maps: ``<filePath>#<hunkKey>``."""
    return f"{file_path}#{hunk_key}"


def _first_str(args: dict[str, Any], *names: str) -> str:
    for name in names:
        value = args.get(name)
        if value:
            return str(value)
    return ""


def _significant_lines(text: str) -> list[str]:
    return [ln.strip() for ln in text.splitlines() if ln.strip()]


def match_edit_hunk(file: DiffFileModel, tool_args: dict[str, Any]) -> DiffHunkModel | None:
    """Pick the hunk of ``file`` that an edit tool call produced.

    Scores each hunk by how many of the edit's removed lines appear as
    deletions and added lines appear as additions. A file with one hunk
    matches it directly.
    """
    if not file.hunks:
        return None
    old_lines = _significant_lines(_first_str(tool_args, "old_str", "oldString", "old_string"))
    new_lines = _significant_lines(
        _first_str(tool_args, "new_str", "newString", "new_string", "new_text", "newText", "file_text", "content")
    )
    total = len(old_lines) + len(new_lines)
    if total and len(file.hunks) > 1:
        best: DiffHunkModel | None = None
        best_ratio = 0.0
        for hunk in file.hunks:
            deleted = {ln.content.strip() for ln in hunk.lines if ln.type == "deletion"}
            added = {ln.content.strip() for ln in hunk.lines if ln.type == "addition"}
            hits = sum(1 for ln in old_lines if ln in deleted) + sum(1 for ln in new_lines if ln in added)
            ratio = hits / total
            if ratio > best_ratio:
                best, best_ratio = hunk, ratio
        if best is not None and best_ratio >= _MATCH_THRESHOLD:
            return best
        return None
    return file.hunks[0] if len(file.hunks) == 1 else None


def set_file_motivation(file_motivations: dict[str, FileMotivation], path: str, title: str, why: str) -> None:
    """Set a file's motivation without discarding edits already anchored to it."""
    existing = file_motivations.get(path)
    if existing is None:
        file_motivations[path] = FileMotivation(title=title, why=why)
    else:
        existing.title, existing.why = title, why


def _split_summary(summary: str) -> tuple[str, str]:
    parts = summary.strip().split("\n", 1)
    title = parts[0].strip()
    why = parts[1].strip() if len(parts) > 1 else summary.strip()
    return title, why


def _parse_json(raw: Any) -> Any:
    if isinstance(raw, str):
        with contextlib.suppress(json.JSONDecodeError, TypeError):
            return json.loads(raw)
        return None
    return raw


def anchor_span_edits(
    span: Mapping[str, Any],
    file_path: str,
    file: DiffFileModel | None,
    file_motivations: dict[str, FileMotivation],
    hunk_motivations: dict[str, HunkMotivation],
) -> None:
    """Attach a span's edit motivations to the matching hunk of ``file``.

    Edits that match no current hunk are kept on the file motivation as
    ``unmatched_edits`` so they are never silently dropped.
    """
    edits = _parse_json(span.get("edit_motivations"))
    if not isinstance(edits, list) or not edits:
        return
    tool_args = _parse_json(span.get("tool_args_json"))
    if not isinstance(tool_args, dict):
        tool_args = {}
    hunk = match_edit_hunk(file, tool_args) if file is not None else None

    for edit in edits:
        if not isinstance(edit, dict):
            continue
        title, why = _split_summary(str(edit.get("summary", "")))
        if not why:
            continue
        edit_key = str(edit.get("edit_key", ""))
        if hunk is not None:
            hunk_motivations[hunk_anchor_key(file_path, hunk.hunk_key)] = HunkMotivation(
                edit_key=edit_key,
                title=title,
                why=why,
                file_path=file_path,
                hunk_key=hunk.hunk_key,
            )
        else:
            file_mot = file_motivations.setdefault(file_path, FileMotivation(title="", why=""))
            file_mot.unmatched_edits.append(
                HunkMotivation(edit_key=edit_key, title=title, why=why, file_path=file_path),
            )


def _relative_target(target: str, prefixes: tuple[str | None, ...]) -> str:
    # Telemetry may store absolute paths; spans created before the worktree
    # existed hold repo-absolute paths, so try each prefix.
    for prefix in prefixes:
        if not prefix:
            continue
        root = (prefix + "/").replace("//", "/")
        if target.startswith(root):
            return target[len(root) :]
    return target


def build_job_motivations(
    spans: Sequence[Mapping[str, Any]],
    files_by_path: dict[str, DiffFileModel],
    *,
    path_prefixes: tuple[str | None, ...] = (),
) -> tuple[dict[str, FileMotivation], dict[str, HunkMotivation]]:
    """Build file and hunk motivations for a job from its motivated spans."""
    file_motivations: dict[str, FileMotivation] = {}
    hunk_motivations: dict[str, HunkMotivation] = {}
    for span in spans:
        target = span.get("tool_target") or ""
        summary = span.get("motivation_summary") or ""
        if not target or not summary:
            continue
        rel = _relative_target(target, path_prefixes)
        # Job-level summaries are "Title: rest" or a bare explanation.
        head, sep, rest = summary.partition(": ")
        title, why = (head, rest) if sep and len(head) < 80 else ("", summary)
        set_file_motivation(file_motivations, rel, title, why)
        anchor_span_edits(span, rel, files_by_path.get(rel), file_motivations, hunk_motivations)
    return file_motivations, hunk_motivations
