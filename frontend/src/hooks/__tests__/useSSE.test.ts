import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, renderHook, waitFor } from "@testing-library/react";

vi.mock("../../api/client", () => ({
  fetchJob: vi.fn(() => Promise.reject(new Error("not needed"))),
  fetchJobSnapshot: vi.fn(() => Promise.reject(new Error("not needed"))),
}));

import { resetSeenEventIds, useSSE } from "../useSSE";
import { useStore } from "../../store";

class FakeEventSource {
  static instances: FakeEventSource[] = [];
  onopen: (() => void) | null = null;
  onerror: (() => void) | null = null;
  listeners = new Map<string, (event: MessageEvent) => void>();
  close = vi.fn();
  constructor(public url: string) { FakeEventSource.instances.push(this); }
  addEventListener(kind: string, listener: (event: MessageEvent) => void) {
    this.listeners.set(kind, listener);
  }
  emit(kind: string, data: unknown) {
    this.listeners.get(kind)!(new MessageEvent(kind, { data: JSON.stringify(data) }));
  }
}

function delta(id: string, content: string) {
  return {
    id,
    kind: "message.delta",
    session_id: "job-1",
    timestamp: "2026-01-01T00:00:00Z",
    payload: { content },
    metadata: { turn_id: "turn-1" },
  };
}

beforeEach(() => {
  FakeEventSource.instances = [];
  resetSeenEventIds();
  vi.stubGlobal("EventSource", FakeEventSource);
  useStore.setState({ streamingMessages: {}, logs: {} });
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("useSSE event dedupe across connections", () => {
  it("applies a streaming delta once when the global and job-scoped streams both deliver it", async () => {
    const global = renderHook(() => useSSE());
    const scoped = renderHook(() => useSSE("job-1"));
    try {
      const [globalEs, scopedEs] = FakeEventSource.instances;
      expect(scopedEs!.url).toContain("job_id=job-1");
      act(() => {
        globalEs!.emit("message.delta", delta("evt-1", "Hel"));
        scopedEs!.emit("message.delta", delta("evt-1", "Hel"));
        scopedEs!.emit("message.delta", delta("evt-2", "lo"));
        globalEs!.emit("message.delta", delta("evt-2", "lo"));
      });
      await waitFor(() => {
        const streaming = Object.values(useStore.getState().streamingMessages);
        expect(streaming).toEqual(["Hello"]);
      });
    } finally {
      global.unmount();
      scoped.unmount();
    }
  });

  it("still applies distinct frames that share content", async () => {
    const hook = renderHook(() => useSSE("job-1"));
    try {
      const es = FakeEventSource.instances[0]!;
      act(() => {
        es.emit("message.delta", delta("evt-a", "ab"));
        es.emit("message.delta", delta("evt-b", "ab"));
      });
      await waitFor(() => {
        expect(Object.values(useStore.getState().streamingMessages)).toEqual(["abab"]);
      });
    } finally {
      hook.unmount();
    }
  });
});
