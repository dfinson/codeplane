/* eslint-disable @typescript-eslint/no-explicit-any */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { act, render, screen, waitFor, fireEvent } from "@testing-library/react";

vi.mock("../../api/client", () => ({
  createProject: vi.fn(),
  registerRepo: vi.fn(),
  createRepo: vi.fn(),
  unregisterRepo: vi.fn(),
  browseDirectories: vi.fn(),
  pickFolder: vi.fn(),
}));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() } }));

import { createProject, registerRepo, createRepo, browseDirectories, pickFolder, unregisterRepo } from "../../api/client";
import { CreateProjectDialog } from "../CreateProjectDialog";
import { toast } from "sonner";

beforeEach(() => {
  vi.mocked(toast.info).mockClear();
  vi.mocked(createProject).mockReset();
  vi.mocked(registerRepo).mockReset();
  vi.mocked(createRepo).mockReset();
  vi.mocked(unregisterRepo).mockReset();
  vi.mocked(unregisterRepo).mockResolvedValue(undefined);
  vi.mocked(pickFolder).mockReset();
  vi.mocked(pickFolder).mockResolvedValue({ path: "/home/user/repo-a", isGitRepo: true });
  vi.mocked(browseDirectories).mockReset();
  vi.mocked(browseDirectories).mockResolvedValue({
    current: "/home/user",
    parent: "/home",
    items: [
      { name: "repo-a", path: "/home/user/repo-a", isGitRepo: true },
      { name: "not-a-repo", path: "/home/user/not-a-repo", isGitRepo: false },
    ],
  });
});

async function addExistingFolder() {
  fireEvent.click(screen.getByRole("button", { name: "Add existing folder…" }));
  await screen.findByText("repo-a");
}

function setFolder(label: string, value: string) {
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
}

