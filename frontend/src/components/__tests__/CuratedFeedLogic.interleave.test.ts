import { describe, expect, it } from "vitest";
import type { OrchestrationEntry, TranscriptEntry } from "../../store";
import { buildFeedItems, clusterToolCalls, interleaveFeedExtras } from "../CuratedFeedLogic";

const operator = (timestamp: string, content: string): TranscriptEntry => ({ jobId: "job", timestamp, kind: "message.user", content });
const event = (id: string, timestamp: string, kind: OrchestrationEntry["kind"], payload: Record<string, unknown>): OrchestrationEntry => ({
  id, jobId: "job", kind, timestamp, payload,
});

describe("interleaveFeedExtras", () => {
  it("returns the base items unchanged when there are no extras", () => {
    const base = buildFeedItems([operator("2026-01-01T00:00:01Z", "hi")], []);
    expect(interleaveFeedExtras(base, [], [], [])).toBe(base);
  });

  it("places orchestration events between feed items by timestamp and resolves sub-agent names", () => {
    const base = buildFeedItems([
      operator("2026-01-01T00:00:01Z", "first"),
      operator("2026-01-01T00:00:05Z", "second"),
    ], []);
    const merged = interleaveFeedExtras(base, [], [], [
      event("e2", "2026-01-01T00:00:03Z", "agent.completed", { agentId: "a1", durationMs: 1200 }),
      event("e1", "2026-01-01T00:00:02Z", "agent.spawned", { agentId: "a1", name: "Planner" }),
      event("e3", "2026-01-01T00:00:09Z", "job.child_created", { childJobId: "child-1", origin: "follow_up" }),
    ]);
    expect(merged.map((item) => item.type === "orchestration" ? item.entry.id : item.type === "operator" ? item.entry.content : item.type))
      .toEqual(["first", "e1", "e2", "second", "e3"]);
    const completed = merged.find((item) => item.type === "orchestration" && item.entry.id === "e2");
    expect(completed).toMatchObject({ agentName: "Planner" });
  });
});

describe("clusterToolCalls", () => {
  it("drops nameless completions whose start was lost to a restart, keeping named ones", () => {
    const call = (toolName: string | undefined, extra: Partial<TranscriptEntry> = {}): TranscriptEntry => ({
      jobId: "job", timestamp: "2026-01-01T00:00:01Z", kind: "tool.call.failed", content: "", toolName, ...extra,
    });
    const clusters = clusterToolCalls([
      call("tool", { pairingStatus: "unresolved", pairingReason: "missing_start" }),
      call(undefined, { pairingStatus: "unresolved", pairingReason: "missing_start" }),
      call("web_fetch", { pairingStatus: "unresolved", pairingReason: "missing_start" }),
    ]);
    expect(clusters.map((cluster) => cluster.label)).toEqual(["web_fetch"]);
  });
});
