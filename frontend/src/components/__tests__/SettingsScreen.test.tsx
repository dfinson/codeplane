/* eslint-disable @typescript-eslint/no-explicit-any */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { renderWithQuery } from "../../test/renderWithQuery";

// Mock the API client
vi.mock("../../api/client", () => ({
  fetchSettings: vi.fn(),
  updateSettings: vi.fn(),
  fetchSidecarTemplates: vi.fn().mockResolvedValue({ items: [] }),
  request: vi.fn().mockResolvedValue(null),
  fetchProjects: vi.fn().mockResolvedValue({ items: [] }),
  fetchCredentials: vi.fn().mockResolvedValue({ credentials: [] }),
  fetchTrackerLinks: vi.fn().mockResolvedValue({ trackerLinks: [] }),
  refreshTrackerLink: vi.fn(),
  fetchCatalogSettings: vi.fn().mockResolvedValue({ enforceAllowlist: false }),
  fetchCatalogItems: vi.fn().mockResolvedValue({ items: [] }),
}));

// Mock sonner toast
vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn() },
}));

import { fetchSettings, updateSettings } from "../../api/client";
import { SettingsScreen } from "../SettingsScreen";

const defaultSettings = {
  maxConcurrentJobs: 2,
  autoPush: true,
  cleanupWorktree: true,
  deleteBranchAfterMerge: true,
  artifactRetentionDays: 30,
  maxArtifactSizeMb: 100,
  autoArchiveDays: 90,
  maxTurns: 3,
};

beforeEach(() => {
  vi.mocked(fetchSettings).mockResolvedValue(defaultSettings as any);
  vi.mocked(updateSettings).mockReset();
});

describe("SettingsScreen", () => {
  it("renders Settings heading after loading", async () => {
    renderWithQuery(
      <MemoryRouter>
        <SettingsScreen />
      </MemoryRouter>,
    );
    await waitFor(() => {
      expect(screen.getByText("Settings")).toBeInTheDocument();
    });
  });

  it("displays Runtime section", async () => {
    renderWithQuery(
      <MemoryRouter>
        <SettingsScreen />
      </MemoryRouter>,
    );
    await waitFor(() => {
      expect(screen.getByText("Runtime")).toBeInTheDocument();
    });
    expect(
      screen.queryByText("Tracker poll interval (seconds)"),
    ).not.toBeInTheDocument();
  });

  it("pluralizes Project repository counts", async () => {
    const { fetchProjects } = await import("../../api/client");
    vi.mocked(fetchProjects).mockResolvedValueOnce({
      items: [
        { id: "p1", name: "Solo", repoPaths: ["/a"] },
        { id: "p2", name: "Pair", repoPaths: ["/a", "/b"] },
      ],
    } as any);
    renderWithQuery(
      <MemoryRouter>
        <SettingsScreen />
      </MemoryRouter>,
    );
    expect(await screen.findByText("1 repository")).toBeInTheDocument();
    expect(screen.getByText("2 repositories")).toBeInTheDocument();
  });

  it("shows a non-hover chevron cue and focus ring on Project rows", async () => {
    const { fetchProjects } = await import("../../api/client");
    vi.mocked(fetchProjects).mockResolvedValueOnce({
      items: [{ id: "p1", name: "Solo", repoPaths: ["/a"] }],
    } as any);
    renderWithQuery(
      <MemoryRouter>
        <SettingsScreen />
      </MemoryRouter>,
    );
    const link = (await screen.findByText("Solo")).closest("a")!;
    expect(link).toHaveAttribute("href", "/projects/id/p1/settings");
    expect(link.className).toContain("focus-visible:ring-2");
    const chevron = link.querySelector('[data-testid="project-row-chevron"]');
    expect(chevron).not.toBeNull();
    expect(chevron).toHaveAttribute("aria-hidden", "true");
  });

  it("shows error toast when settings fail to load", async () => {
    const { toast } = await import("sonner");
    vi.mocked(fetchSettings).mockRejectedValueOnce(new Error("fail"));
    renderWithQuery(
      <MemoryRouter>
        <SettingsScreen />
      </MemoryRouter>,
    );
    await waitFor(() => {
      expect(toast.error).toHaveBeenCalledWith("Failed to load settings");
    });
  });
});