describe("CreateProjectDialog", () => {
  it("adds a picked folder immediately and fills the Project name from it", async () => {
    render(<CreateProjectDialog open onClose={() => {}} onCreated={vi.fn()} />);
    await addExistingFolder();
    expect(pickFolder).toHaveBeenCalledOnce();
    expect(screen.getByText("/home/user/repo-a")).toBeInTheDocument();
    expect(screen.getByLabelText("Project name")).toHaveValue("repo-a");
  });

  it("rejects a picked folder that is not a git repository", async () => {
    vi.mocked(pickFolder).mockResolvedValueOnce({ path: "/home/user/docs", isGitRepo: false });
    render(<CreateProjectDialog open onClose={() => {}} onCreated={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: "Add existing folder…" }));
    expect(await screen.findByText(/docs is not a git repository/)).toBeInTheDocument();
    expect(screen.queryByText("/home/user/docs")).not.toBeInTheDocument();
  });

  it("does nothing when the folder picker is cancelled", async () => {
    vi.mocked(pickFolder).mockResolvedValueOnce({ path: null, isGitRepo: false });
    render(<CreateProjectDialog open onClose={() => {}} onCreated={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: "Add existing folder…" }));
    await waitFor(() => expect(pickFolder).toHaveBeenCalledOnce());
    expect(screen.getByText(/No repositories yet/)).toBeInTheDocument();
  });

  it("falls back to typing a path when the system picker is unavailable", async () => {
    vi.mocked(pickFolder).mockRejectedValueOnce(Object.assign(new Error("not local"), { status: 409 }));
    render(<CreateProjectDialog open onClose={() => {}} onCreated={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: "Add existing folder…" }));
    await screen.findByLabelText("Repository folder");
    setFolder("Repository folder", "/srv/app");
    fireEvent.click(screen.getByRole("button", { name: "Add repository" }));
    expect(await screen.findByText("/srv/app")).toBeInTheDocument();
  });

  it("does not apply a delayed clone to a reopened Project form", async () => {
    let finish!: (value: Awaited<ReturnType<typeof registerRepo>>) => void;
    const pending = new Promise<Awaited<ReturnType<typeof registerRepo>>>((resolve) => { finish = resolve; });
    vi.mocked(registerRepo).mockReturnValueOnce(pending);
    const onClose = vi.fn();
    const onCreated = vi.fn();
    const { rerender } = render(<CreateProjectDialog open onClose={onClose} onCreated={onCreated} />);
    fireEvent.click(screen.getByRole("button", { name: "Clone from URL" }));
    fireEvent.change(screen.getByLabelText("Repository URL"), { target: { value: "https://example.com/old.git" } });
    setFolder("Clone into folder", "/home/user");
    fireEvent.click(screen.getByRole("button", { name: "Clone repository" }));
    await waitFor(() => expect(registerRepo).toHaveBeenCalledOnce());
    rerender(<CreateProjectDialog open={false} onClose={onClose} onCreated={onCreated} />);
    rerender(<CreateProjectDialog open onClose={onClose} onCreated={onCreated} />);
    fireEvent.change(screen.getByLabelText("Project name"), { target: { value: "New target" } });
    await act(async () => {
      finish({ path: "/home/user/old", source: "https://example.com/old.git", cloned: true, registered: true });
      await pending;
    });
    expect(screen.getByLabelText("Project name")).toHaveValue("New target");
    expect(screen.queryByText("/home/user/old")).not.toBeInTheDocument();
    expect(unregisterRepo).toHaveBeenCalledWith("/home/user/old");
    expect(toast.info).toHaveBeenCalledWith(expect.stringContaining("changed Project form was not updated"));
    expect(onCreated).not.toHaveBeenCalled();
    expect(onClose).not.toHaveBeenCalled();
  });

  it("keeps a changed init target when an earlier request finishes", async () => {
    let finish!: (value: Awaited<ReturnType<typeof createRepo>>) => void;
    const pending = new Promise<Awaited<ReturnType<typeof createRepo>>>((resolve) => { finish = resolve; });
    vi.mocked(createRepo).mockReturnValueOnce(pending);
    render(<CreateProjectDialog open onClose={vi.fn()} onCreated={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: "New empty repository" }));
    setFolder("Create inside folder", "/home/user");
    fireEvent.change(screen.getByLabelText("Repository name"), { target: { value: "first" } });
    fireEvent.click(screen.getByRole("button", { name: "Create repository" }));
    await waitFor(() => expect(createRepo).toHaveBeenCalledWith("/home/user", "first"));
    fireEvent.change(screen.getByLabelText("Repository name"), { target: { value: "second" } });
    await act(async () => { finish({ path: "/home/user/first", name: "first" }); await pending; });
    expect(screen.getByLabelText("Repository name")).toHaveValue("second");
    expect(screen.queryByText("/home/user/first")).not.toBeInTheDocument();
    expect(unregisterRepo).toHaveBeenCalledWith("/home/user/first");
  });

  it("blocks creation with an error when no name is entered", async () => {
    render(<CreateProjectDialog open onClose={() => {}} onCreated={vi.fn()} />);

    await addExistingFolder();
    fireEvent.change(screen.getByLabelText("Project name"), { target: { value: "" } });
    fireEvent.click(screen.getByRole("button", { name: "Create Project" }));

    expect(await screen.findByText("Project name is required.")).toBeInTheDocument();
    expect(createProject).not.toHaveBeenCalled();
  });

  it("blocks creation with an error when no member repository is added", async () => {
    render(<CreateProjectDialog open onClose={() => {}} onCreated={vi.fn()} />);

    fireEvent.change(screen.getByLabelText("Project name"), { target: { value: "My Project" } });
    fireEvent.click(screen.getByRole("button", { name: "Create Project" }));

    expect(
      await screen.findByText("Add at least one repository before creating the Project."),
    ).toBeInTheDocument();
    expect(createProject).not.toHaveBeenCalled();
  });

  it("creates a project from an added existing repository", async () => {
    vi.mocked(createProject).mockResolvedValueOnce({
      id: "proj-1",
      name: "My Project",
      repoPaths: ["/home/user/repo-a"],
    } as any);
    const onCreated = vi.fn();
    render(<CreateProjectDialog open onClose={() => {}} onCreated={onCreated} />);

    await addExistingFolder();
    fireEvent.change(screen.getByLabelText("Project name"), { target: { value: "My Project" } });
    fireEvent.click(screen.getByRole("button", { name: "Create Project" }));

    await waitFor(() =>
      expect(createProject).toHaveBeenCalledWith({
        name: "My Project",
        repoPaths: ["/home/user/repo-a"],
      }),
    );
    await waitFor(() => expect(onCreated).toHaveBeenCalled());
  });

  it("clones a repository into an explicit destination and adds it to the member list", async () => {
    vi.mocked(registerRepo).mockResolvedValueOnce({
      path: "/home/user/cloned-repo",
      source: "https://example.com/repo.git",
      cloned: true,
      registered: true,
    });
    render(<CreateProjectDialog open onClose={() => {}} onCreated={vi.fn()} />);

    fireEvent.click(screen.getByRole("button", { name: "Clone from URL" }));
    fireEvent.change(screen.getByLabelText("Repository URL"), {
      target: { value: "https://example.com/repo.git" },
    });
    setFolder("Clone into folder", "/home/user");
    fireEvent.click(screen.getByRole("button", { name: "Clone repository" }));

    await waitFor(() =>
      expect(registerRepo).toHaveBeenCalledWith(
        "https://example.com/repo.git",
        "/home/user/repo",
        "clone",
      ),
    );
    expect(await screen.findByText("cloned-repo")).toBeInTheDocument();
  });

  it("creates a local repository from a selected parent directory", async () => {
    vi.mocked(createRepo).mockResolvedValueOnce({ path: "/home/user/new-repo", name: "new-repo" });
    render(<CreateProjectDialog open onClose={() => {}} onCreated={vi.fn()} />);

    fireEvent.click(screen.getByRole("button", { name: "New empty repository" }));
    setFolder("Create inside folder", "/home/user");
    fireEvent.change(screen.getByLabelText("Repository name"), { target: { value: "new-repo" } });
    fireEvent.click(screen.getByRole("button", { name: "Create repository" }));

    await waitFor(() => expect(createRepo).toHaveBeenCalledWith("/home/user", "new-repo"));
    expect(await screen.findByText("new-repo")).toBeInTheDocument();
  });

  it("surfaces an error and does not call onCreated when project creation fails", async () => {
    vi.mocked(createProject).mockRejectedValueOnce(new Error("boom"));
    const onCreated = vi.fn();
    render(<CreateProjectDialog open onClose={() => {}} onCreated={onCreated} />);

    await addExistingFolder();
    fireEvent.change(screen.getByLabelText("Project name"), { target: { value: "My Project" } });
    fireEvent.click(screen.getByRole("button", { name: "Create Project" }));

    expect(await screen.findByText(/boom/)).toBeInTheDocument();
    expect(onCreated).not.toHaveBeenCalled();
  });

  it("rolls back staged registration when creation fails and reports retained files", async () => {
    vi.mocked(registerRepo).mockResolvedValueOnce({
      path: "/home/user/cloned-repo",
      source: "https://example.com/repo.git",
      cloned: true,
      registered: true,
    });
    vi.mocked(createProject).mockRejectedValueOnce(new Error("Project save failed"));
    render(<CreateProjectDialog open onClose={() => {}} onCreated={vi.fn()} />);

    fireEvent.click(screen.getByRole("button", { name: "Clone from URL" }));
    fireEvent.change(screen.getByLabelText("Repository URL"), {
      target: { value: "https://example.com/repo.git" },
    });
    setFolder("Clone into folder", "/home/user");
    fireEvent.click(screen.getByRole("button", { name: "Clone repository" }));
    await screen.findByText("cloned-repo");
    fireEvent.change(screen.getByLabelText("Project name"), { target: { value: "My Project" } });
    fireEvent.click(screen.getByRole("button", { name: "Create Project" }));

    await waitFor(() => expect(unregisterRepo).toHaveBeenCalledWith("/home/user/cloned-repo"));
    expect(
      await screen.findByText(/Repository files remain at: \/home\/user\/cloned-repo/),
    ).toBeInTheDocument();
  });

  it("does not compensate an existing repository path when project creation fails", async () => {
    vi.mocked(createProject).mockRejectedValueOnce(new Error("Project save failed"));
    render(<CreateProjectDialog open onClose={() => {}} onCreated={vi.fn()} />);

    await addExistingFolder();
    fireEvent.change(screen.getByLabelText("Project name"), { target: { value: "My Project" } });
    fireEvent.click(screen.getByRole("button", { name: "Create Project" }));

    expect(await screen.findByText(/Project save failed/)).toBeInTheDocument();
    expect(unregisterRepo).not.toHaveBeenCalled();
  });
});
