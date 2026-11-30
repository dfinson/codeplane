import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { RecipeAttemptInspection, RecipeStepInspection } from "../../api/types";
import { useStore } from "../../store";

vi.mock("../../api/client", () => ({
  fetchRecipeStep: vi.fn(),
  fetchRecipeAttempt: vi.fn(),
  fetchRecipeAttemptControl: vi.fn(),
  resumeJob: vi.fn(),
  sendOperatorMessage: vi.fn(),
}));

import { fetchRecipeAttempt, fetchRecipeAttemptControl, fetchRecipeStep, resumeJob, sendOperatorMessage } from "../../api/client";
import { RecipeStepInspector } from "../RecipeStepInspector";

const now = "2026-11-16T09:00:00Z";

function step(id = "check"): RecipeStepInspection {
  return {
    step: {
      id, runId: "run", stepPath: id,
      definition: {
        id, title: `Check ${id}`, instructions: "Run the pinned check.",
        runner: { kind: "command", argv: ["git", "status", "--porcelain"], timeoutSeconds: 300 },
        capabilities: ["read", "shell"], outputs: { result: { type: "string", description: "" } },
      },
      state: "failed", reason: "Actual nonzero command result", currentAttemptId: `${id}-2`,
      version: 4, createdAt: now, updatedAt: now,
    },
    attempts: [
      { id: `${id}-1`, number: 1, dispatchIntentAt: now, outcome: "failed", completedAt: now },
      { id: `${id}-2`, number: 2, dispatchIntentAt: now, outcome: "failed", completedAt: now },
    ],
  };
}

function attempt(id = "check-2"): RecipeAttemptInspection {
  return {
    gate: null,
    attempt: {
      id, stepInstanceId: "check", number: id.endsWith("1") ? 1 : 2,
      inputs: {
        request: { type: "string", present: true, value: `Input ${id}`, checksum: "input-checksum" },
      },
      runner: { kind: "command", argv: ["git", "status", "--porcelain"], timeoutSeconds: 300 },
      capabilities: ["read", "shell"],
      workspace: { path: "/workspace/job", codeRef: "a".repeat(40), policy: { mode: "snapshot", key: "job" } },
      dispatchIntentAt: now, executions: [],
      result: {
        outcome: "failed", reason: "Actual exit status 7", completedAt: now,
        evidence: {
          kind: "command", argv: ["git", "status", "--porcelain"], exitStatus: 7,
          stdout: null, stderr: "Actual check failure", workspace: "/workspace/job",
          startCodeRef: "a".repeat(40), endCodeRef: "b".repeat(40), started: true, uncertain: false,
        },
      },
      outputs: [{ id: `output-${id}`, attemptId: id, name: "result", type: "string", value: `Output ${id}`, checksum: "exact-output-checksum", createdAt: now }],
    },
  };
}

beforeEach(() => {
  vi.resetAllMocks();
  useStore.setState({ recipeStepInspections: {}, recipeAttemptInspections: {}, recipeVersions: {}, connectionStatus: "connected" });
  vi.mocked(fetchRecipeStep).mockImplementation(async (_job, _run, id) => step(id));
  vi.mocked(fetchRecipeAttempt).mockImplementation(async (_job, _run, _step, id) => attempt(id));
  vi.mocked(fetchRecipeAttemptControl).mockImplementation(async (jobId, runId, stepId, attemptId) => ({
    jobId, runId, stepInstanceId: stepId, attemptId, canMessage: false, messageDisabledReason: "No agent message channel.",
    executionToken: null, nativeSessionId: null, executionEpoch: "epoch",
  }));
});

