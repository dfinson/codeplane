import { act, fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { StoryResponse } from "../../api/types";
import { useStore } from "../../store";

vi.mock("../../api/client", () => ({ fetchJobStory: vi.fn() }));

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
    expect(onOpenFile).toHaveBeenCalledWith("src/app.ts");
    expect(screen.queryByRole("button", { name: "src/read.ts" })).not.toBeInTheDocument();
    expect(screen.getAllByText("src/read.ts").length).toBeGreaterThan(0);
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
});
