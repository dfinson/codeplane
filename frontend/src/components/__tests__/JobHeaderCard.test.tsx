import { fireEvent, render, screen } from "@testing-library/react";
import { useState } from "react";
import { MemoryRouter } from "react-router-dom";
import { expect, it, vi } from "vitest";
import type { JobSummary } from "../../store";

vi.mock("../SessionIdentityPanel", () => ({
  SessionIdentityPanel: ({ inline }: { inline?: boolean }) => {
    const [draft, setDraft] = useState("");
    return <input aria-label={inline ? "Desktop peer draft" : "Mobile peer draft"} value={draft} onChange={(e) => setDraft(e.target.value)} />;
  },
}));
vi.mock("../JobActions", () => ({ JobActions: () => null }));
vi.mock("../MetadataChipStrip", () => ({ MetadataChipStrip: () => <span>Metadata</span> }));
vi.mock("../ConnectionStatusIndicator", () => ({ ConnectionStatusIndicator: () => null }));
vi.mock("../NavMenuSlideout", () => ({ NavMenuSlideout: () => null }));

import { JobHeaderCard } from "../JobHeaderCard";

const job = {
  id: "job-1", title: "Header job", repo: "/repo", prompt: "Fix bug", state: "running",
  sdk: "copilot", sessionCount: 1, baseRef: "main", branch: "fix/bug", worktreePath: "/worktree",
  createdAt: "2026-01-01", updatedAt: "2026-01-01", completedAt: null, prUrl: null,
} as JobSummary;

it("keeps the desktop session panel draft when the header expands and collapses", () => {
  render(<MemoryRouter><JobHeaderCard
    job={job} isPreparing={false} hasMergeConflict={false}
    onNavigateHome={() => {}} onCostClick={() => {}}
    actionProps={{} as never}
  /></MemoryRouter>);
  fireEvent.change(screen.getByLabelText("Desktop peer draft"), { target: { value: "unsent note" } });
  const toggle = screen.getAllByRole("button", { name: /Header job/ }).find((b) => b.classList.contains("group"))!;
  fireEvent.click(toggle);
  expect(screen.getByText("Metadata")).toBeInTheDocument();
  expect(screen.getByLabelText("Desktop peer draft")).toHaveValue("unsent note");
  fireEvent.click(toggle);
  expect(screen.getByLabelText("Desktop peer draft")).toHaveValue("unsent note");
});
