/* eslint-disable @typescript-eslint/no-explicit-any */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { useStore } from "../../store";

vi.mock("../../monacoSetup", () => ({}));
vi.mock("@monaco-editor/react", () => ({ DiffEditor: () => <div data-testid="diff-editor" /> }));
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
vi.mock("../DiffViewerFileList", () => ({
  DiffViewerFileList: ({ diffs, selectedIdx }: { diffs: { path: string }[]; selectedIdx: number }) => (
    <ul>
      {diffs.map((d, i) => (
        <li key={d.path} data-testid="diff-file" aria-selected={i === selectedIdx}>{d.path}</li>
      ))}
    </ul>
  ),
}));

import { toast } from "sonner";
import DiffViewer from "../DiffViewer";

const file = (path: string) => ({ path, status: "modified", additions: 1, deletions: 0, hunks: [] });

function selectedPath(): string | null {
  return screen.getAllByTestId("diff-file").find((li) => li.getAttribute("aria-selected") === "true")?.textContent ?? null;
}

function renderViewer(props: Partial<React.ComponentProps<typeof DiffViewer>>) {
  return render(
    <MemoryRouter>
      <DiffViewer jobId="job-1" {...props} />
    </MemoryRouter>,
  );
}

beforeEach(() => {
  vi.mocked(toast.info).mockReset();
  useStore.setState({
    diffs: { "job-1": [file("src/a.ts"), file("pkg/one/index.ts"), file("pkg/two/index.ts"), file("src/b.ts")] },
    recipeCurrentRuns: { "job-1": null },
  } as any);
});

describe("DiffViewer focus requests", () => {
  it("selects the requested file and reports the request handled", async () => {
    const onFocusHandled = vi.fn();
    renderViewer({ focusFile: { path: "/repo/src/b.ts", nonce: 1 }, onFocusHandled });

    await waitFor(() => expect(selectedPath()).toBe("src/b.ts"));
    expect(onFocusHandled).toHaveBeenCalledTimes(1);
  });

  it("widens a step filter that hides the requested file", async () => {
    const onFocusHandled = vi.fn();
    renderViewer({
      stepFilter: { filePaths: ["src/a.ts"], label: "Edited a.ts" },
      focusFile: { path: "src/b.ts", nonce: 1 },
      onFocusHandled,
    });

    await waitFor(() => expect(selectedPath()).toBe("src/b.ts"));
    expect(screen.getAllByTestId("diff-file")).toHaveLength(4);
    expect(onFocusHandled).toHaveBeenCalledTimes(1);
  });

  it("tells the user when the file is not in the diff", async () => {
    const onFocusHandled = vi.fn();
    renderViewer({ focusFile: { path: "src/missing.ts", nonce: 1 }, onFocusHandled });

    await waitFor(() => expect(toast.info).toHaveBeenCalledWith("src/missing.ts is not in the current diff"));
    expect(selectedPath()).toBe("src/a.ts");
    expect(onFocusHandled).toHaveBeenCalledTimes(1);
  });

  it("does not guess when the path matches several files", async () => {
    const onFocusHandled = vi.fn();
    renderViewer({ focusFile: { path: "index.ts", nonce: 1 }, onFocusHandled });

    await waitFor(() => expect(toast.info).toHaveBeenCalledWith("index.ts matches several files in the diff"));
    expect(selectedPath()).toBe("src/a.ts");
    expect(onFocusHandled).toHaveBeenCalledTimes(1);
  });
});
