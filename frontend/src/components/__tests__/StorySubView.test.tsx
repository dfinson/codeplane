import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { StoryResponse } from "../../api/types";
import { useStore } from "../../store";

vi.mock("../../api/client", () => ({ fetchJobStory: vi.fn(), fetchJobStoryVersions: vi.fn() }));

import { fetchJobStory, fetchJobStoryVersions } from "../../api/client";
import { StorySubView } from "../review/StorySubView";

const story: StoryResponse = {
  jobId: "job-1",
  cached: true,
  beatCount: 0,
  hasDecisions: false,
  hasBacktracks: false,
  blocks: [
    { type: "heading", text: "Overview", level: 2 },
    { type: "reference", file: "src/app.ts", snippet: "+const a = 1;", action: "modified" },
    { type: "heading", text: "Context", level: 2 },
    { type: "reference", file: "src/read.ts", snippet: " const b = 2;", action: "read" },
  ],
};

let observerCallbacks: IntersectionObserverCallback[] = [];

beforeEach(() => {
  observerCallbacks = [];
  vi.stubGlobal("IntersectionObserver", class {
    constructor(cb: IntersectionObserverCallback) { observerCallbacks.push(cb); }
    observe() {}
    disconnect() {}
    unobserve() {}
  });
  vi.mocked(fetchJobStory).mockReset();
  vi.mocked(fetchJobStoryVersions).mockReset();
  useStore.setState({ stories: { "job-1": story } });
});

describe("StorySubView", () => {
  it("opens modified files in Changes and leaves read-only files as plain text", () => {
    const onOpenFile = vi.fn();
    render(<StorySubView jobId="job-1" onOpenFile={onOpenFile} />);

    const links = screen.getAllByRole("button", { name: "src/app.ts" });
    expect(links).toHaveLength(2);
    for (const link of links) fireEvent.click(link);
    expect(onOpenFile).toHaveBeenCalledTimes(2);
    expect(onOpenFile).toHaveBeenCalledWith("src/app.ts", undefined);
    expect(screen.queryByRole("button", { name: "src/read.ts" })).not.toBeInTheDocument();
    expect(screen.getAllByText("src/read.ts").length).toBeGreaterThan(0);
  });

  it("reveals a reference's anchored lines and marks files missing from the diff", () => {
    const anchor = { filePath: "src/app.ts", hunkKey: "abc123", side: "new" as const, startLine: 12, endLine: 18 };
    useStore.setState({
      stories: {
        "job-1": {
          ...story,
          blocks: [
            { type: "reference", file: "src/app.ts", snippet: "+const a = 1;", action: "modified", anchors: [anchor] },
            { type: "reference", file: "src/gone.ts", snippet: "+x", action: "modified", anchors: [] },
          ],
        },
      },
    });
    const onOpenFile = vi.fn();
    render(<StorySubView jobId="job-1" onOpenFile={onOpenFile} />);

    const links = screen.getAllByRole("button", { name: "src/app.ts" });
    expect(links[0]).toHaveAttribute("title", "Open src/app.ts at L12-18 in Changes");
    for (const link of links) fireEvent.click(link);
    expect(onOpenFile).toHaveBeenCalledTimes(2);
    expect(onOpenFile).toHaveBeenNthCalledWith(1, "src/app.ts", anchor);
    expect(onOpenFile).toHaveBeenNthCalledWith(2, "src/app.ts", anchor);
    expect(screen.getByText("L12-18")).toBeInTheDocument();

    expect(screen.queryByRole("button", { name: "src/gone.ts" })).not.toBeInTheDocument();
    expect(screen.getByText("not in current diff")).toBeInTheDocument();
  });

  it("renders file names without links when the job has no diff", () => {
    render(<StorySubView jobId="job-1" />);
    expect(screen.queryByRole("button", { name: "src/app.ts" })).not.toBeInTheDocument();
  });

  it("keeps one heading observer while the active section changes", () => {
    render(<StorySubView jobId="job-1" />);
    expect(observerCallbacks).toHaveLength(1);
    const target = document.createElement("div");
    target.id = "story-heading-2";
    act(() => {
      observerCallbacks[0]!([{ isIntersecting: true, target } as unknown as IntersectionObserverEntry], {} as IntersectionObserver);
    });
    expect(observerCallbacks).toHaveLength(1);
  });

  it("hides the version picker when only one version exists", () => {
    useStore.setState({ stories: { "job-1": { ...story, version: 1, versionCount: 1 } } });
    render(<StorySubView jobId="job-1" />);
    expect(screen.queryByLabelText("Story version")).not.toBeInTheDocument();
    expect(fetchJobStoryVersions).not.toHaveBeenCalled();
  });

  it("shows an older version and returns to the latest", async () => {
    vi.mocked(fetchJobStoryVersions).mockResolvedValue([
      { version: 2, createdAt: "2026-05-02T10:00:00Z", model: "gpt-5" },
      { version: 1, createdAt: "2026-05-01T10:00:00Z", model: null },
    ]);
    vi.mocked(fetchJobStory).mockResolvedValue({
      ...story,
      version: 1,
      versionCount: 2,
      blocks: [{ type: "heading", text: "Earlier draft", level: 2 }],
    });
    useStore.setState({ stories: { "job-1": { ...story, version: 2, versionCount: 2 } } });
    render(<StorySubView jobId="job-1" />);

    const picker = await screen.findByLabelText("Story version");
    await screen.findByRole("option", { name: /^v1/ });
    expect(screen.getByText("of 2")).toBeInTheDocument();

    fireEvent.change(picker, { target: { value: "1" } });
    expect(await screen.findByText("Earlier draft")).toBeInTheDocument();
    expect(fetchJobStory).toHaveBeenCalledWith("job-1", { version: 1 });
    expect(screen.queryByText("Overview")).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Show latest" }));
    await waitFor(() => expect(screen.queryByText("Earlier draft")).not.toBeInTheDocument());
    expect(screen.getAllByText("Overview").length).toBeGreaterThan(0);
    expect(screen.queryByRole("button", { name: "Show latest" })).not.toBeInTheDocument();
  });

  it("keeps the story visible when an older version fails to load", async () => {
    vi.mocked(fetchJobStoryVersions).mockResolvedValue([
      { version: 2, createdAt: "2026-05-02T10:00:00Z", model: null },
      { version: 1, createdAt: "2026-05-01T10:00:00Z", model: null },
    ]);
    vi.mocked(fetchJobStory).mockRejectedValue(new Error("Version 1 not found"));
    useStore.setState({ stories: { "job-1": { ...story, version: 2, versionCount: 2 } } });
    render(<StorySubView jobId="job-1" />);

    const picker = await screen.findByLabelText("Story version");
    await screen.findByRole("option", { name: /^v1/ });
    fireEvent.change(picker, { target: { value: "1" } });

    expect(await screen.findByRole("alert")).toHaveTextContent("Couldn't load that version: Version 1 not found");
    expect(screen.getAllByText("Overview").length).toBeGreaterThan(0);

    fireEvent.click(screen.getByRole("button", { name: "Show latest" }));
    await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
    expect(screen.getAllByText("Overview").length).toBeGreaterThan(0);
  });
});
