import { describe, it, expect, vi } from "vitest";
import { fireEvent, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";
import { renderWithQuery } from "../../test/renderWithQuery";

vi.mock("../JobDetailScreen", () => ({
  JobDetailScreen: ({ embeddedJobId }: { embeddedJobId?: string }) => <p>embedded view of {embeddedJobId}</p>,
}));

import { JobInspector } from "../JobInspector";

function LocationProbe() {
  const { pathname, search } = useLocation();
  return <output aria-label="location">{pathname + search}</output>;
}

describe("JobInspector", () => {
  it("renders nothing without an inspect parameter", () => {
    renderWithQuery(<MemoryRouter initialEntries={["/?q=x"]}><JobInspector /></MemoryRouter>);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("shows the embedded job view and closes without dropping board filters", async () => {
    renderWithQuery(
      <MemoryRouter initialEntries={["/projects/id/p1/board?q=fix&inspect=job-1&sort=alpha"]}>
        <JobInspector />
        <LocationProbe />
      </MemoryRouter>,
    );

    expect(await screen.findByText("embedded view of job-1")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Open full page/ })).toHaveAttribute("href", "/jobs/job-1");

    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(screen.getByLabelText("location")).toHaveTextContent("/projects/id/p1/board?q=fix&sort=alpha");
  });
});
