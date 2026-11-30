import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent } from "@testing-library/react";

const diffViewerProps = vi.fn();
const ANCHOR = { filePath: "src/c.ts", hunkKey: "abc", side: "new", startLine: 3, endLine: 4 };

vi.mock("../DiffViewer", () => ({
  default: (props: { jobId: string; focusFile?: { path: string; nonce: number } | null; onFocusHandled?: () => void }) => {
    diffViewerProps(props);
    return (
      <div data-testid="diff-viewer">
        <span data-testid="focus">{props.focusFile ? `${props.focusFile.path}#${props.focusFile.nonce}` : "none"}</span>
        <button onClick={() => props.onFocusHandled?.()}>handled</button>
      </div>
    );
  },
}));
vi.mock("../review/StorySubView", () => ({
  StorySubView: ({ onOpenFile }: { onOpenFile?: (path: string, anchor?: unknown) => void }) => (
    <>
      <button onClick={() => onOpenFile?.("src/b.ts")}>open src/b.ts</button>
      <button onClick={() => onOpenFile?.("src/c.ts", ANCHOR)}>open src/c.ts anchored</button>
    </>
  ),
}));
vi.mock("../RecipeReviewPanel", () => ({ RecipeReviewPanel: () => null }));

import { ReviewDashboard } from "../ReviewDashboard";

beforeEach(() => diffViewerProps.mockClear());

describe("ReviewDashboard story to diff focus", () => {
  it("opens Changes on the clicked file once, and only for the same job", async () => {
    const { rerender } = render(<ReviewDashboard jobId="job-1" hasChanges />);

    fireEvent.click(screen.getByRole("button", { name: "Story" }));
    fireEvent.click(screen.getByRole("button", { name: "open src/b.ts" }));

    expect(await screen.findByTestId("focus")).toHaveTextContent("src/b.ts#1");

    // DiffViewer reports it handled the request, so returning to Changes does not re-apply it.
    fireEvent.click(screen.getByRole("button", { name: "handled" }));
    fireEvent.click(screen.getByRole("button", { name: "Story" }));
    fireEvent.click(screen.getByRole("button", { name: "Changes" }));
    expect(await screen.findByTestId("focus")).toHaveTextContent("none");

    // A pending request never carries over to another job.
    fireEvent.click(screen.getByRole("button", { name: "Story" }));
    fireEvent.click(screen.getByRole("button", { name: "open src/b.ts" }));
    expect(await screen.findByTestId("focus")).toHaveTextContent("src/b.ts#2");
    rerender(<ReviewDashboard jobId="job-2" hasChanges />);
    expect(await screen.findByTestId("focus")).toHaveTextContent("none");
    expect(diffViewerProps).toHaveBeenLastCalledWith(expect.objectContaining({ jobId: "job-2", focusFile: null }));
  });

  it("passes a story reference's anchor through to the diff", async () => {
    render(<ReviewDashboard jobId="job-1" hasChanges />);
    fireEvent.click(screen.getByRole("button", { name: "Story" }));
    fireEvent.click(screen.getByRole("button", { name: "open src/c.ts anchored" }));
    expect(await screen.findByTestId("focus")).toHaveTextContent("src/c.ts#1");
    expect(diffViewerProps).toHaveBeenLastCalledWith(expect.objectContaining({
      focusFile: expect.objectContaining({ path: "src/c.ts", anchor: ANCHOR }),
    }));
  });
});
