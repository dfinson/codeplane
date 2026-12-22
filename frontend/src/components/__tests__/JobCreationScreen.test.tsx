/* eslint-disable @typescript-eslint/no-explicit-any */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { act, screen, fireEvent, waitFor } from "@testing-library/react";
import { renderWithQuery } from "../../test/renderWithQuery";
import { MemoryRouter } from "react-router-dom";

// Mock API client
vi.mock("../../api/client", () => ({
  createJob: vi.fn(),
  fetchProjects: vi.fn(),
  fetchCredentials: vi.fn().mockResolvedValue({ credentials: [] }),
  fetchModels: vi.fn(),
  fetchSDKs: vi.fn(),
  fetchSettings: vi.fn(),
  fetchPolicySettings: vi.fn(),
  fetchRepoDetail: vi.fn(),
  suggestNames: vi.fn(),
  fetchModelComparison: vi.fn().mockResolvedValue({ models: [] }),
  warmUtilitySession: vi.fn().mockResolvedValue(undefined),
  fetchRecipes: vi.fn(),
  fetchRecipeRevisions: vi.fn(),
  fetchSidecarTemplates: vi.fn().mockResolvedValue({ items: [] }),
  fetchExecutionProfiles: vi.fn().mockResolvedValue({ items: [] }),
}));

// Mock sonner toast
vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn() },
}));

// Mock VoiceButton to avoid audio deps
vi.mock("../VoiceButton", () => ({
  PromptWithVoice: ({ value, onChange }: { value: string; onChange: (v: string) => void }) => (
    <textarea
      data-testid="prompt-input"
      value={value}
      onChange={(e) => onChange(e.target.value)}
    />
  ),
}));

