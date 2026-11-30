/* eslint-disable @typescript-eslint/no-explicit-any */
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, waitFor, within, fireEvent } from "@testing-library/react";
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
  fetchReviewComments: vi.fn(),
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

import { createReviewComment, deleteReviewComment, fetchReviewComments, fetchStepDiff, updateReviewComment } from "../../api/client";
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

function comment(overrides: Record<string, unknown>) {
  return {
    id: "c1",
    jobId: "job-1",
    filePath: "src/a.ts",
    hunkKey: HUNK_KEY,
    side: "new",
    line: 11,
    endLine: null,
    body: "Why 3?",
    author: "operator",
    parentCommentId: null,
    resolved: false,
    resolvedAt: null,
    createdAt: "2026-01-01T00:00:00Z",
    updatedAt: "2026-01-01T00:00:00Z",
    outdated: false,
    ...overrides,
  };
}

async function openComments() {
  render(
    <MemoryRouter>
      <DiffViewer jobId="job-1" />
    </MemoryRouter>,
  );
  await waitFor(() => expect(fetchReviewComments).toHaveBeenCalledWith("job-1"));
  fireEvent.click(await screen.findByRole("button", { name: /^Comments \(/ }));
  return screen.findByTestId("review-comments-panel");
}

beforeEach(() => {
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  );
  vi.mocked(fetchReviewComments).mockReset().mockResolvedValue([]);
  vi.mocked(createReviewComment).mockReset().mockResolvedValue(comment({}) as any);
  vi.mocked(updateReviewComment).mockReset().mockResolvedValue(comment({}) as any);
  vi.mocked(deleteReviewComment).mockReset().mockResolvedValue(undefined as any);
  useStore.setState({ diffs: { "job-1": [diffFile] }, recipeCurrentRuns: { "job-1": null } } as any);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("DiffViewer review comments", () => {
  it("posts the anchor of the clicked line for a new root comment", async () => {
    await openComments();

    fireEvent.click(screen.getByRole("button", { name: "Comment on line 11" }));
    const box = screen.getByRole("textbox", { name: "Comment on line 11" });
    expect(box).toHaveFocus();
    fireEvent.change(box, { target: { value: "  Use a constant  " } });
    fireEvent.click(screen.getByRole("button", { name: "Comment" }));

    await waitFor(() =>
      expect(createReviewComment).toHaveBeenCalledWith("job-1", {
        filePath: "src/a.ts",
        hunkKey: HUNK_KEY,
        side: "new",
        line: 11,
        body: "Use a constant",
      }),
    );
    await waitFor(() => expect(fetchReviewComments).toHaveBeenCalledTimes(2));

    fireEvent.click(screen.getByRole("button", { name: "Comment on old line 11" }));
    fireEvent.change(screen.getByRole("textbox", { name: "Comment on old line 11" }), { target: { value: "Was fine" } });
    fireEvent.click(screen.getByRole("button", { name: "Comment" }));
    await waitFor(() =>
      expect(createReviewComment).toHaveBeenLastCalledWith("job-1", {
        filePath: "src/a.ts",
        hunkKey: HUNK_KEY,
        side: "old",
        line: 11,
        body: "Was fine",
      }),
    );
  });

  it("returns focus to the line trigger when the composer is cancelled", async () => {
    await openComments();
    const trigger = screen.getByRole("button", { name: "Comment on line 10" });
    fireEvent.click(trigger);
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
    await waitFor(() => expect(trigger).toHaveFocus());
  });

  it("shows a 409 from the server as an alert in the composer", async () => {
    vi.mocked(createReviewComment).mockRejectedValue(new Error("Anchor is no longer in the current diff"));
    await openComments();

    fireEvent.click(screen.getByRole("button", { name: "Comment on line 12" }));
    fireEvent.change(screen.getByRole("textbox", { name: "Comment on line 12" }), { target: { value: "Hi" } });
    fireEvent.click(screen.getByRole("button", { name: "Comment" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("Anchor is no longer in the current diff");
    expect(screen.getByRole("textbox", { name: "Comment on line 12" })).toHaveValue("Hi");
  });

  it("renders a thread inline and replies with only parentCommentId and body", async () => {
    vi.mocked(fetchReviewComments).mockResolvedValue([
      comment({}),
      comment({ id: "r1", parentCommentId: "c1", body: "Because\nreasons", hunkKey: null, line: null }),
    ] as any);
    await openComments();

    const thread = await screen.findByRole("region", { name: "Review thread on new line 11" });
    expect(within(thread).getByText("Why 3?")).toBeInTheDocument();
    expect(within(thread).getByTestId("review-comment-r1")).toHaveTextContent("Because reasons");
    expect(screen.getByRole("button", { name: "Comments (2)" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByLabelText("2 comments")).toBeInTheDocument();

    fireEvent.click(within(thread).getByRole("button", { name: "Reply" }));
    fireEvent.change(within(thread).getByRole("textbox", { name: "Reply to thread" }), { target: { value: "Agreed" } });
    fireEvent.click(within(thread).getByRole("button", { name: "Reply" }));

    await waitFor(() => expect(createReviewComment).toHaveBeenCalledWith("job-1", { parentCommentId: "c1", body: "Agreed" }));
  });

  it("resolves and unresolves a root thread", async () => {
    vi.mocked(fetchReviewComments).mockResolvedValue([comment({})] as any);
    await openComments();

    const thread = await screen.findByRole("region", { name: "Review thread on new line 11" });
    vi.mocked(fetchReviewComments).mockResolvedValue([comment({ resolved: true, resolvedAt: "2026-01-02T00:00:00Z" })] as any);
    fireEvent.click(within(thread).getByRole("button", { name: "Resolve" }));
    await waitFor(() => expect(updateReviewComment).toHaveBeenCalledWith("job-1", "c1", { resolved: true }));

    const summary = await within(thread).findByRole("button", { name: /Resolved/ });
    expect(summary).toHaveAttribute("aria-expanded", "false");
    expect(within(thread).queryByRole("button", { name: "Unresolve" })).not.toBeInTheDocument();

    fireEvent.click(summary);
    vi.mocked(fetchReviewComments).mockResolvedValue([comment({})] as any);
    fireEvent.click(within(thread).getByRole("button", { name: "Unresolve" }));
    await waitFor(() => expect(updateReviewComment).toHaveBeenLastCalledWith("job-1", "c1", { resolved: false }));
    expect(await within(thread).findByRole("button", { name: "Resolve" })).toBeInTheDocument();
  });

  it("deletes a comment only after confirmation", async () => {
    vi.mocked(fetchReviewComments).mockResolvedValue([comment({})] as any);
    await openComments();

    const thread = await screen.findByRole("region", { name: "Review thread on new line 11" });
    fireEvent.click(within(thread).getByRole("button", { name: "Delete comment" }));
    expect(deleteReviewComment).not.toHaveBeenCalled();
    expect(within(thread).getByText("Delete this comment and its replies?")).toBeInTheDocument();

    vi.mocked(fetchReviewComments).mockResolvedValue([]);
    fireEvent.click(within(thread).getByRole("button", { name: "Confirm delete" }));
    await waitFor(() => expect(deleteReviewComment).toHaveBeenCalledWith("job-1", "c1"));
    await waitFor(() => expect(screen.queryByRole("region", { name: /Review thread/ })).not.toBeInTheDocument());
  });

  it("lists outdated and unmatched comments in the outdated section", async () => {
    vi.mocked(fetchReviewComments).mockResolvedValue([
      comment({ id: "o1", outdated: true, body: "Stale note" }),
      comment({ id: "o2", hunkKey: "ffffffffffffffff", line: 40, body: "Gone hunk" }),
      comment({ id: "live", line: 12, body: "Still here" }),
    ] as any);
    await openComments();

    const section = await screen.findByRole("region", { name: "Outdated comments" });
    expect(within(section).getByText("Stale note")).toBeInTheDocument();
    expect(within(section).getByText("Gone hunk")).toBeInTheDocument();
    expect(within(section).getAllByText("Outdated")).toHaveLength(2);
    expect(within(section).queryByText("Still here")).not.toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Review thread on new line 12" })).toHaveTextContent("Still here");
  });

  it("disables commenting while a step-scoped diff is shown", async () => {
    vi.mocked(fetchStepDiff).mockResolvedValue({ changedFiles: [diffFile], fileMotivations: {}, hunkMotivations: {} } as any);
    render(
      <MemoryRouter>
        <DiffViewer jobId="job-1" stepFilter={{ filePaths: ["src/a.ts"], label: "Step 1", turnId: "turn-1" }} />
      </MemoryRouter>,
    );
    await waitFor(() => expect(fetchStepDiff).toHaveBeenCalledWith("job-1", "turn-1"));
    const toggle = await screen.findByRole("button", { name: /^Comments \(/ });
    await waitFor(() => expect(toggle).toBeDisabled());
    expect(toggle).toHaveAttribute("title", "Show all changes to view and add review comments");
    expect(screen.queryByTestId("review-comments-panel")).toBeNull();
  });
});
