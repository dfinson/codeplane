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
export function editorHunkRanges(file: { hunks: Pick<DiffFileModel["hunks"][number], "lines">[] }): EditorHunkRange[] {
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

export type DiffSide = "new" | "old";

/** Where a real file line sits in the concatenated editor model. */
export interface EditorLinePosition {
  hunkIndex: number;
  hunkKey: string | null;
  /** 1-based line in the editor model for `side`. */
  editorLine: number;
}

/** Where an editor-model line sits in the real file. */
export interface FileLinePosition {
  hunkIndex: number;
  hunkKey: string | null;
  /** 1-based line in the real file on `side`. */
  fileLine: number;
}

type HunkLike = Pick<DiffFileModel["hunks"][number], "oldStart" | "newStart" | "lines" | "hunkKey">;

function sideLines(h: HunkLike, side: DiffSide) {
  const skip = side === "new" ? "deletion" : "addition";
  return (h.lines ?? []).filter((l) => l.type !== skip);
}

/**
 * Map a real file line to its editor line. When `hunkKey` is given only that
 * hunk is searched. Returns null when the line is not shown in the diff.
 */
export function fileLineToEditorLine(
  file: { hunks: HunkLike[] },
  side: DiffSide,
  fileLine: number,
  hunkKey?: string | null,
): EditorLinePosition | null {
  let offset = 1;
  for (let hi = 0; hi < file.hunks.length; hi++) {
    const h = file.hunks[hi]!;
    const count = sideLines(h, side).length;
    const start = side === "new" ? h.newStart : h.oldStart;
    if ((hunkKey == null || h.hunkKey === hunkKey) && fileLine >= start && fileLine < start + count) {
      return { hunkIndex: hi, hunkKey: h.hunkKey ?? null, editorLine: offset + (fileLine - start) };
    }
    offset += count;
  }
  return null;
}

/** Map an editor line on `side` back to its real file line and hunk. */
export function editorLineToFileLine(
  file: { hunks: HunkLike[] },
  side: DiffSide,
  editorLine: number,
): FileLinePosition | null {
  let offset = 1;
  for (let hi = 0; hi < file.hunks.length; hi++) {
    const h = file.hunks[hi]!;
    const count = sideLines(h, side).length;
    if (editorLine >= offset && editorLine < offset + count) {
      const start = side === "new" ? h.newStart : h.oldStart;
      return { hunkIndex: hi, hunkKey: h.hunkKey ?? null, fileLine: start + (editorLine - offset) };
    }
    offset += count;
  }
  return null;
}

export interface AnchorReveal {
  /** Which editor of the diff to scroll. */
  editor: "modified" | "original";
  startLine: number;
  endLine: number;
}

/**
 * Where to scroll the diff editor for a story anchor. Exact lines when they are
 * shown, otherwise the anchored hunk's range. In the inline view only the
 * modified editor is visible, so old-side anchors fall back to the hunk there.
 * Returns null when nothing in the file matches.
 */
export function resolveAnchorReveal(
  file: { hunks: HunkLike[] },
  anchor: { hunkKey?: string | null; side: DiffSide; startLine?: number | null; endLine?: number | null },
  sideBySide: boolean,
): AnchorReveal | null {
  const ranges = editorHunkRanges(file);
  const useOriginal = anchor.side === "old" && sideBySide;
  const editor = useOriginal ? "original" : "modified";
  if (anchor.side === "new" || useOriginal) {
    const start = anchor.startLine != null ? fileLineToEditorLine(file, anchor.side, anchor.startLine, anchor.hunkKey) : null;
    if (start) {
      const end = anchor.endLine != null ? fileLineToEditorLine(file, anchor.side, anchor.endLine, start.hunkKey) : null;
      return { editor, startLine: start.editorLine, endLine: Math.max(end?.editorLine ?? start.editorLine, start.editorLine) };
    }
  }
  let hi = anchor.hunkKey ? file.hunks.findIndex((h) => h.hunkKey === anchor.hunkKey) : -1;
  if (hi < 0 && anchor.startLine != null) {
    hi = fileLineToEditorLine(file, anchor.side, anchor.startLine)?.hunkIndex ?? -1;
  }
  const r = ranges[hi];
  if (!r) return null;
  return useOriginal
    ? { editor, startLine: r.oldStartLine, endLine: r.oldEndLine }
    : { editor, startLine: r.startLine, endLine: r.endLine };
}
