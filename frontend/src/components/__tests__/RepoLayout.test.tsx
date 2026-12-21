/* eslint-disable @typescript-eslint/no-explicit-any */
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { act, render, screen, waitFor, fireEvent, within } from "@testing-library/react";
import {
  MemoryRouter,
  Routes,
  Route,
  useNavigate,
  useOutletContext,
} from "react-router-dom";

vi.mock("../../api/client", () => ({
  fetchProjects: vi.fn(),
  fetchProjectsSummary: vi.fn(),
}));

import { fetchProjects, fetchProjectsSummary } from "../../api/client";
import { RepoLayout } from "../RepoLayout";
import type { RepoLayoutOutletContext } from "../RepoLayout";

const originalMatchMedia = window.matchMedia;
const originalWidth = window.innerWidth;

afterEach(() => {
  Object.defineProperty(window, "matchMedia", { configurable: true, writable: true, value: originalMatchMedia });
  Object.defineProperty(window, "innerWidth", { configurable: true, writable: true, value: originalWidth });
});

function viewport(initialWidth: number) {
  let width = initialWidth;
  const queries: Array<{ maxWidth: number; listeners: Set<(event: { matches: boolean }) => void> }> = [];
  Object.defineProperty(window, "innerWidth", { configurable: true, writable: true, value: width });
  Object.defineProperty(window, "matchMedia", {
    configurable: true,
    writable: true,
    value: (query: string) => {
      const maxWidth = Number(query.match(/max-width:\s*(\d+)px/)?.[1]);
      const listeners = new Set<(event: { matches: boolean }) => void>();
      queries.push({ maxWidth, listeners });
      return {
        get matches() { return width <= maxWidth; },
        media: query,
        addEventListener: (_type: string, listener: (event: { matches: boolean }) => void) => listeners.add(listener),
        removeEventListener: (_type: string, listener: (event: { matches: boolean }) => void) => listeners.delete(listener),
      };
    },
  });
  return (nextWidth: number) => {
    const previousWidth = width;
    width = nextWidth;
    Object.defineProperty(window, "innerWidth", { configurable: true, writable: true, value: width });
    act(() => {
      for (const { maxWidth, listeners } of queries) {
        if ((previousWidth <= maxWidth) !== (width <= maxWidth)) {
          for (const listener of listeners) listener({ matches: width <= maxWidth });
        }
      }
    });
  };
}

beforeEach(() => {
  vi.mocked(fetchProjects).mockReset();
  vi.mocked(fetchProjectsSummary).mockReset();
  vi.mocked(fetchProjectsSummary).mockResolvedValue({ items: [] } as any);
});

function renderLayout(route = "/projects") {
  return render(
    <MemoryRouter initialEntries={[route]}>
      <Routes>
        <Route path="/projects/id/:projectId/board" element={<div>Project board</div>} />
        <Route path="/projects/id/:projectId/repos/:repoPath/*" element={<RepoLayout />} />
        <Route path="/projects/id/:projectId/*" element={<RepoLayout />} />
        <Route path="/projects/*" element={<RepoLayout />} />
      </Routes>
    </MemoryRouter>,
  );
}

function MembershipUpdater() {
  const { onProjectUpdated } = useOutletContext<RepoLayoutOutletContext>();
  return (
    <button
      onClick={() => onProjectUpdated({
        id: "multi",
        name: "multi-project",
        repoPaths: ["/repos/keep", "/repos/new"],
        createdAt: "",
        updatedAt: "",
      })}
    >
      Apply membership
    </button>
  );
}

function ProjectCreator() {
  const { onProjectCreated } = useOutletContext<RepoLayoutOutletContext>();
  const navigate = useNavigate();
  return (
    <button onClick={() => {
      onProjectCreated({
        id: "created",
        name: "created-project",
        repoPaths: ["/repos/created"],
        createdAt: "",
        updatedAt: "",
      });
      navigate("/projects/id/created/settings");
    }}>
      Create and open
    </button>
  );
}

