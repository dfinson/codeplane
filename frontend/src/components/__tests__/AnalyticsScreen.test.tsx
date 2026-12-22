import { describe, it, expect, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";

vi.mock("../../api/client", () => ({
  fetchProjects: vi.fn().mockResolvedValue({ items: [] }),
}));
vi.mock("../RepoCost", () => ({
  RepoCost: ({ repo }: { repo: string }) => <div data-testid="repo-cost">{repo}</div>,
}));

import { AnalyticsScreen } from "../AnalyticsScreen";

describe("AnalyticsScreen", () => {
  it("keeps a bookmarked repository filter in the global analytics route", () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={["/analytics?repo=%2Frepos%2Fapi"]}>
          <AnalyticsScreen />
        </MemoryRouter>
      </QueryClientProvider>,
    );

    expect(screen.getAllByTestId("repo-cost").map((el) => el.textContent)).toEqual(["/repos/api"]);
    expect(screen.getByRole("heading", { name: /api analytics/ })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Clear repository filter api" })).toBeInTheDocument();
  });
});
