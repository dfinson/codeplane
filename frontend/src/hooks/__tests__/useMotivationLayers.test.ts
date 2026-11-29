import { renderHook } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { DiffFileModel, HunkMotivation } from "../../api/types";
import { useMotivationLayers } from "../useMotivationLayers";

vi.mock("../../api/client", () => ({ fetchJobMotivations: vi.fn(() => new Promise(() => {})) }));

function hunk(newStart: number, key: string, adds: number) {
  return {
    oldStart: newStart,
    oldLines: 1,
    newStart,
    newLines: 1 + adds,
    hunkKey: key,
    lines: [
      { type: "context" as const, content: "ctx" },
      ...Array.from({ length: adds }, (_, i) => ({ type: "addition" as const, content: `add ${i}` })),
    ],
  };
}

function fakeEditor() {
  const zones: { afterLineNumber: number; text: string }[] = [];
  const editor = {
    getModifiedEditor: () => ({
      changeViewZones: (cb: (a: { removeZone(id: string): void; addZone(z: { afterLineNumber: number; domNode: HTMLElement }): string }) => void) =>
        cb({
          removeZone: () => {},
          addZone: (z) => {
            zones.push({ afterLineNumber: z.afterLineNumber, text: z.domNode.textContent ?? "" });
            return String(zones.length);
          },
        }),
    }),
  };
  return { ref: { current: editor }, zones };
}

function mot(filePath: string, hunkKey: string, why: string): HunkMotivation {
  return { editKey: `${filePath}#${hunkKey}`, title: "T", why, filePath, hunkKey } as HunkMotivation;
}

describe("useMotivationLayers", () => {
  const file: DiffFileModel = {
    path: "src/app.ts",
    status: "modified",
    additions: 3,
    deletions: 0,
    truncated: false,
    hunks: [hunk(10, "aaaa", 1), hunk(200, "bbbb", 2)],
  } as DiffFileModel;

  it("places each hunk motivation, keyed filePath#hunkKey, after that hunk's editor lines", () => {
    const { ref, zones } = fakeEditor();
    renderHook(() =>
      useMotivationLayers({
        jobId: "j1",
        file,
        enabled: true,
        editorRef: ref,
        editorReady: true,
        stepFileMotivations: {},
        stepHunkMotivations: {
          "src/app.ts#bbbb": mot("src/app.ts", "bbbb", "second hunk reason"),
          "other.ts#aaaa": mot("other.ts", "aaaa", "wrong file"),
        },
      }),
    );
    // Hunk 1 occupies editor lines 1-2; hunk 2 occupies 3-5. File line 202 would be off the model.
    expect(zones).toEqual([{ afterLineNumber: 5, text: expect.stringContaining("second hunk reason") }]);
  });

  it("places the file motivation after the last editor line", () => {
    const { ref, zones } = fakeEditor();
    renderHook(() =>
      useMotivationLayers({
        jobId: "j1",
        file,
        enabled: true,
        editorRef: ref,
        editorReady: true,
        stepFileMotivations: { "src/app.ts": { title: "F", why: "file reason", unmatchedEdits: [] } },
        stepHunkMotivations: {},
      }),
    );
    expect(zones).toEqual([{ afterLineNumber: 5, text: expect.stringContaining("file reason") }]);
  });
});
