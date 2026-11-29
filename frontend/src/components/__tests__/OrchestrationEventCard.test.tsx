import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { OrchestrationEventCard } from "../OrchestrationEventCard";
import type { OrchestrationEntry } from "../../store/types";

function entry(kind: OrchestrationEntry["kind"], payload: Record<string, unknown>, jobId = "job-self"): OrchestrationEntry {
  return { id: `${kind}-1`, jobId, kind, timestamp: "2026-01-01T00:00:00Z", payload };
}

function renderCard(e: OrchestrationEntry, agentName?: string) {
  render(<MemoryRouter><OrchestrationEventCard entry={e} agentName={agentName} /></MemoryRouter>);
  return screen.getByTestId("orchestration-event");
}

describe("OrchestrationEventCard", () => {
  it("links a child job and names its origin", () => {
    const card = renderCard(entry("job.child_created", { childJobId: "child-1", origin: "task_chain" }));
    expect(card).toHaveAttribute("data-kind", "job.child_created");
    expect(card).toHaveTextContent("Started child job child-1 via task chain");
    expect(screen.getByRole("link", { name: "child-1" })).toHaveAttribute("href", "/jobs/child-1");
  });

  it("describes sub-agent lifecycle with names, durations and errors", () => {
    expect(renderCard(entry("agent.spawned", { agentId: "a1", name: "Reviewer", description: "checks tests" })))
      .toHaveTextContent("Sub-agent Reviewer started: checks tests");
  });

  it("uses the supplied agent name for completion and failure", () => {
    expect(renderCard(entry("agent.completed", { agentId: "a1", durationMs: 4200 }), "Reviewer"))
      .toHaveTextContent("Sub-agent Reviewer finished in 4s");
  });

  it("falls back to the agent id and shows the failure reason", () => {
    expect(renderCard(entry("agent.failed", { agentId: "a1", error: "timed out" })))
      .toHaveTextContent("Sub-agent a1 failed: timed out");
  });

  it("phrases a peer note from the sender's side", () => {
    expect(renderCard(entry("peer.message_sent", { fromJobId: "job-self", toJobId: "job-peer", status: "accepted" })))
      .toHaveTextContent("Sent a peer note to job-peer (accepted)");
    expect(screen.getByRole("link", { name: "job-peer" })).toHaveAttribute("href", "/jobs/job-peer");
  });

  it("phrases a peer note from the recipient's side", () => {
    expect(renderCard(entry("peer.message_sent", { fromJobId: "job-peer", toJobId: "job-self" })))
      .toHaveTextContent("Received a peer note from job-peer");
  });

  it("links the chat a job was launched from", () => {
    expect(renderCard(entry("chat.job_launched", { chatId: "chat-1", jobId: "job-self" })))
      .toHaveTextContent("Launched from chat chat-1");
    expect(screen.getByRole("link", { name: "chat-1" })).toHaveAttribute("href", "/chats/chat-1");
  });

  it("still renders a kind it does not recognise", () => {
    const card = renderCard(entry("future.kind" as OrchestrationEntry["kind"], {}));
    expect(card).toHaveAttribute("data-kind", "future.kind");
    expect(card).toHaveTextContent("future.kind");
  });
});
