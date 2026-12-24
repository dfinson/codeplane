import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { createUserPolicy, generateUserPolicy, listInheritedUserPolicies, listUserPolicies } from "../api/client";
import { PlainEnglishPolicies } from "./PlainEnglishPolicies";

vi.mock("../api/client", () => ({
  listUserPolicies: vi.fn(),
  listInheritedUserPolicies: vi.fn(),
  generateUserPolicy: vi.fn(),
  createUserPolicy: vi.fn(),
  updateUserPolicy: vi.fn(),
  deleteUserPolicy: vi.fn(),
}));
vi.mock("./VoiceButton", () => ({ MicButton: () => null }));

const draft = {
  title: "Ask before pushing",
  readback: "Agents in this project must ask you before pushing to a remote.",
  cedar: '@id("ask-push")\nforbid (principal, action, resource)\nwhen { context.commands.contains("git_push") };',
  rules: [{
    name: "ask-push",
    description: "Pushing to a remote",
    condition: 'forbid (principal, action, resource)\nwhen { context.commands.contains("git_push") };',
    action: "require_approval" as const,
  }],
};

describe("PlainEnglishPolicies", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(listUserPolicies).mockResolvedValue({ items: [] });
    vi.mocked(listInheritedUserPolicies).mockResolvedValue({ items: [] });
  });

  it("lists broader-scope rules that also apply to a job, labelled by where to edit them", async () => {
    const base = { description: "", enabled: true, createdAt: "2026-01-01T00:00:00Z", updatedAt: "2026-01-01T00:00:00Z", ...draft };
    vi.mocked(listInheritedUserPolicies).mockResolvedValue({
      items: [
        { ...base, id: "g1", scope: "global", scopeId: null, title: "No force pushes" },
        { ...base, id: "p1", scope: "project", scopeId: "proj-1", title: "Ask before pushing" },
      ],
    });
    render(<PlainEnglishPolicies scope="job" scopeId="job-1" />);
    await waitFor(() => expect(listInheritedUserPolicies).toHaveBeenCalledWith("job", "job-1"));

    fireEvent.click(await screen.findByRole("button", { name: "Also in effect here (2)" }));
    expect(screen.getByText("No force pushes")).toBeInTheDocument();
    expect(screen.getByText("Edit in Settings")).toBeInTheDocument();
    expect(screen.getByText("Edit in project settings")).toBeInTheDocument();
  });

  it("does not ask for inherited rules at global scope", async () => {
    render(<PlainEnglishPolicies scope="global" />);
    await waitFor(() => expect(listUserPolicies).toHaveBeenCalled());
    expect(listInheritedUserPolicies).not.toHaveBeenCalled();
    expect(screen.queryByText(/Also in effect here/)).not.toBeInTheDocument();
  });

  it("turns a description into a readable preview and saves it at project scope", async () => {
    vi.mocked(generateUserPolicy).mockResolvedValue(draft);
    vi.mocked(createUserPolicy).mockResolvedValue({
      id: "p1", scope: "project", scopeId: "proj-1", description: "ask before push", enabled: true,
      createdAt: "2026-01-01T00:00:00Z", updatedAt: "2026-01-01T00:00:00Z", ...draft,
    });
    render(<PlainEnglishPolicies scope="project" scopeId="proj-1" />);
    await waitFor(() => expect(listUserPolicies).toHaveBeenCalledWith("project", "proj-1"));

    fireEvent.change(screen.getByRole("textbox"), { target: { value: "ask before push" } });
    fireEvent.click(screen.getByRole("button", { name: "Generate" }));

    expect(await screen.findByText(draft.readback)).toBeInTheDocument();
    expect(screen.getByText("Ask me first")).toBeInTheDocument();
    expect(screen.queryByLabelText("Cedar policy for Pushing to a remote")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Show Cedar policy" }));
    expect(screen.getByLabelText("Cedar policy for Pushing to a remote")).toHaveTextContent('context.commands.contains("git_push")');

    fireEvent.click(screen.getByRole("button", { name: "Save rule" }));
    await waitFor(() => expect(createUserPolicy).toHaveBeenCalledWith(expect.objectContaining({
      scope: "project", scopeId: "proj-1", title: draft.title, cedar: draft.cedar, enabled: true,
    })));
    expect(await screen.findByText(draft.title)).toBeInTheDocument();
  });

  it("flags a saved rule that has no Cedar policy as not enforced", async () => {
    vi.mocked(listUserPolicies).mockResolvedValue({
      items: [{
        id: "p0", scope: "global", scopeId: null, description: "", enabled: true,
        createdAt: "2026-01-01T00:00:00Z", updatedAt: "2026-01-01T00:00:00Z", ...draft, cedar: "",
      }],
    });
    render(<PlainEnglishPolicies scope="global" />);
    expect(await screen.findByText(/Not enforced: this rule was saved before rules were compiled to Cedar/)).toBeInTheDocument();
  });
});
