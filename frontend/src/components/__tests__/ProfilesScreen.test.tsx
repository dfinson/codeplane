import { describe, it, expect, vi, beforeEach } from "vitest";
import { fireEvent, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import type { ExecutionProfile } from "../../api/types";
import { renderWithQuery } from "../../test/renderWithQuery";

vi.mock("../../api/client", () => ({ fetchExecutionProfiles: vi.fn() }));

import { fetchExecutionProfiles } from "../../api/client";
import { ProfilesScreen } from "../ProfilesScreen";

function profile(overrides: Partial<ExecutionProfile>): ExecutionProfile {
  return {
    id: "direct", name: "Direct", role: "worker", available: true, builtin: true, isDefault: true,
    planReview: false, workspaceMode: "worktree", ...overrides,
  } as ExecutionProfile;
}

function renderScreen() {
  renderWithQuery(<MemoryRouter><ProfilesScreen /></MemoryRouter>);
}

beforeEach(() => {
  vi.mocked(fetchExecutionProfiles).mockReset();
});

describe("ProfilesScreen", () => {
  it("shows the first profile and switches detail on selection", async () => {
    vi.mocked(fetchExecutionProfiles).mockResolvedValue({
      items: [
        profile({}),
        profile({ id: "careful", name: "Careful", isDefault: false, planReview: true, available: false, unavailableReason: "Agent not installed" }),
      ],
    } as never);
    renderScreen();

    expect(await screen.findByRole("region", { name: "Direct profile" })).toHaveTextContent("Not required");
    fireEvent.click(screen.getByRole("button", { name: /Careful/ }));
    const detail = screen.getByRole("region", { name: "Careful profile" });
    expect(detail).toHaveTextContent("Required before changes");
    expect(detail).toHaveTextContent("Agent not installed");
    expect(screen.getByRole("button", { name: /Careful/ })).toHaveAttribute("aria-current", "true");
  });

  it("reports a failed read and retries", async () => {
    vi.mocked(fetchExecutionProfiles)
      .mockRejectedValueOnce(new Error("down"))
      .mockResolvedValueOnce({ items: [profile({})] } as never);
    renderScreen();

    expect(await screen.findByRole("alert")).toHaveTextContent("Profiles read failed: down");
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByRole("region", { name: "Direct profile" })).toBeInTheDocument();
  });
});
