import { describe, expect, it } from "vitest";
import { editorHunkRanges } from "./diffEditorLines";

describe("editorHunkRanges", () => {
  it("maps concatenated hunks to editor lines on both sides", () => {
    const ranges = editorHunkRanges({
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
    });
    expect(ranges).toEqual([
      { startLine: 1, endLine: 3, oldStartLine: 1, oldEndLine: 2 },
      { startLine: 4, endLine: 4, oldStartLine: 3, oldEndLine: 3 },
    ]);
  });
});