vi.mock("../ui/tooltip", () => ({
  Tooltip: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));

// Mock Combobox to render a simple select
vi.mock("../ui/combobox", () => ({
  Combobox: ({ label, ariaLabel, items, value, onChange, disabled }: any) => (
    <div>
      <label>{label}</label>
      <select
        data-testid={`combo-${label ?? ariaLabel}`}
        value={value ?? ""}
        disabled={disabled}
        onChange={(e) => onChange(e.target.value || null)}
      >
        <option value="">Select…</option>
        {items?.map((item: any) => (
          <option key={item.value} value={item.value}>{item.label}</option>
        ))}
      </select>
    </div>
  ),
}));

import {
  createJob,
  fetchModels,
  fetchRepoDetail,
  fetchProjects,
  fetchCredentials,
  fetchSDKs,
  fetchSettings,
  fetchPolicySettings,
  suggestNames,
  fetchRecipes,
  fetchRecipeRevisions,
  fetchExecutionProfiles,
} from "../../api/client";
import type { RecipeRevision } from "../../api/types";
import { JobCreationScreen } from "../JobCreationScreen";
import { useStore, _resetSdkInitForTesting } from "../../store";

const defaultRevision: RecipeRevision = {
  id: "configured-standard", definitionId: "configured", revision: 1,
  definition: {
    name: "Configured implementation", kind: "recipe", description: "",
    entrySteps: ["implement"],
    parameters: { request: { type: "string", description: "", required: true } },
    steps: [{
      id: "implement", title: "Implement", instructions: "Follow the exact request.",
      runner: { kind: "agent", maxTurns: 1, session: "new" },
      outputs: { result: { type: "string", description: "" } },
      routes: { succeeded: { terminal: "succeeded" }, failed: { terminal: "failed" } },
    }],
  },
  blocks: {}, checksum: "a".repeat(64), publishedAt: "2026-11-16T09:00:00Z",
};

const launchProfile = (overrides: Record<string, unknown>) => ({
  description: "", role: "worker", workspaceMode: "worktree", planReview: false, outcome: "",
  recovery: "resume", builtin: true, isDefault: false, available: true, latestRevisionId: "r1",
  createdAt: "2026-01-01", updatedAt: "2026-01-01", ...overrides,
});

async function renderScreen(route = "/jobs/new") {
  // Simulate App.tsx calling initSdksAndModels on mount, so the store is
  // pre-populated with SDK + model data before the component renders.
  await useStore.getState().initSdksAndModels();

  renderWithQuery(
    <MemoryRouter initialEntries={[route]}>
      <JobCreationScreen />
    </MemoryRouter>,
  );

  await waitFor(() => {
    expect(fetchPolicySettings).toHaveBeenCalled();
    expect(fetchProjects).toHaveBeenCalled();
  });
}

async function selectRepository() {
  // fetchProjects resolves asynchronously; a change event before the option exists selects nothing.
  await screen.findByRole("option", { name: "My Project · my-app" });
  await act(async () => {
    fireEvent.change(screen.getByTestId("combo-Repository"), {
      target: { value: "/repos/my-app" },
    });
  });
}

const mockNavigate = vi.fn();
vi.mock("react-router-dom", async () => {
  const actual = await vi.importActual("react-router-dom");
  return { ...actual, useNavigate: () => mockNavigate };
});

beforeEach(() => {
  vi.mocked(createJob).mockReset();
  vi.mocked(fetchExecutionProfiles).mockResolvedValue({ items: [] });
  vi.mocked(fetchCredentials).mockResolvedValue({ credentials: [] });
  vi.mocked(fetchRecipes).mockReset().mockResolvedValue({ items: [], nextCursor: null, highWater: 0 });
  vi.mocked(fetchRecipeRevisions).mockReset().mockResolvedValue({ items: [], nextCursor: null, highWater: 0 });
  vi.mocked(fetchProjects).mockResolvedValue({ items: [{ id: "p1", name: "My Project", repoPaths: ["/repos/my-app"] }] } as any);
  vi.mocked(fetchModels).mockResolvedValue([
    { id: "gpt-5.4-mini", name: "GPT-5.4 Mini" },
    { id: "gpt-5.4", name: "GPT-5.4", default: true },
  ]);
  vi.mocked(fetchSDKs).mockResolvedValue({ default: "copilot", sdks: [] });
  vi.mocked(fetchRepoDetail).mockResolvedValue({ currentBranch: "main", baseBranch: "main" } as any);
  vi.mocked(fetchPolicySettings).mockResolvedValue({
    config: { preset: "autonomous" },
  } as any);
  vi.mocked(fetchSettings).mockResolvedValue({
    maxConcurrentJobs: 2,
    autoPush: true,
    cleanupWorktree: true,
    deleteBranchAfterMerge: true,
    artifactRetentionDays: 30,
    maxArtifactSizeMb: 100,
    autoArchiveDays: 90,
    maxTurns: 3,
  } as any);
  vi.mocked(suggestNames).mockResolvedValue({
    title: "Fix the bug",
    branchName: "fix-the-bug",
    worktreeName: "fix-the-bug",
  } as any);
  mockNavigate.mockReset();

  // Reset the store's SDK/model catalogue and init guard so each test starts fresh
  _resetSdkInitForTesting();
  useStore.setState({
    sdks: [],
    defaultSdk: null,
    sdksLoading: true,
    modelsBySdk: {},
    defaultModelBySdk: {},
    modelsLoadingBySdk: {},
  });
});

describe("JobCreationScreen", () => {
  it("renders New Job heading", async () => {
    await renderScreen();
    expect(screen.getByText("New Job")).toBeInTheDocument();
  });

  it("hides the inference account picker when no accounts are registered", async () => {
    await renderScreen();
    await selectRepository();
    expect(screen.queryByLabelText("Copilot inference account")).not.toBeInTheDocument();
  });

  it("uses the chosen account for catalog, naming, and creation", async () => {
    vi.mocked(fetchCredentials).mockResolvedValue({ credentials: [{
      id: "account-a", provider: "copilot", label: "Personal inference", baseUrl: "https://github.com",
      createdAt: "2026-01-01", email: null, requiresEmailUpdate: false,
    }] });
    vi.mocked(createJob).mockResolvedValue({ id: "selected-job" } as any);
    await renderScreen();
    await selectRepository();
    await screen.findByRole("option", { name: "Personal inference" });
    fireEvent.change(screen.getByLabelText("Copilot inference account"), { target: { value: "account-a" } });
    await waitFor(() => expect(fetchModels).toHaveBeenCalledWith("copilot", "account-a"));
    fireEvent.change(screen.getByTestId("prompt-input"), { target: { value: "Fix bug" } });
    await waitFor(() => expect(screen.getByRole("button", { name: "Create Job" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Create Job" }));
    await waitFor(() => expect(createJob).toHaveBeenCalledWith(expect.objectContaining({ copilotCredentialId: "account-a" })));
    expect(suggestNames).toHaveBeenCalledWith("Fix bug", "account-a");
  });

  it("does not fall back to ambient models when selected account discovery fails", async () => {
    vi.mocked(fetchCredentials).mockResolvedValue({ credentials: [{
      id: "account-a", provider: "copilot", label: "Unavailable", baseUrl: "https://github.com",
      createdAt: "2026-01-01", email: null, requiresEmailUpdate: false,
    }] });
    await renderScreen();
    await selectRepository();
    vi.mocked(fetchModels).mockRejectedValueOnce(new Error("revoked"));
    await screen.findByRole("option", { name: "Unavailable" });
    fireEvent.change(screen.getByLabelText("Copilot inference account"), { target: { value: "account-a" } });
    expect(await screen.findByRole("alert")).toHaveTextContent("No ambient fallback");
    fireEvent.change(screen.getByTestId("prompt-input"), { target: { value: "Fix bug" } });
    expect(screen.getByRole("button", { name: "Create Job" })).toBeDisabled();
    expect(screen.queryByRole("option", { name: "GPT-5.4" })).not.toBeInTheDocument();
  });

  it("renders Repository label", async () => {
    await renderScreen();
    expect(screen.getByText("Repository")).toBeInTheDocument();
  });

  it("prefills and locks the repository for a single-repo Project flow", async () => {
    vi.mocked(createJob).mockResolvedValueOnce({ id: "j-project" } as any);

    await renderScreen("/jobs/new?projectId=p1&repo=%2Frepos%2Fmy-app");

    expect(screen.getByTestId("combo-Repository")).toHaveValue("/repos/my-app");
    expect(screen.getByTestId("combo-Repository")).toBeDisabled();
    expect(screen.getByText(/Creating this Job in Project/i)).toBeInTheDocument();

    fireEvent.change(screen.getByTestId("prompt-input"), { target: { value: "Fix the bug" } });
    fireEvent.click(screen.getByText("Create Job"));

    await waitFor(() => {
      expect(createJob).toHaveBeenCalledWith(expect.objectContaining({
        projectId: "p1",
        repo: "/repos/my-app",
      }));
    });
  });

  it("scopes repository choices to the requested multi-repo Project without auto-selecting one", async () => {
    vi.mocked(fetchProjects).mockResolvedValueOnce({
      items: [
        { id: "p1", name: "My Project", repoPaths: ["/repos/api", "/repos/web"] },
        { id: "p2", name: "Other Project", repoPaths: ["/repos/other"] },
      ],
    } as any);

    await renderScreen("/jobs/new?projectId=p1");

    const select = screen.getByTestId("combo-Repository");
    expect(select).toHaveValue("");
    expect(screen.getByText(/will not select one automatically/i)).toBeInTheDocument();
    expect(screen.getByRole("option", { name: "My Project · api" })).toBeInTheDocument();
    expect(screen.getByRole("option", { name: "My Project · web" })).toBeInTheDocument();
    expect(screen.queryByRole("option", { name: "Other Project · other" })).not.toBeInTheDocument();
  });

  it("requires an explicit repository selection", async () => {
    await renderScreen();

    expect(screen.getByTestId("combo-Repository")).toHaveValue("");
    expect(screen.getByText(/will not select one automatically/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Create Job" })).toBeDisabled();
    expect(screen.getByTestId("create-job-requirements")).toHaveTextContent(/select a repository, enter a prompt/);
    expect(screen.getByRole("button", { name: "Create Job" })).toHaveAttribute("aria-describedby", "create-job-requirements");
  });

  it("explains a disabled Create Job button when the selected agent is not ready", async () => {
    vi.mocked(fetchSDKs).mockResolvedValue({
      default: "copilot",
      sdks: [{ id: "copilot", name: "Copilot", enabled: true, status: "not_configured", authenticated: false, hint: "" }],
    });
    await renderScreen();

    expect(screen.getByRole("button", { name: "Create Job" })).toBeDisabled();
    expect(screen.getByTestId("create-job-requirements")).toHaveTextContent(/set up the selected agent/);
  });

  it("renders Create Job button", async () => {
    await renderScreen();
    await selectRepository();
    expect(screen.getByText("Create Job")).toBeInTheDocument();
  });

  it("renders permission mode buttons", async () => {
    await renderScreen();
    await selectRepository();
    expect(screen.getByText("Autonomous")).toBeInTheDocument();
    expect(screen.getByText("Supervised")).toBeInTheDocument();
  });

  it("renders model selection in the main form", async () => {
    await renderScreen();
    await selectRepository();
    expect(screen.getByText("Model")).toBeInTheDocument();
    expect(screen.queryByText("Advanced options")).toBeInTheDocument();
  });

  it("launches an ordinary Job with only the profile, leaving mode to the profile", async () => {
    vi.mocked(fetchExecutionProfiles).mockResolvedValue({ items: [launchProfile({ id: "direct", name: "Direct", isDefault: true })] } as any);
    vi.mocked(createJob).mockResolvedValueOnce({ id: "j-new" } as any);
    await renderScreen();
    await selectRepository();
    await waitFor(() => expect(screen.getByTestId("combo-Profile")).toHaveValue("direct"));

    fireEvent.change(screen.getByTestId("prompt-input"), { target: { value: "Fix the bug" } });
    await waitFor(() => expect(screen.getByRole("button", { name: "Create Job" })).toBeEnabled());
    fireEvent.click(screen.getByText("Create Job"));

    await waitFor(() => expect(createJob).toHaveBeenCalledTimes(1));
    const payload = vi.mocked(createJob).mock.calls[0]![0];
    expect(payload).toEqual(expect.objectContaining({ repo: "/repos/my-app", prompt: "Fix the bug", projectId: "p1", profileId: "direct" }));
    expect(payload).not.toHaveProperty("workflow");
    expect(payload).not.toHaveProperty("mode");
  });

  it("sends an explicitly chosen mode with the profile", async () => {
    vi.mocked(fetchExecutionProfiles).mockResolvedValue({ items: [launchProfile({ id: "direct", name: "Direct", isDefault: true })] } as any);
    vi.mocked(createJob).mockResolvedValueOnce({ id: "j-plan" } as any);
    await renderScreen();
    await selectRepository();
    await waitFor(() => expect(screen.getByTestId("combo-Profile")).toHaveValue("direct"));
    fireEvent.click(screen.getByText("Plan First", { selector: "button" }));
    fireEvent.change(screen.getByTestId("prompt-input"), { target: { value: "Plan it" } });
    await waitFor(() => expect(screen.getByRole("button", { name: "Create Job" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Create Job" }));
    await waitFor(() => expect(createJob).toHaveBeenCalledWith(expect.objectContaining({ profileId: "direct", mode: "plan" })));
    expect(vi.mocked(createJob).mock.calls[0]![0]).not.toHaveProperty("workflow");
  });

  it("keeps typed custom inputs and the exact selected published revision", async () => {
    const custom: RecipeRevision = {
      ...defaultRevision, id: "custom-7", definitionId: "custom", revision: 7,
      definition: { ...defaultRevision.definition, name: "Typed recipe", parameters: {
        count: { type: "integer", description: "Number of checks", required: true },
      } },
    };
    vi.mocked(fetchRecipes).mockResolvedValue({
      items: [{ id: "custom", version: 8, definition: custom.definition, createdAt: custom.publishedAt, updatedAt: custom.publishedAt }],
      nextCursor: null, highWater: 1,
    });
    vi.mocked(fetchRecipeRevisions).mockResolvedValue({ items: [custom], nextCursor: null, highWater: 1 });
    vi.mocked(createJob).mockResolvedValueOnce({ id: "custom-job" } as any);
    await renderScreen();
    await selectRepository();
    fireEvent.change(screen.getByTestId("prompt-input"), { target: { value: "Run typed work" } });
    fireEvent.click(screen.getByRole("button", { name: /Advanced options/ }));
    fireEvent.change(screen.getByLabelText("Launch workflow definition"), { target: { value: "custom" } });
    await screen.findByRole("option", { name: /Revision 7/ });
    fireEvent.change(screen.getByLabelText("Launch workflow revision"), { target: { value: "custom-7" } });
    expect(screen.getByRole("button", { name: "Create Job" })).toBeDisabled();
    fireEvent.change(screen.getByLabelText("Workflow input count"), { target: { value: '"3"' } });
    expect(screen.getByRole("button", { name: "Create Job" })).toBeDisabled();
    fireEvent.change(screen.getByLabelText("Workflow input count"), { target: { value: "3" } });
    fireEvent.click(screen.getByRole("button", { name: "Create Job" }));
    await waitFor(() => expect(createJob).toHaveBeenCalledTimes(1));
    const payload = vi.mocked(createJob).mock.calls[0]![0];
    expect(payload).toEqual(expect.objectContaining({ workflow: { revisionId: "custom-7", parameters: { count: 3 } } }));
    expect(payload).not.toHaveProperty("profileId");
    expect(payload).not.toHaveProperty("mode");
  });

  it("disables the profile and mode while a workflow is chosen", async () => {
    vi.mocked(fetchExecutionProfiles).mockResolvedValue({ items: [launchProfile({ id: "direct", name: "Direct", isDefault: true })] } as any);
    vi.mocked(fetchRecipes).mockResolvedValue({
      items: [{ id: "custom", version: 1, definition: defaultRevision.definition, createdAt: defaultRevision.publishedAt, updatedAt: defaultRevision.publishedAt }],
      nextCursor: null, highWater: 1,
    });
    await renderScreen();
    await waitFor(() => expect(screen.getByTestId("combo-Profile")).toHaveValue("direct"));
    expect(screen.getByTestId("combo-Profile")).toBeEnabled();
    fireEvent.click(screen.getByRole("button", { name: /Advanced options/ }));
    fireEvent.change(await screen.findByLabelText("Launch workflow definition"), { target: { value: "custom" } });
    expect(await screen.findByText("Not used: the chosen workflow sets each step's agent.")).toBeInTheDocument();
    expect(screen.getByText("Not used: the chosen workflow controls planning and approvals.")).toBeInTheDocument();
    expect(screen.getByTestId("combo-Profile")).toBeDisabled();
    expect(screen.getByRole("button", { name: "Plan First" })).toBeDisabled();
    expect(screen.getByTestId("create-job-requirements")).toHaveTextContent(/finish choosing the workflow/);
  });

  it("seeds the visible controls from the chosen profile and launches with it", async () => {
    vi.mocked(fetchExecutionProfiles).mockResolvedValue({ items: [
      launchProfile({ id: "direct", name: "Direct", isDefault: true }),
      launchProfile({ id: "careful", name: "Careful", planReview: true, preset: "locked" }),
      launchProfile({ id: "foreman", name: "Foreman", role: "coordinator" }),
    ] } as any);
    vi.mocked(createJob).mockResolvedValueOnce({ id: "j-profile" } as any);
    await renderScreen();
    await selectRepository();

    await waitFor(() => expect(screen.getByTestId("combo-Profile")).toHaveValue("direct"));
    expect(screen.getByRole("option", { name: "Careful" })).toBeInTheDocument();
    expect(screen.queryByRole("option", { name: "Foreman" })).not.toBeInTheDocument();
    fireEvent.change(screen.getByTestId("combo-Profile"), { target: { value: "careful" } });
    expect(screen.getByTestId("combo-Profile")).toHaveValue("careful");
    expect(screen.getByText("You approve the exact plan before implementation starts.", { selector: "p" })).toBeInTheDocument();

    fireEvent.change(screen.getByTestId("prompt-input"), { target: { value: "Ship it" } });
    await waitFor(() => expect(screen.getByRole("button", { name: "Create Job" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Create Job" }));
    await waitFor(() => expect(createJob).toHaveBeenCalledWith(expect.objectContaining({
      profileId: "careful", preset: "locked",
    })));
    expect(vi.mocked(createJob).mock.calls[0]![0]).not.toHaveProperty("mode");
  });

  it("uses the configured preset by default", async () => {
    vi.mocked(createJob).mockResolvedValueOnce({ id: "j-auto" } as any);

    await renderScreen();
    await selectRepository();

    fireEvent.change(screen.getByTestId("prompt-input"), { target: { value: "Ship it" } });
    fireEvent.click(screen.getByText("Create Job"));

    await waitFor(() => {
      expect(createJob).toHaveBeenCalledWith(
        expect.objectContaining({ preset: "autonomous" }),
      );
    });
  });

  it("uses the SDK's actual default model", async () => {
    vi.mocked(createJob).mockResolvedValueOnce({ id: "j-model" } as any);

    await renderScreen();
    await selectRepository();

    expect(screen.getByTestId("combo-Model")).toHaveValue("gpt-5.4");

    fireEvent.change(screen.getByTestId("prompt-input"), { target: { value: "Use the default model" } });
    fireEvent.click(screen.getByText("Create Job"));

    await waitFor(() => {
      expect(createJob).toHaveBeenCalledWith(
        expect.objectContaining({ model: "gpt-5.4" }),
      );
    });
  });
});