describe("RecipeStepInspector", () => {
  it("shows exact command evidence and immutable historical attempt inputs without fictional sessions", async () => {
    render(<RecipeStepInspector jobId="job" runId="run" stepId="check" />);
    await screen.findByText("Check check");
    await waitFor(() => expect(fetchRecipeAttempt).toHaveBeenCalledWith("job", "run", "check", "check-2"));
    fireEvent.click(screen.getByText("Output", { selector: "span" }));
    await screen.findByText("Actual check failure");
    expect(screen.getByText("7")).toBeInTheDocument();
    expect(screen.getByText("Output check-2")).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Selected attempt"), { target: { value: "check-1" } });
    await screen.findByText("Output check-1");
    expect(screen.queryByText("Output check-2")).not.toBeInTheDocument();
    expect(screen.getByText(/Historical attempt/)).toBeInTheDocument();
    fireEvent.click(screen.getByText("Inputs", { selector: "span" }));
    expect(screen.getByText("Input check-1")).toBeInTheDocument();
    fireEvent.click(screen.getByText("History", { selector: "span" }));
    expect(screen.getByText(/No agent sessions recorded/)).toBeInTheDocument();
    expect(resumeJob).not.toHaveBeenCalled();
    expect(sendOperatorMessage).not.toHaveBeenCalled();
  });

  it("shows map runner facts, the step iteration and map evidence", async () => {
    const inspection = step("fan");
    inspection.step.iterationIndex = 2;
    inspection.step.iterationKey = "src/app.ts";
    inspection.step.definition.runner = {
      kind: "map", items: "files", itemKey: "path", maxIterations: 20,
      step: { id: "lint-one", title: "Lint one file", instructions: "", runner: { kind: "command", argv: ["true"], timeoutSeconds: 60 } },
    } as RecipeStepInspection["step"]["definition"]["runner"];
    vi.mocked(fetchRecipeStep).mockResolvedValue(inspection);
    const value = attempt("fan-2");
    if (!value.attempt.result) throw new Error("Result fixture missing");
    value.attempt.result.evidence = { kind: "map", childAttemptIds: ["a-1", "a-2"] };
    value.attempt.runner = inspection.step.definition.runner as typeof value.attempt.runner;
    vi.mocked(fetchRecipeAttempt).mockResolvedValue(value);
    render(<RecipeStepInspector jobId="job" runId="run" stepId="fan" />);
    await screen.findByText("Check fan");
    expect(screen.getByText("3 (key src/app.ts)")).toBeInTheDocument();
    expect(await screen.findByText('Array input "files"')).toBeInTheDocument();
    expect(screen.getByText("path")).toBeInTheDocument();
    expect(screen.getByText("Lint one file")).toBeInTheDocument();
    expect(screen.getByText("20")).toBeInTheDocument();
    fireEvent.click(screen.getByText("Output", { selector: "span" }));
    expect(await screen.findByText("a-1, a-2")).toBeInTheDocument();
    expect(screen.getByText("Iterations run").nextElementSibling).toHaveTextContent("2");
  });

  it("shows loop runner facts and loop evidence", async () => {
    const inspection = step("loop");
    inspection.step.definition.runner = {
      kind: "loop", maxIterations: 5, until: { output: "done", equals: true },
      body: { id: "try", title: "Try again", instructions: "", runner: { kind: "command", argv: ["true"], timeoutSeconds: 60 } },
    } as RecipeStepInspection["step"]["definition"]["runner"];
    vi.mocked(fetchRecipeStep).mockResolvedValue(inspection);
    const value = attempt("loop-2");
    if (!value.attempt.result) throw new Error("Result fixture missing");
    value.attempt.result.evidence = { kind: "loop", childAttemptIds: ["b-1", "b-2", "b-3"], iterations: 3 };
    value.attempt.runner = inspection.step.definition.runner as typeof value.attempt.runner;
    vi.mocked(fetchRecipeAttempt).mockResolvedValue(value);
    render(<RecipeStepInspector jobId="job" runId="run" stepId="loop" />);
    await screen.findByText("Check loop");
    expect(await screen.findByText("Try again")).toBeInTheDocument();
    expect(screen.getByText("done equals true")).toBeInTheDocument();
    expect(screen.queryByText("Iteration")).not.toBeInTheDocument();
    fireEvent.click(screen.getByText("Output", { selector: "span" }));
    expect(await screen.findByText("b-1, b-2, b-3")).toBeInTheDocument();
    expect(screen.getByText("Iterations run").nextElementSibling).toHaveTextContent("3");
  });

  it("does not install a late response for a previously selected Job and step", async () => {
    let resolveOld: (value: RecipeStepInspection) => void = () => { throw new Error("Not awaiting old read"); };
    vi.mocked(fetchRecipeStep).mockImplementationOnce(() => new Promise((resolve) => { resolveOld = resolve; }));
    const view = render(<RecipeStepInspector jobId="old-job" runId="run" stepId="old" />);
    view.rerender(<RecipeStepInspector jobId="new-job" runId="run" stepId="new" />);
    await screen.findByText("Check new");
    await act(async () => { resolveOld(step("old")); });
    expect(screen.queryByText("Check old")).not.toBeInTheDocument();
    expect(useStore.getState().recipeStepInspections[JSON.stringify(["old-job", "run", "old"])]).toBeUndefined();
    expect(fetchRecipeAttempt).not.toHaveBeenCalledWith("new-job", "run", "new", "old-2");
  });

  it("labels unconfirmed command startup as unknown", async () => {
    const value = attempt();
    if (!value.attempt.result || value.attempt.result.evidence.kind !== "command") throw new Error("Command fixture missing");
    value.attempt.result.evidence.started = null;
    value.attempt.result.evidence.uncertain = true;
    value.attempt.result.outcome = "interrupted";
    vi.mocked(fetchRecipeAttempt).mockResolvedValue(value);
    render(<RecipeStepInspector jobId="job" runId="run" stepId="check" />);
    await screen.findByText("Check check");
    fireEvent.click(screen.getByText("Output", { selector: "span" }));
    expect(await screen.findByText("Unknown")).toBeInTheDocument();
    expect(screen.getByText(/Effects are uncertain/)).toBeInTheDocument();
  });

  it("retries only the selected read after an error and refreshes from recipe events", async () => {
    vi.mocked(fetchRecipeStep).mockRejectedValueOnce(new Error("Snapshot unavailable"));
    render(<RecipeStepInspector jobId="job" runId="run" stepId="check" />);
    expect(await screen.findByRole("alert")).toHaveTextContent("Snapshot unavailable");
    fireEvent.click(screen.getByText("Retry read"));
    await screen.findByText("Check check");
    await act(async () => { useStore.getState().dispatchSSEEvent("recipe.updated", { jobId: "job" }); });
    await waitFor(() => expect(fetchRecipeStep).toHaveBeenCalledTimes(3));
    expect(resumeJob).not.toHaveBeenCalled();
    expect(sendOperatorMessage).not.toHaveBeenCalled();
  });

  it("keeps refresh focus without admitting another read while the first is pending", async () => {
    render(<RecipeStepInspector jobId="job" runId="run" stepId="check" />);
    const refresh = await screen.findByRole("button", { name: "Refresh read" });
    await waitFor(() => expect(refresh).toHaveAttribute("aria-disabled", "false"));
    let finish: (value: RecipeStepInspection) => void = () => { throw new Error("No pending read"); };
    vi.mocked(fetchRecipeStep).mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; }));
    refresh.focus();
    fireEvent.click(refresh);
    await waitFor(() => expect(refresh).toHaveAttribute("aria-disabled", "true"));
    expect(refresh).toHaveFocus();
    fireEvent.click(refresh);
    expect(fetchRecipeStep).toHaveBeenCalledTimes(2);
    await act(async () => { finish(step()); });
    await waitFor(() => expect(refresh).toHaveAttribute("aria-disabled", "false"));
    expect(refresh).toHaveFocus();
  });
});
