import { describe, it, expect, vi, beforeEach } from "vitest";
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import type { ExecutionProfile } from "../../api/types";
import { renderWithQuery } from "../../test/renderWithQuery";

vi.mock("../../api/client", () => ({
  fetchExecutionProfiles: vi.fn(),
  createExecutionProfile: vi.fn(),
  updateExecutionProfile: vi.fn(),
  deleteExecutionProfile: vi.fn(),
  fetchSDKs: vi.fn(),
  fetchModels: vi.fn(),
  fetchCatalogItems: vi.fn(),
}));

import {
  createExecutionProfile,
  fetchCatalogItems,
  deleteExecutionProfile,
  fetchExecutionProfiles,
  fetchModels,
  fetchSDKs,
  updateExecutionProfile,
} from "../../api/client";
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
  vi.mocked(createExecutionProfile).mockReset();
  vi.mocked(updateExecutionProfile).mockReset();
  vi.mocked(deleteExecutionProfile).mockReset().mockResolvedValue(undefined as never);
  vi.mocked(fetchSDKs).mockReset().mockResolvedValue({ default: "copilot", sdks: [{ id: "copilot", name: "Copilot", enabled: true }] } as never);
  vi.mocked(fetchModels).mockReset().mockResolvedValue([]);
  vi.mocked(fetchCatalogItems).mockReset().mockResolvedValue({ items: [] } as never);
});

