import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor, within } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useStore } from "./store";
import { App } from "./App";

vi.mock("./api/client", () => ({
  fetchProjects: vi.fn(),
}));

// Mock heavy child components to isolate App shell behavior
vi.mock("./hooks/useSSE", () => ({ useSSE: () => ({ reconnect: vi.fn() }) }));
vi.mock("./components/JobDetailScreen", () => ({
  JobDetailScreen: () => <div data-testid="job-detail">JobDetail</div>,
}));
vi.mock("./components/JobCreationScreen", () => ({
  JobCreationScreen: () => <div data-testid="job-creation">JobCreation</div>,
}));
vi.mock("./components/SettingsScreen", () => ({
  SettingsScreen: () => <div data-testid="settings">Settings</div>,
}));
vi.mock("./components/HistoryScreen", () => ({
  HistoryScreen: () => <div data-testid="history">History</div>,
}));
vi.mock("./components/TerminalDrawer", () => ({
  TerminalDrawer: () => <div data-testid="terminal-drawer" />,
}));
vi.mock("./components/ScopedBoard", () => ({
  ScopedBoard: () => <div data-testid="board">Board</div>,
}));
vi.mock("./components/AnalyticsScreen", () => ({
  AnalyticsScreen: () => <div data-testid="analytics">Analytics</div>,
}));
vi.mock("./components/RecipeDefinitionEditor", () => ({
  RecipeDefinitionEditor: () => <div data-testid="workflows">Workflows</div>,
}));
vi.mock("./hooks/useShellIndicators", () => ({
  useShellIndicators: () => ({ inboxCounts: {}, coordinatorProjects: new Set<string>() }),
}));

import { fetchProjects } from "./api/client";

async function renderApp(route = "/") {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: 30_000 } } });
  let currentPath = "";
  const result = render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[route]}>
        <App />
        <LocationProbe onChange={(p) => { currentPath = p; }} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  await screen.findByTestId("terminal-drawer");
  return { ...result, path: () => currentPath };
}

function LocationProbe({ onChange }: { onChange: (path: string) => void }) {
  const location = useLocation();
  onChange(location.pathname + location.search);
  return null;
}

function openMenu() {
  fireEvent.click(screen.getByLabelText("Open navigation menu"));
  return within(screen.getByRole("dialog"));
}

beforeEach(() => {
  vi.mocked(fetchProjects).mockReset();
  vi.mocked(fetchProjects).mockResolvedValue({ items: [] } as never);
  useStore.setState({
    connectionStatus: "connected",
    terminalDrawerOpen: false,
    terminalSessions: {},
    // Pre-mark SDK catalogue as loaded so initSdksAndModels() is a no-op
    // in these tests (they don't test SDK/model loading and have no API mock).
    sdksLoading: false,
  });
});

