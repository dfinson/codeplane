import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { JobGraphTree } from "../JobGraphTree";
import { fetchJobGraph } from "../../api/client";
import type { JobGraphNode, JobGraphResponse } from "../../api/types";

vi.mock("../../api/client", () => ({ fetchJobGraph: vi.fn() }));

const node = (id: string, parentJobId: string | null, extra: Partial<JobGraphNode> = {}): JobGraphNode => ({
  id, title: `Task ${id}`, state: "running", parentJobId, chatId: null, depth: 0, childCount: 0, ...extra,
});

const renderTree = (jobId = "b", refreshKey?: unknown) =>
  render(<MemoryRouter><JobGraphTree jobId={jobId} refreshKey={refreshKey} /></MemoryRouter>);

describe("JobGraphTree", () => {
  beforeEach(() => vi.mocked(fetchJobGraph).mockReset());

  it("nests the whole lineage under its root and marks the current job", async () => {
    vi.mocked(fetchJobGraph).mockResolvedValue({
      rootJobId: "a", depthCap: 5, edges: [],
      nodes: [node("a", null), node("b", "a", { depth: 1 }), node("c", "a", { depth: 1, state: "queued" }), node("d", "b", { depth: 2 })],
    });
    renderTree();
    const tree = await screen.findByRole("list", { name: "Job tree" });
    expect(within(tree).getByRole("link", { name: "Task a" })).toHaveAttribute("href", "/jobs/a");
    expect(within(tree).getByText("Task b (this job)")).toHaveAttribute("aria-current", "page");
    const nodeB = within(tree).getByText("Task b (this job)").closest("li")!;
    expect(within(nodeB).getByRole("link", { name: "Task d" })).toBeInTheDocument();
    expect(within(nodeB).queryByRole("link", { name: "Task c" })).not.toBeInTheDocument();
    expect(screen.getByText("Jobs nest at most 5 levels below the first job.")).toBeInTheDocument();
  });

  it("groups peer notes per direction and states task waits", async () => {
    vi.mocked(fetchJobGraph).mockResolvedValue({
      rootJobId: "a", depthCap: 5,
      nodes: [node("a", null), node("b", "a"), node("c", "a")],
      edges: [
        { kind: "parent", sourceJobId: "a", targetJobId: "b" },
        { kind: "peer_message", sourceJobId: "b", targetJobId: "c", ref: "m1" },
        { kind: "peer_message", sourceJobId: "b", targetJobId: "c", ref: "m2" },
        { kind: "task_dependency", sourceJobId: "b", targetJobId: "c", ref: "t1" },
      ],
    });
    renderTree();
    const links = await screen.findByRole("list", { name: "Links between these jobs" });
    expect(within(links).getAllByRole("listitem").map((item) => item.textContent)).toEqual([
      "Task b sent 2 peer notes to Task c",
      "Task c waits on Task b",
    ]);
  });

  it("links a job's source chat only where it differs from its parent's", async () => {
    vi.mocked(fetchJobGraph).mockResolvedValue({
      rootJobId: "a", depthCap: 5, edges: [],
      nodes: [node("a", null, { chatId: "chat-1" }), node("b", "a", { chatId: "chat-1" }), node("c", "a", { chatId: "chat-2" })],
    });
    renderTree();
    const chats = await screen.findAllByRole("link", { name: "Source chat" });
    expect(chats.map((link) => link.getAttribute("href"))).toEqual(["/chats/chat-1", "/chats/chat-2"]);
  });

  it("says so when the job stands alone", async () => {
    vi.mocked(fetchJobGraph).mockResolvedValue({ rootJobId: "b", depthCap: 5, edges: [], nodes: [node("b", null)] });
    renderTree();
    expect(await screen.findByText("This job has no parent or child jobs.")).toBeInTheDocument();
    expect(screen.queryByRole("list", { name: "Job tree" })).not.toBeInTheDocument();
  });

  it("reports a failed load and recovers on refresh", async () => {
    vi.mocked(fetchJobGraph).mockRejectedValueOnce(new Error("boom"))
      .mockResolvedValueOnce({ rootJobId: "b", depthCap: 5, edges: [], nodes: [node("b", null)] });
    const { rerender } = renderTree("b", 0);
    expect(await screen.findByRole("alert")).toHaveTextContent("Couldn't load the job tree");
    rerender(<MemoryRouter><JobGraphTree jobId="b" refreshKey={1} /></MemoryRouter>);
    expect(await screen.findByText("This job has no parent or child jobs.")).toBeInTheDocument();
  });

  it("ignores a response for a job the panel has moved away from", async () => {
    let resolveFirst: (value: JobGraphResponse) => void = () => {};
    vi.mocked(fetchJobGraph)
      .mockImplementationOnce(() => new Promise((resolve) => { resolveFirst = resolve; }))
      .mockResolvedValueOnce({ rootJobId: "c", depthCap: 5, edges: [], nodes: [node("c", null, { title: "Second" })] });
    const { rerender } = renderTree("b");
    rerender(<MemoryRouter><JobGraphTree jobId="c" /></MemoryRouter>);
    expect(await screen.findByText("This job has no parent or child jobs.")).toBeInTheDocument();
    resolveFirst({ rootJobId: "b", depthCap: 5, edges: [], nodes: [node("b", null), node("x", "b")] });
    await Promise.resolve();
    expect(screen.queryByRole("list", { name: "Job tree" })).not.toBeInTheDocument();
  });
});