const custom = profile({ id: "mine", name: "Mine", builtin: false, isDefault: false });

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

  it("summarises each collapsed section in plain words", async () => {
    vi.mocked(fetchExecutionProfiles).mockResolvedValue({ items: [profile({ verify: true })] } as never);
    renderScreen();

    await screen.findByRole("region", { name: "Direct profile" });
    expect(screen.getByTestId("summary-Agent and model")).toHaveTextContent("Default agent · Default provider · Default model");
    expect(screen.getByTestId("summary-Workspace and permissions")).toHaveTextContent("Own git worktree · Configured policy · No restriction");
    expect(screen.getByTestId("summary-Review and verification")).toHaveTextContent("Plan review: Not required · Verification: On · Self-review: Default");
    expect(screen.getByTestId("summary-Outcome and recovery")).toHaveTextContent("Resume automatically");
  });

  it("keeps built-in profiles read-only and duplicates them into an editable copy", async () => {
    vi.mocked(fetchExecutionProfiles).mockResolvedValue({ items: [profile({}), profile({ id: "c", name: "Direct copy", builtin: false, isDefault: false })] } as never);
    vi.mocked(createExecutionProfile).mockResolvedValue(profile({ id: "new", name: "Direct copy 2", builtin: false }) as never);
    renderScreen();

    const detail = await screen.findByRole("region", { name: "Direct profile" });
    expect(detail).toHaveTextContent("Built-in profiles can't be changed");
    expect(within(detail).getByLabelText("Name")).toBeDisabled();
    expect(within(detail).queryByRole("button", { name: "Save" })).not.toBeInTheDocument();
    expect(within(detail).queryByRole("button", { name: "Delete" })).not.toBeInTheDocument();

    fireEvent.click(within(detail).getByRole("button", { name: "Duplicate to customize" }));
    await waitFor(() => expect(createExecutionProfile).toHaveBeenCalledWith(
      expect.objectContaining({ name: "Direct copy 2", role: "worker", workspaceMode: "worktree", planReview: false }),
    ));
  });

  it("saves edits to a custom profile and can discard them", async () => {
    vi.mocked(fetchExecutionProfiles).mockResolvedValue({ items: [custom] } as never);
    vi.mocked(updateExecutionProfile).mockResolvedValue({ ...custom, name: "Renamed" } as never);
    renderScreen();

    const detail = await screen.findByRole("region", { name: "Mine profile" });
    const save = within(detail).getByRole("button", { name: "Save" });
    expect(save).toBeDisabled();

    fireEvent.change(within(detail).getByLabelText("Name"), { target: { value: "Renamed" } });
    fireEvent.change(within(detail).getByLabelText("Verification"), { target: { value: "on" } });
    expect(screen.getByTestId("summary-Review and verification")).toHaveTextContent("Verification: On");
    fireEvent.click(within(detail).getByRole("button", { name: "Discard changes" }));
    expect(within(detail).getByLabelText("Name")).toHaveValue("Mine");
    expect(save).toBeDisabled();

    fireEvent.change(within(detail).getByLabelText("Name"), { target: { value: "Renamed" } });
    fireEvent.click(save);
    await waitFor(() => expect(updateExecutionProfile).toHaveBeenCalledWith("mine", expect.objectContaining({ name: "Renamed", verify: null })));
  });

  it("blocks saving a name another profile already uses", async () => {
    vi.mocked(fetchExecutionProfiles).mockResolvedValue({ items: [profile({}), custom] } as never);
    renderScreen();

    await screen.findByRole("region", { name: "Direct profile" });
    fireEvent.click(screen.getByRole("button", { name: /Mine/ }));
    const detail = screen.getByRole("region", { name: "Mine profile" });
    fireEvent.change(within(detail).getByLabelText("Name"), { target: { value: "direct" } });
    expect(detail).toHaveTextContent("Another profile already uses this name.");
    expect(within(detail).getByRole("button", { name: "Save" })).toBeDisabled();
  });

  it("adds catalog skills to a profile and flags ones that need approval", async () => {
    vi.mocked(fetchExecutionProfiles).mockResolvedValue({
      items: [{ ...custom, skills: [{ source: "acme", item: "review" }] }],
    } as never);
    vi.mocked(fetchCatalogItems).mockResolvedValue({
      items: [
        { id: "i1", sourceName: "acme", name: "review", kind: "skill", trust: "unapproved" },
        { id: "i2", sourceName: "acme", name: "tdd", kind: "skill", trust: "approved" },
        { id: "i3", sourceName: "acme", name: "fs", kind: "mcp_server", trust: "approved" },
        // Same name and source as the chosen skill, but a different kind. It must not mask the skill's state.
        { id: "i4", sourceName: "acme", name: "review", kind: "plugin", trust: "approved" },
      ],
    } as never);
    vi.mocked(updateExecutionProfile).mockResolvedValue(custom as never);
    renderScreen();

    const detail = await screen.findByRole("region", { name: "Mine profile" });
    const chosen = await within(detail).findByRole("list", { name: "Skills in this profile" });
    expect(chosen).toHaveTextContent("review");
    expect(await within(chosen).findByText("Needs approval")).toBeInTheDocument();

    const picker = within(detail).getByLabelText("Skills");
    await waitFor(() => expect(within(picker).getByRole("option", { name: "tdd (acme)" })).toBeInTheDocument());
    expect(within(picker).queryByRole("option", { name: "fs (acme)" })).not.toBeInTheDocument();
    fireEvent.change(picker, { target: { value: "i2" } });
    fireEvent.click(within(detail).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(updateExecutionProfile).toHaveBeenCalledWith("mine", expect.objectContaining({
      skills: [{ source: "acme", item: "review" }, { source: "acme", item: "tdd" }],
    })));
  });

  it("shows a server rejection inline", async () => {
    vi.mocked(fetchExecutionProfiles).mockResolvedValue({ items: [custom] } as never);
    vi.mocked(updateExecutionProfile).mockRejectedValue(new Error("A profile named 'X' already exists"));
    renderScreen();

    const detail = await screen.findByRole("region", { name: "Mine profile" });
    fireEvent.change(within(detail).getByLabelText("Name"), { target: { value: "X" } });
    fireEvent.click(within(detail).getByRole("button", { name: "Save" }));
    expect(await within(detail).findByRole("alert")).toHaveTextContent("A profile named 'X' already exists");
  });

  it("deletes a custom profile after confirmation", async () => {
    vi.mocked(fetchExecutionProfiles).mockResolvedValue({ items: [custom] } as never);
    renderScreen();

    const detail = await screen.findByRole("region", { name: "Mine profile" });
    fireEvent.click(within(detail).getByRole("button", { name: "Delete" }));
    fireEvent.click(await screen.findByRole("button", { name: "Delete profile" }));
    await waitFor(() => expect(deleteExecutionProfile).toHaveBeenCalledWith("mine"));
  });

  it("creates a new profile with a unique name", async () => {
    vi.mocked(fetchExecutionProfiles).mockResolvedValue({ items: [profile({ name: "New profile" })] } as never);
    vi.mocked(createExecutionProfile).mockResolvedValue(profile({ id: "n", name: "New profile 2", builtin: false }) as never);
    renderScreen();

    fireEvent.click(await screen.findByRole("button", { name: "New profile" }));
    await waitFor(() => expect(createExecutionProfile).toHaveBeenCalledWith(expect.objectContaining({ name: "New profile 2", role: "worker" })));
  });
});