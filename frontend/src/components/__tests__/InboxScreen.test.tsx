import { describe, it, expect, vi, beforeEach } from "vitest";
import { fireEvent, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import type { InboxItem } from "../../api/types";
import { useStore } from "../../store";
import { renderWithQuery } from "../../test/renderWithQuery";

vi.mock("../../api/client", () => ({
  fetchInbox: vi.fn(),
  resumeJob: vi.fn(),
  fetchProjects: vi.fn().mockResolvedValue({ items: [{ id: "p1", name: "One", repoPaths: ["/repos/a"] }] }),
}));
vi.mock("../CuratedFeed", () => ({ InlineApprovalCard: () => <p>approval card</p> }));

import { fetchInbox } from "../../api/client";
import { InboxScreen } from "../InboxScreen";

function item(overrides: Partial<InboxItem>): InboxItem {
  return { id: "i", kind: "decision", title: "Item", createdAt: "2025-01-01T00:00:00Z", ...overrides } as InboxItem;
}

function renderAt(path: string) {
  renderWithQuery(<MemoryRouter initialEntries={[path]}><InboxScreen /></MemoryRouter>);
}

beforeEach(() => {
  vi.mocked(fetchInbox).mockReset();
  useStore.setState({ approvals: {} });
});

describe("InboxScreen", () => {
  it("reads the project's inbox and groups items oldest first", async () => {
    vi.mocked(fetchInbox).mockResolvedValue({
      items: [
        item({ id: "d2", title: "Newer decision", createdAt: "2025-02-01T00:00:00Z" }),
        item({ id: "d1", title: "Older decision", createdAt: "2025-01-01T00:00:00Z" }),
        item({ id: "f", title: "Foreman asks", fromCoordinator: true }),
        item({ id: "pr", kind: "checks_failed", title: "Checks failed", prUrl: "https://example.test/pr/1" }),
        item({ id: "x", kind: "interrupted", title: "Interrupted run" }),
      ],
    } as never);
    renderAt("/projects/id/p1/inbox");

    expect(await screen.findByText("Decisions (2)")).toBeInTheDocument();
    expect(fetchInbox).toHaveBeenCalledWith("p1");
    const decisions = screen.getAllByRole("heading", { level: 4 }).map((h) => h.textContent);
    expect(decisions.indexOf("Older decision")).toBeLessThan(decisions.indexOf("Newer decision"));
    expect(screen.getByText("Foreman requests (1)")).toBeInTheDocument();
    expect(screen.getByText("Pull requests (1)")).toBeInTheDocument();
    expect(screen.getByText("Failed and interrupted (1)")).toBeInTheDocument();
    expect(screen.getByText("5 items, oldest first within each group")).toBeInTheDocument();
  });

  it("answers a decision in place when the store holds it", async () => {
    useStore.setState({ approvals: { dec1: { id: "dec1" } as never } });
    vi.mocked(fetchInbox).mockResolvedValue({ items: [item({ id: "d", decisionId: "dec1", jobId: "job-1" })] } as never);
    renderAt("/inbox");

    expect(await screen.findByText("approval card")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Review in session" })).not.toBeInTheDocument();
  });

  it("shows an empty state, and a failure with Retry", async () => {
    vi.mocked(fetchInbox).mockRejectedValueOnce(new Error("down")).mockResolvedValueOnce({ items: [] } as never);
    renderAt("/inbox");

    expect(await screen.findByRole("alert")).toHaveTextContent("Inbox read failed: down");
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByText("Nothing needs you right now.")).toBeInTheDocument();
  });
});