describe("App", () => {
  it("renders header with CodePlane branding", async () => {
    await renderApp();
    expect(screen.getByText("CodePlane")).toBeInTheDocument();
  });

  it("renders scoped views and settings in the phone navigation drawer", async () => {
    await renderApp();
    const menu = openMenu();
    for (const label of ["Board", "Inbox", "Agents", "History", "Analytics", "Settings"]) {
      expect(menu.getByText(label)).toBeInTheDocument();
    }
  });

  it("shows connection status from store", async () => {
    useStore.setState({ connectionStatus: "connected" });
    await renderApp();
    expect(screen.getByText("Connected")).toBeInTheDocument();
  });

  it("shows reconnecting status", async () => {
    useStore.setState({ connectionStatus: "reconnecting" });
    await renderApp();
    expect(screen.getByText("Reconnecting\u2026")).toBeInTheDocument();
  });

  it("routes / to the global board", async () => {
    await renderApp("/");
    await waitFor(() => expect(screen.getByTestId("board")).toBeInTheDocument());
  });

  it("routes /jobs/new to JobCreationScreen", async () => {
    await renderApp("/jobs/new");
    await waitFor(() => expect(screen.getByTestId("job-creation")).toBeInTheDocument());
  });

  it("routes /jobs/:jobId to JobDetailScreen", async () => {
    await renderApp("/jobs/job-42");
    await waitFor(() => expect(screen.getByTestId("job-detail")).toBeInTheDocument());
  });

  it("routes /settings to SettingsScreen", async () => {
    await renderApp("/settings");
    await waitFor(() => expect(screen.getByTestId("settings")).toBeInTheDocument());
  });

  it("routes /history to HistoryScreen", async () => {
    await renderApp("/history");
    await waitFor(() => expect(screen.getByTestId("history")).toBeInTheDocument());
  });

  it("routes a project board to the same board component as the global scope", async () => {
    vi.mocked(fetchProjects).mockResolvedValue({ items: [{ id: "proj-1", name: "One", repoPaths: ["/r"] }] } as never);
    await renderApp("/projects/id/proj-1/board");
    await waitFor(() => expect(screen.getByTestId("board")).toBeInTheDocument());
  });

  it("shows project not found instead of an empty board for an unknown project", async () => {
    await renderApp("/projects/id/nope/board");
    expect(await screen.findByRole("heading", { name: "Project not found" })).toBeInTheDocument();
    expect(screen.queryByTestId("board")).not.toBeInTheDocument();
  });

  it("shows a retryable error instead of an empty board when projects fail to load", async () => {
    vi.mocked(fetchProjects).mockRejectedValueOnce(new Error("down"));
    await renderApp("/projects/id/proj-1/board");
    expect(await screen.findByText("Couldn't load this project.")).toBeInTheDocument();
    vi.mocked(fetchProjects).mockResolvedValue({ items: [{ id: "proj-1", name: "One", repoPaths: ["/r"] }] } as never);
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(screen.getByTestId("board")).toBeInTheDocument());
  });

  it("keeps a task deep link on the board so its inspector opens in place", async () => {
    vi.mocked(fetchProjects).mockResolvedValue({ items: [{ id: "proj-1", name: "One", repoPaths: ["/r"] }] } as never);
    const { path } = await renderApp("/projects/id/proj-1/board/task/t-1");
    await waitFor(() => expect(screen.getByTestId("board")).toBeInTheDocument());
    expect(path()).toBe("/projects/id/proj-1/board/task/t-1");
  });

  it.each([
    ["/projects/id/proj-1", "/projects/id/proj-1/board"],
    ["/projects/id/proj-1?repo=r%2Fa", "/projects/id/proj-1/board?repo=r%2Fa"],
  ])("opens the project root %s on its board", async (from, to) => {
    const { path } = await renderApp(from);
    await waitFor(() => expect(path()).toBe(to));
  });

  it.each(["/chats/c-1", "/recipes/def-1", "/projects/id/proj-1/chats/c-1", "/projects/id/proj-1/repos/r%2Fa/jobs"])(
    "treats retired route %s as not found",
    async (route) => {
      await renderApp(route);
      expect(await screen.findByRole("heading", { name: "Page not found" })).toBeInTheDocument();
    },
  );

  it("renders a not-found page for unknown routes", async () => {
    await renderApp("/no-such-page");
    expect(await screen.findByRole("heading", { name: "Page not found" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Go to Jobs" })).toHaveAttribute("href", "/");
  });

  it("toggles terminal drawer on button click", async () => {
    await renderApp();
    openMenu().getByText("Terminal").closest("button")!.click();
    expect(useStore.getState().terminalDrawerOpen).toBe(true);
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    openMenu().getByText("Terminal").closest("button")!.click();
    expect(useStore.getState().terminalDrawerOpen).toBe(false);
  });

  it("toggles terminal drawer on Ctrl+` shortcut", async () => {
    await renderApp();
    expect(useStore.getState().terminalDrawerOpen).toBe(false);
    fireEvent.keyDown(document, { key: "`", ctrlKey: true });
    expect(useStore.getState().terminalDrawerOpen).toBe(true);
  });

  it("renders terminal drawer component", async () => {
    await renderApp();
    expect(screen.getByTestId("terminal-drawer")).toBeInTheDocument();
  });

  it("shows session count in terminal button title", async () => {
    useStore.setState({
      terminalSessions: { s1: {} as never, s2: {} as never },
    });
    await renderApp();
    expect(openMenu().getByText("2")).toBeInTheDocument();
  });
});
