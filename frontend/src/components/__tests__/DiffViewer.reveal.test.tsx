/* eslint-disable @typescript-eslint/no-explicit-any */
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, waitFor, fireEvent } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { useEffect } from "react";
import { useStore } from "../../store";

interface FakeEditor {
  disposed: boolean;
  reveals: [number, number][];
}

const mounted = vi.hoisted(() => [] as FakeEditor[]);

vi.mock("../../monacoSetup", () => ({}));
vi.mock("@monaco-editor/react", () => ({
  DiffEditor: ({ onMount }: { onMount: (editor: any, monaco: any) => void }) => {
    useEffect(() => {
      const state: FakeEditor = { disposed: false, reveals: [] };
      mounted.push(state);
      const side = {
        onMouseDown: () => {},
        deltaDecorations: (_old: string[], next: unknown[]) => next.map((_, i) => `d${i}`),
        revealLinesInCenter: (start: number, end: number) => {
          if (!state.disposed) state.reveals.push([start, end]);
        },
      };
      onMount(
        { getModifiedEditor: () => side, getOriginalEditor: () => side },
        { Range: class {}, editor: { MouseTargetType: { GUTTER_GLYPH_MARGIN: 2 } } },
      );
      return () => {
        state.disposed = true;
      };
      // Monaco calls onMount once per editor mount, regardless of prop identity.
      // eslint-disable-next-line react-hooks/exhaustive-deps
    }, []);
    return <div data-testid="diff-editor" />;
  },
}));
vi.mock("../../hooks/useMotivationLayers", () => ({ useMotivationLayers: () => {} }));
vi.mock("../../hooks/useLayeredDiffStyles", () => ({ useLayeredDiffStyles: () => {} }));
vi.mock("../../hooks/useIsMobile", () => ({ useIsMobile: () => false }));
vi.mock("../../api/client", () => ({
  sendOperatorMessage: vi.fn(),
  resumeJob: vi.fn(),
  continueJob: vi.fn(),
  fetchStepDiff: vi.fn(),
  fetchJobTelemetry: vi.fn().mockResolvedValue({}),
  fetchDiffFile: vi.fn(),
  fetchReviewComments: vi.fn().mockResolvedValue([]),
  createReviewComment: vi.fn(),
  updateReviewComment: vi.fn(),
  deleteReviewComment: vi.fn(),
}));
vi.mock("sonner", () => ({ toast: { info: vi.fn(), error: vi.fn(), success: vi.fn() } }));
vi.mock("@tanstack/react-virtual", () => ({
  useVirtualizer: ({ count }: { count: number }) => ({
    getVirtualItems: () => Array.from({ length: count }, (_, i) => ({ index: i, key: i, start: 0 })),
    getTotalSize: () => 0,
    measureElement: () => {},
  }),
}));

import DiffViewer from "../DiffViewer";

const HUNK_KEY = "abcd1234abcd1234";
const diffFile = {
  path: "src/a.ts",
  status: "modified",
  additions: 1,
  deletions: 1,
  hunks: [
    {
      oldStart: 10,
      oldLines: 3,
      newStart: 10,
      newLines: 3,
      hunkKey: HUNK_KEY,
      lines: [
        { type: "context", content: "const a = 1;" },
        { type: "deletion", content: "const b = 2;" },
        { type: "addition", content: "const b = 3;" },
        { type: "context", content: "const c = 4;" },
      ],
    },
  ],
};
const anchor = { filePath: "src/a.ts", hunkKey: HUNK_KEY, side: "new" as const, startLine: 11, endLine: 12 };

function viewer(focusFile?: React.ComponentProps<typeof DiffViewer>["focusFile"]) {
  return (
    <MemoryRouter>
      <DiffViewer jobId="job-1" focusFile={focusFile} />
    </MemoryRouter>
  );
}

beforeEach(() => {
  mounted.length = 0;
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  );
  useStore.setState({ diffs: { "job-1": [diffFile] }, recipeCurrentRuns: { "job-1": null } } as any);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("DiffViewer story anchor reveal", () => {
  it("closes the comments panel and reveals the anchor in the remounted editor", async () => {
    const { rerender } = render(viewer());
    await waitFor(() => expect(mounted).toHaveLength(1));

    fireEvent.click(screen.getByRole("button", { name: /^Comments \(/ }));
    await screen.findByTestId("review-comments-panel");
    expect(mounted[0]!.disposed).toBe(true);

    rerender(viewer({ path: "src/a.ts", nonce: 1, anchor }));

    await waitFor(() => expect(screen.queryByTestId("review-comments-panel")).not.toBeInTheDocument());
    await waitFor(() => expect(mounted).toHaveLength(2));
    await waitFor(() => expect(mounted[1]!.reveals).toContainEqual([2, 3]));
    expect(mounted[0]!.reveals).toEqual([]);
  });
});