describe("RepoLayout project sidebar", () => {
  it("opens project creation from the sidebar on the projects page", async () => {
    vi.mocked(fetchProjects).mockResolvedValueOnce({ items: [] });
    renderLayout();
    await screen.findByText("No Projects");
    fireEvent.click(within(screen.getByRole("complementary")).getByRole("button", { name: "New Project" }));
    expect(await screen.findByRole("dialog", { name: "New Project" })).toBeInTheDocument();
    expect(screen.getByLabelText("Project name")).toBeInTheDocument();
  });

  it("removes retired Health navigation while retaining real shell destinations", async () => {
    const repo = "C:\\repos\\api";
    vi.mocked(fetchProjects).mockResolvedValueOnce({
      items: [{ id: "single", name: "single-project", repoPaths: [repo], createdAt: "", updatedAt: "" }],
    });
    render(
      <MemoryRouter initialEntries={[`/projects/id/single/repos/${encodeURIComponent(repo)}/jobs`]}>
        <Routes>
          <Route path="/projects" element={<RepoLayout />}>
            <Route path="id/:projectId/board" element={<div>Board destination</div>} />
            <Route path="id/:projectId/chats" element={<div>Chats destination</div>} />
            <Route path="id/:projectId/repos/:repoPath/jobs" element={<div>Jobs destination</div>} />
            <Route path="id/:projectId/repos/:repoPath/cost" element={<div>Cost destination</div>} />
          </Route>
        </Routes>
      </MemoryRouter>,
    );

    expect(await screen.findByText("Jobs destination")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Health" })).toBeNull();
    for (const destination of ["Cost", "Board", "Chats", "Jobs"]) {
      fireEvent.click(screen.getByRole("button", { name: destination }));
      expect(await screen.findByText(`${destination} destination`)).toBeInTheDocument();
    }
  });

  it.each([320, 639])("starts collapsed at %ipx and keeps the explicit narrow toggle operable", async (width) => {
    const resize = viewport(width);
    vi.mocked(fetchProjects).mockResolvedValueOnce({ items: [] } as any);

    renderLayout();

    await screen.findByText("No Projects");
    const expand = screen.queryByRole("button", { name: "Expand sidebar" });
    expect(expand).not.toBeNull();
    expect(screen.getByRole("complementary")).toHaveClass("w-12");
    fireEvent.click(expand!);
    expect(screen.getByRole("button", { name: "Collapse sidebar" })).toBeInTheDocument();
    expect(screen.getByRole("complementary")).toHaveClass("w-56");
    resize(500);
    expect(screen.getByRole("button", { name: "Collapse sidebar" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Collapse sidebar" }));
    expect(screen.getByRole("complementary")).toHaveClass("w-12");
  });

  it.each([640, 1024])("preserves desktop initial expansion and explicit collapse at %ipx", async (width) => {
    viewport(width);
    vi.mocked(fetchProjects).mockResolvedValueOnce({ items: [] } as any);

    renderLayout();

    await screen.findByText("No Projects");
    expect(screen.getByRole("complementary")).toHaveClass("w-56");
    fireEvent.click(screen.getByRole("button", { name: "Collapse sidebar" }));
    expect(screen.getByRole("complementary")).toHaveClass("w-12");
    fireEvent.click(screen.getByRole("button", { name: "Expand sidebar" }));
    expect(screen.getByRole("complementary")).toHaveClass("w-56");
  });

  it("collapses on entering narrow width without overriding an explicit choice while staying narrow", async () => {
    const resize = viewport(1024);
    vi.mocked(fetchProjects).mockResolvedValueOnce({ items: [] } as any);

    renderLayout();

    await screen.findByText("No Projects");
    resize(639);
    const expand = screen.queryByRole("button", { name: "Expand sidebar" });
    expect(expand).not.toBeNull();
    fireEvent.click(expand!);
    resize(320);
    expect(screen.getByRole("button", { name: "Collapse sidebar" })).toBeInTheDocument();
    resize(640);
    expect(screen.getByRole("button", { name: "Collapse sidebar" })).toBeInTheDocument();
    resize(639);
    expect(screen.getByRole("button", { name: "Expand sidebar" })).toBeInTheDocument();
    resize(1024);
    expect(screen.getByRole("button", { name: "Expand sidebar" })).toBeInTheDocument();
  });

  it("filters Projects by a partial, case-insensitive name match", async () => {
    vi.mocked(fetchProjects).mockResolvedValueOnce({
      items: [
        { id: "alpha", name: "alpha-project", repoPaths: ["/repos/alpha-project"] },
        { id: "beta", name: "beta-project", repoPaths: ["/repos/beta-project"] },
      ],
    } as any);

    renderLayout("/projects/id/alpha");

    const sidebar = await screen.findByRole("complementary");
    await waitFor(() => expect(within(sidebar).getByText("alpha-project")).toBeInTheDocument());
    expect(within(sidebar).getByText("beta-project")).toBeInTheDocument();

    fireEvent.change(within(sidebar).getByLabelText("Filter projects"), {
      target: { value: "ALPHA" },
    });

    expect(within(sidebar).getByText("alpha-project")).toBeInTheDocument();
    expect(within(sidebar).queryByText("beta-project")).not.toBeInTheDocument();
  });

  it("shows a no-matches state when the filter matches nothing", async () => {
    vi.mocked(fetchProjects).mockResolvedValueOnce({
      items: [{ id: "alpha", name: "alpha-project", repoPaths: ["/repos/alpha-project"] }],
    } as any);

    renderLayout("/projects/id/alpha");

    const sidebar = await screen.findByRole("complementary");
    await waitFor(() => expect(within(sidebar).getByText("alpha-project")).toBeInTheDocument());

    fireEvent.change(within(sidebar).getByLabelText("Filter projects"), {
      target: { value: "zzz" },
    });

    expect(within(sidebar).queryByText("alpha-project")).not.toBeInTheDocument();
    expect(within(sidebar).getByText("No matches")).toBeInTheDocument();
  });

  it("does not render a filter box when there are no Projects", async () => {
    vi.mocked(fetchProjects).mockResolvedValueOnce({ items: [] } as any);

    renderLayout();

    await waitFor(() => expect(screen.getByText("No Projects")).toBeInTheDocument());
    expect(screen.queryByLabelText("Filter projects")).not.toBeInTheDocument();
  });

  it("leaves Project filtering to the Projects page instead of duplicating it in the sidebar", async () => {
    vi.mocked(fetchProjects).mockResolvedValueOnce({
      items: [{ id: "alpha", name: "alpha-project", repoPaths: ["/repos/alpha-project"] }],
    } as any);

    renderLayout();

    const sidebar = await screen.findByRole("complementary");
    await waitFor(() => expect(within(sidebar).getByText("alpha-project")).toBeInTheDocument());
    expect(within(sidebar).queryByLabelText("Filter projects")).not.toBeInTheDocument();
  });

  it("links sidebar Projects to their Overview", async () => {
    vi.mocked(fetchProjects).mockResolvedValueOnce({
      items: [{ id: "alpha", name: "alpha-project", repoPaths: ["/repos/alpha-project"] }],
    } as any);

    renderLayout();

    const sidebar = await screen.findByRole("complementary");
    const link = await within(sidebar).findByRole("link", { name: /alpha-project/ });
    expect(link).toHaveAttribute("href", "/projects/id/alpha");
  });

  it("puts Jobs and Cost in the single Project tab row and opens the first repository", async () => {
    vi.mocked(fetchProjects).mockResolvedValueOnce({
      items: [{ id: "multi", name: "multi-project", repoPaths: ["/repos/api", "/repos/web"] }],
    } as any);

    render(
      <MemoryRouter initialEntries={["/projects/id/multi"]}>
        <Routes>
          <Route path="/projects" element={<RepoLayout />}>
            <Route path="id/:projectId" element={<div>Overview page</div>} />
            <Route path="id/:projectId/repos/:repoPath/jobs" element={<div>Jobs page</div>} />
          </Route>
        </Routes>
      </MemoryRouter>,
    );

    const nav = await screen.findByRole("navigation", { name: "Project navigation" });
    expect(within(nav).getAllByRole("button").map((button) => button.textContent)).toEqual([
      "Overview", "Board", "Chats", "Jobs", "Cost", "Settings",
    ]);
    expect(screen.queryByRole("navigation", { name: "Repository navigation" })).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Repository")).not.toBeInTheDocument();
    expect(screen.queryByText(/Select a repository/)).not.toBeInTheDocument();
    expect(within(nav).getByRole("button", { name: "Cost" })).not.toBeDisabled();

    fireEvent.click(within(nav).getByRole("button", { name: "Jobs" }));
    expect(await screen.findByText("Jobs page")).toBeInTheDocument();
    expect(screen.getByLabelText("Repository")).toHaveValue("/repos/api");
  });

  it.each(["", "/board", "/chats", "/settings"])(
    "keeps one page heading and no repository selector on the %s tab",
    async (tab) => {
      vi.mocked(fetchProjects).mockResolvedValueOnce({
        items: [{ id: "multi", name: "multi-project", repoPaths: ["/repos/api", "/repos/web"] }],
      } as any);

      render(
        <MemoryRouter initialEntries={[`/projects/id/multi${tab}`]}>
          <Routes>
            <Route path="/projects/id/:projectId/*" element={<RepoLayout />} />
          </Routes>
        </MemoryRouter>,
      );

      expect(await screen.findByRole("heading", { level: 1, name: "multi-project" })).toBeInTheDocument();
      expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
      expect(screen.queryByLabelText("Repository")).not.toBeInTheDocument();
    },
  );

  it("hides the repository selector for single-repository Projects", async () => {
    vi.mocked(fetchProjects).mockResolvedValueOnce({
      items: [{ id: "single", name: "single-project", repoPaths: ["/repos/api"] }],
    } as any);

    renderLayout("/projects/id/single/repos/%2Frepos%2Fapi/jobs");

    expect(await screen.findByRole("button", { name: "Jobs" })).toHaveAttribute("aria-current", "page");
    expect(screen.queryByLabelText("Repository")).not.toBeInTheDocument();
  });

  it("disables Jobs and Cost when a Project has no repositories", async () => {
    vi.mocked(fetchProjects).mockResolvedValueOnce({
      items: [{ id: "empty", name: "empty-project", repoPaths: [] }],
    } as any);

    renderLayout("/projects/id/empty");

    expect(await screen.findByRole("button", { name: "Jobs" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Cost" })).toBeDisabled();
  });

  it("reveals repository basenames through an accessible disclosure", async () => {
    vi.mocked(fetchProjects).mockResolvedValueOnce({
      items: [{ id: "multi", name: "multi-project", repoPaths: ["/repos/api", "/repos/web"] }],
    } as any);

    renderLayout("/projects/id/multi");

    fireEvent.click(await screen.findByRole("button", { name: "Show repositories in this project" }));
    expect(screen.getAllByText("api").length).toBeGreaterThan(0);
    expect(screen.getAllByText("web").length).toBeGreaterThan(0);
  });

  it("labels the project board tab consistently", async () => {
    vi.mocked(fetchProjects).mockResolvedValueOnce({
      items: [{ id: "multi", name: "multi-project", repoPaths: ["/repos/api"] }],
    } as any);

    renderLayout("/projects/id/multi");

    expect(await screen.findByRole("button", { name: "Board" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Agent Runs" })).not.toBeInTheDocument();
  });

  it("reaches Project settings through the Settings tab", async () => {
    vi.mocked(fetchProjects).mockResolvedValueOnce({
      items: [{ id: "multi", name: "multi-project", repoPaths: ["/repos/api"] }],
    } as any);

    render(
      <MemoryRouter initialEntries={["/projects/id/multi"]}>
        <Routes>
          <Route path="/projects" element={<RepoLayout />}>
            <Route path="id/:projectId" element={<div>Overview</div>} />
            <Route path="id/:projectId/settings" element={<div>Project settings page</div>} />
          </Route>
        </Routes>
      </MemoryRouter>,
    );

    fireEvent.click(await screen.findByRole("button", { name: "Settings" }));
    expect(await screen.findByText("Project settings page")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Project settings" })).not.toBeInTheDocument();
  });

  it("redirects a repository path that is not a member of the active Project", async () => {
    vi.mocked(fetchProjects).mockResolvedValueOnce({
      items: [{
        id: "multi",
        name: "multi-project",
        repoPaths: ["/repos/api"],
      }],
    } as any);

    renderLayout("/projects/id/multi/repos/%2Frepos%2Fother/jobs");

    expect(await screen.findByText("Project board")).toBeInTheDocument();
  });

  it("updates repository navigation from a nested membership save without reloading", async () => {
    vi.mocked(fetchProjects).mockResolvedValueOnce({
      items: [{
        id: "multi",
        name: "multi-project",
        repoPaths: ["/repos/old", "/repos/keep"],
      }],
    } as any);

    render(
      <MemoryRouter initialEntries={["/projects/id/multi/repos/%2Frepos%2Fkeep/jobs"]}>
        <Routes>
          <Route path="/projects" element={<RepoLayout />}>
            <Route path="id/:projectId/repos/:repoPath/jobs" element={<MembershipUpdater />} />
          </Route>
        </Routes>
      </MemoryRouter>,
    );

    expect(await screen.findByRole("option", { name: "old" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Apply membership" }));

    expect(screen.queryByRole("option", { name: "old" })).not.toBeInTheDocument();
    expect(screen.getByRole("option", { name: "new" })).toBeInTheDocument();
  });

  it("lets direct project routes mount while the sidebar list resolves project membership", async () => {
    let resolveProjects!: (value: { items: never[] }) => void;
    vi.mocked(fetchProjects).mockReturnValueOnce(new Promise((resolve) => {
      resolveProjects = resolve;
    }));

    render(
      <MemoryRouter initialEntries={["/projects/id/missing/settings"]}>
        <Routes>
          <Route path="/projects" element={<RepoLayout />}>
            <Route path="id/:projectId/settings" element={<div>Unknown child content</div>} />
          </Route>
        </Routes>
      </MemoryRouter>,
    );

    expect(screen.queryByText("Unknown child content")).not.toBeInTheDocument();
    resolveProjects({ items: [] });
    expect(await screen.findByText("No Projects")).toBeInTheDocument();
    expect(screen.getByText("Unknown child content")).toBeInTheDocument();
  });

  it("adds a newly created Project to the shell before navigating to its child", async () => {
    vi.mocked(fetchProjects).mockResolvedValueOnce({
      items: [{
        id: "seed",
        name: "seed-project",
        repoPaths: ["/repos/seed"],
      }],
    } as any);

    render(
      <MemoryRouter initialEntries={["/projects/id/seed/create-test"]}>
        <Routes>
          <Route path="/projects" element={<RepoLayout />}>
            <Route path="id/:projectId/create-test" element={<ProjectCreator />} />
            <Route path="id/:projectId/settings" element={<div>Created project page</div>} />
          </Route>
        </Routes>
      </MemoryRouter>,
    );

    fireEvent.click(await screen.findByRole("button", { name: "Create and open" }));

    expect(await screen.findByText("Created project page")).toBeInTheDocument();
    expect(screen.getAllByText("created-project")).toHaveLength(2);
  });
});

