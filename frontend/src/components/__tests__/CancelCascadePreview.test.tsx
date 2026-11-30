import { render, screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { fetchCancelPreview } from "../../api/client";
import type { JobGraphNode } from "../../api/types";
import { CancelCascadePreview } from "../CancelCascadePreview";

vi.mock("../../api/client", () => ({
  fetchCancelPreview: vi.fn(),
}));

function node(id: string, title: string | null, depth: number, state = "running"): JobGraphNode {
  return { id, title, state, parentJobId: null, chatId: null, depth, childCount: 0 };
}

beforeEach(() => {
  vi.mocked(fetchCancelPreview).mockReset();
});

describe("CancelCascadePreview", () => {
  it("lists every active descendant that will also be canceled", async () => {
    vi.mocked(fetchCancelPreview).mockResolvedValue({
      rootJobId: "root",
      depthCap: 5,
      cascade: [node("a", "Write tests", 1), node("a1", null, 2, "queued")],
    });
    render(<CancelCascadePreview jobId="root" open />);

    expect(await screen.findByText("2 active child jobs will also be canceled:")).toBeInTheDocument();
    const list = screen.getByRole("list", { name: "Child jobs that will also be canceled" });
    const items = within(list).getAllByRole("listitem");
    expect(items.map((item) => item.textContent)).toEqual(["RunningWrite tests", "Queueda1"]);
    expect(items[1]).toHaveStyle({ paddingLeft: "12px" });
    expect(fetchCancelPreview).toHaveBeenCalledWith("root");
  });

  it("says when no child jobs are affected", async () => {
    vi.mocked(fetchCancelPreview).mockResolvedValue({ rootJobId: "root", depthCap: 5, cascade: [] });
    render(<CancelCascadePreview jobId="root" open />);
    expect(await screen.findByText("No active child jobs will be affected.")).toBeInTheDocument();
  });

  it("warns that children still cascade when the preview fails", async () => {
    vi.mocked(fetchCancelPreview).mockRejectedValue(new Error("boom"));
    render(<CancelCascadePreview jobId="root" open />);
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Couldn't check for child jobs. Any active child jobs will still be canceled with this one.",
    );
  });

  it("does not fetch while the dialog is closed", () => {
    render(<CancelCascadePreview jobId="root" open={false} />);
    expect(fetchCancelPreview).not.toHaveBeenCalled();
  });

  it("does not flash the previous tree when the dialog reopens", async () => {
    vi.mocked(fetchCancelPreview).mockResolvedValueOnce({ rootJobId: "root", depthCap: 5, cascade: [node("a", "Old child", 1)] });
    const { rerender } = render(<CancelCascadePreview jobId="root" open />);
    expect(await screen.findByText("Old child")).toBeInTheDocument();
    rerender(<CancelCascadePreview jobId="root" open={false} />);
    vi.mocked(fetchCancelPreview).mockReturnValueOnce(new Promise(() => {}));
    rerender(<CancelCascadePreview jobId="root" open />);
    expect(screen.queryByText("Old child")).not.toBeInTheDocument();
    expect(screen.getByText("Checking for active child jobs…")).toBeInTheDocument();
  });
});
