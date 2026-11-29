import { describe, expect, it } from "vitest";
import type { DiffFileModel } from "../api/types";
import { editorHunkRanges, editorLineToFileLine, fileLineToEditorLine, resolveAnchorReveal } from "./diffEditorLines";

const FILE: Pick<DiffFileModel, "hunks"> = {
  hunks: [
    {
      oldStart: 40, oldLines: 2, newStart: 40, newLines: 3, hunkKey: "a",
      lines: [
        { type: "context", content: "c" },
        { type: "deletion", content: "d" },
        { type: "addition", content: "a1" },
        { type: "addition", content: "a2" },
      ],
    },
    {
      oldStart: 90, oldLines: 1, newStart: 91, newLines: 0, hunkKey: "b",
      lines: [{ type: "deletion", content: "gone" }],
    },
  ],
};

describe("fileLineToEditorLine / editorLineToFileLine", () => {
  it("round-trips file lines through the concatenated editor model", () => {
    expect(fileLineToEditorLine(FILE, "new", 42)).toEqual({ hunkIndex: 0, hunkKey: "a", editorLine: 3 });
    expect(fileLineToEditorLine(FILE, "old", 90)).toEqual({ hunkIndex: 1, hunkKey: "b", editorLine: 3 });
    expect(editorLineToFileLine(FILE, "new", 3)).toEqual({ hunkIndex: 0, hunkKey: "a", fileLine: 42 });
    expect(editorLineToFileLine(FILE, "old", 3)).toEqual({ hunkIndex: 1, hunkKey: "b", fileLine: 90 });
  });

  it("returns null for lines outside the diff or outside the named hunk", () => {
    expect(fileLineToEditorLine(FILE, "new", 10)).toBeNull();
    expect(fileLineToEditorLine(FILE, "new", 41, "b")).toBeNull();
    expect(editorLineToFileLine(FILE, "new", 4)).toBeNull();
  });
});

describe("editorHunkRanges", () => {
  it("maps concatenated hunks to editor lines on both sides", () => {
    const ranges = editorHunkRanges(FILE);
    expect(ranges).toEqual([
      { startLine: 1, endLine: 3, oldStartLine: 1, oldEndLine: 2 },
      { startLine: 4, endLine: 4, oldStartLine: 3, oldEndLine: 3 },
    ]);
  });
});

describe("resolveAnchorReveal", () => {
  it("reveals exact new-side lines in the modified editor", () => {
    expect(resolveAnchorReveal(FILE, { hunkKey: "a", side: "new", startLine: 41, endLine: 42 }, true))
      .toEqual({ editor: "modified", startLine: 2, endLine: 3 });
  });

  it("reveals old-side lines in the original editor when side by side", () => {
    expect(resolveAnchorReveal(FILE, { hunkKey: "b", side: "old", startLine: 90, endLine: 90 }, true))
      .toEqual({ editor: "original", startLine: 3, endLine: 3 });
  });

  it("falls back to the hunk's modified range for old-side anchors in the inline view", () => {
    expect(resolveAnchorReveal(FILE, { hunkKey: "b", side: "old", startLine: 90, endLine: 90 }, false))
      .toEqual({ editor: "modified", startLine: 4, endLine: 4 });
  });

  it("reveals the whole hunk when the lines are not shown", () => {
    expect(resolveAnchorReveal(FILE, { hunkKey: "a", side: "new", startLine: 5, endLine: 6 }, true))
      .toEqual({ editor: "modified", startLine: 1, endLine: 3 });
  });

  it("returns null when nothing in the file matches", () => {
    expect(resolveAnchorReveal(FILE, { hunkKey: "zzz", side: "new", startLine: 500, endLine: 501 }, true)).toBeNull();
    expect(resolveAnchorReveal(FILE, { hunkKey: null, side: "new", startLine: null, endLine: null }, true)).toBeNull();
  });
});
