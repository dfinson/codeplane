import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";

const fetchJob = vi.fn(() => Promise.reject(new Error("unexpected fetchJob")));

vi.mock("../../api/client", () => ({
  fetchJob: (...args: unknown[]) => fetchJob(...(args as [])),
  fetchJobSnapshot: vi.fn(() => Promise.reject(new Error("not needed"))),
  fetchSharedSnapshot: vi.fn(() =>
    Promise.resolve({
      job: {
        id: "job-1",
        repo: "/repos/test",
        prompt: "Fix the bug",
        title: "Shared job",
        state: "running",
        sessionCount: 1,
        baseRef: "main",
        worktreePath: "/repos/test",
        branch: "fix/bug",
        createdAt: "2025-01-01T00:00:00Z",
        updatedAt: "2025-01-01T00:00:00Z",
        completedAt: null,
        prUrl: null,
      },
      logs: [],
      transcript: [],
      diff: [],
      approvals: [],
      timeline: [],
    }),
  ),
}));

vi.mock("../CuratedFeed", () => ({ CuratedFeed: () => null }));
vi.mock("../ActivityTimeline", () => ({ ActivityTimeline: () => null }));

import { SharedJobView } from "../SharedJobView";
import { resetSeenEventIds } from "../../hooks/useSSE";
import { useStore } from "../../store";

class FakeEventSource {
  static instances: FakeEventSource[] = [];
  static CLOSED = 2;
  readyState = 1;
  onerror: (() => void) | null = null;
  listeners = new Map<string, (event: MessageEvent) => void>();
  close = vi.fn();
  constructor(public url: string) {
    FakeEventSource.instances.push(this);
  }
  addEventListener(kind: string, listener: (event: MessageEvent) => void) {
    this.listeners.set(kind, listener);
  }
  emit(kind: string, data: unknown) {
    const listener = this.listeners.get(kind);
    listener?.(new MessageEvent(kind, { data: JSON.stringify(data) }));
  }
}

function renderShared() {
  return render(
    <MemoryRouter initialEntries={["/shared/tok-1"]}>
      <Routes>
        <Route path="/shared/:token" element={<SharedJobView />} />
      </Routes>
    </MemoryRouter>,
  );
}

beforeEach(() => {
  FakeEventSource.instances = [];
  resetSeenEventIds();
  fetchJob.mockClear();
  vi.stubGlobal("EventSource", FakeEventSource);
  useStore.setState({ jobs: {} });
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("SharedJobView live updates", () => {
  it("applies dotted traceforge frames from the share stream", async () => {
    const view = renderShared();
    await screen.findByText("Shared job");
    const es = FakeEventSource.instances[0]!;
    expect(es.url).toBe("/api/share/tok-1/events");
    expect(es.listeners.has("job.state_changed")).toBe(true);
    expect(es.listeners.has("job_state_changed")).toBe(false);

    act(() => {
      es.emit("job.state_changed", {
        id: "evt-1",
        kind: "job.state_changed",
        session_id: "job-1",
        timestamp: "2025-01-01T00:01:00Z",
        payload: { new_state: "failed", previous_state: "running" },
      });
    });

    await waitFor(() => expect(useStore.getState().jobs["job-1"]?.state).toBe("failed"));
    expect(screen.getByText(/failed/i)).toBeTruthy();
    expect(fetchJob).not.toHaveBeenCalled();
    view.unmount();
    expect(es.close).toHaveBeenCalled();
  });

  it("does not fetch jobs it has no snapshot for", async () => {
    const view = renderShared();
    await screen.findByText("Shared job");
    const es = FakeEventSource.instances[0]!;

    act(() => {
      es.emit("job.state_changed", {
        id: "evt-other",
        kind: "job.state_changed",
        session_id: "job-other",
        timestamp: "2025-01-01T00:01:00Z",
        payload: { new_state: "failed" },
      });
    });

    await new Promise((resolve) => setTimeout(resolve, 10));
    expect(fetchJob).not.toHaveBeenCalled();
    expect(useStore.getState().jobs["job-1"]?.state).toBe("running");
    view.unmount();
  });
});
