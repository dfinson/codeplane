import type { DiffFileModel } from "../api/types";

export interface EditorHunkRange {
  /** 1-based first line of the hunk in the modified (new-side) editor model. */
  startLine: number;
  /** 1-based last line of the hunk in the modified editor model. */
  endLine: number;
  /** 1-based first line of the hunk in the original (old-side) editor model. */
  oldStartLine: number;
  /** 1-based last line of the hunk in the original editor model. */
  oldEndLine: number;
}

/**
 * DiffViewer renders a file as its hunks concatenated, so editor line numbers
 * start at 1 and do not match the file's real line numbers. This maps each
 * hunk to its line range in both editor models.
 */
export function editorHunkRanges(file: Pick<DiffFileModel, "hunks">): EditorHunkRange[] {
  const ranges: EditorHunkRange[] = [];
  let newOffset = 1;
  let oldOffset = 1;
  for (const h of file.hunks) {
    const lines = h.lines ?? [];
    const newCount = lines.filter((l) => l.type !== "deletion").length;
    const oldCount = lines.filter((l) => l.type !== "addition").length;
    ranges.push({
      startLine: newOffset,
      endLine: newOffset + Math.max(newCount - 1, 0),
      oldStartLine: oldOffset,
      oldEndLine: oldOffset + Math.max(oldCount - 1, 0),
    });
    newOffset += newCount;
    oldOffset += oldCount;
  }
  return ranges;
}
