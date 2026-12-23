import { describe, it, expect, vi } from "vitest";
import { fireEvent, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";
import { renderWithQuery } from "../../test/renderWithQuery";

vi.mock("../../api/client", () => ({
  fetchProjects: vi.fn().mockResolvedValue({ items: [{ id: "p1", name: "One", repoPaths: ["/repos/a"] }] }),
}));
vi.mock("../CreateProjectDialog", () => ({ CreateProjectDialog: () => null }));

import { ScopeNav } from "../ScopeNav";

function LocationProbe() {
  const { pathname } = useLocation();
  return <output aria-label="location">{pathname}</output>;
}

function renderAt(path: string, onNavigate = vi.fn()) {
  renderWithQuery(
    <MemoryRouter initialEntries={[path]}>
      <ScopeNav onNavigate={onNavigate} inboxCounts={{ "": 3, p1: 2 }} />
      <LocationProbe />
    </MemoryRouter>,
  );
  return onNavigate;
}

describe("ScopeNav", () => {
  it("links each view within the current project and marks the active one", async () => {
    renderAt("/projects/id/p1/history");
    const views = screen.getByRole("navigation", { name: "Views" });
    const board = await waitFor(() => views.querySelector('a[href="/projects/id/p1/board"]'));
    expect(board).not.toBeNull();
    expect(screen.getByRole("link", { name: "History" })).toHaveAttribute("aria-current", "page");
    expect(screen.getByRole("link", { name: /Inbox/ })).toHaveTextContent("2");
  });

  it("switches scope while keeping the current view", async () => {
    const onNavigate = renderAt("/projects/id/p1/analytics");
    const allProjects = screen.getByRole("link", { name: /All projects/ });
    expect(allProjects).toHaveAttribute("href", "/analytics");
    expect(allProjects).toHaveTextContent("3");

    const project = await screen.findByRole("link", { name: /^One(?! settings)/ });
    expect(project).toHaveAttribute("href", "/projects/id/p1/analytics");
    expect(project).toHaveAttribute("aria-current", "page");

    fireEvent.click(allProjects);
    expect(screen.getByLabelText("location")).toHaveTextContent("/analytics");
    expect(onNavigate).toHaveBeenCalledTimes(1);
  });

  it("sends non-scoped pages to the board of the chosen scope", async () => {
    renderAt("/settings");
    expect(screen.getByRole("link", { name: /All projects/ })).toHaveAttribute("href", "/");
    expect(await screen.findByRole("link", { name: /^One(?! settings)/ })).toHaveAttribute("href", "/projects/id/p1/board");
  });
});
