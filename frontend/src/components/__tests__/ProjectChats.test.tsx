/* eslint-disable @typescript-eslint/no-explicit-any */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useNavigate } from "react-router-dom";

vi.mock("../../api/client", () => ({
  attachChatToChain: vi.fn(),
  createChat: vi.fn(),
  detachChatFromChain: vi.fn(),
  fetchChatJobs: vi.fn(),
  fetchChatMessages: vi.fn(),
  fetchChats: vi.fn(),
  fetchProjectTaskLinks: vi.fn(),
  fetchProjects: vi.fn(),
  launchJobFromChat: vi.fn(),
  sendChatTurn: vi.fn(),
}));

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn() },
}));

import {
  attachChatToChain,
  createChat,
  detachChatFromChain,
  fetchChatJobs,
  fetchChatMessages,
  fetchChats,
  fetchProjectTaskLinks,
  fetchProjects,
  launchJobFromChat,
  sendChatTurn,
} from "../../api/client";
import { ProjectChats } from "../ProjectChats";
import { useStore } from "../../store";

const chat = {
  id: "chat-1",
  projectId: "project-1",
  title: "Architecture",
  createdAt: "2026-08-17T10:00:00Z",
  lastMessageAt: "2026-08-17T10:00:00Z",
  status: "open",
  taskLinkId: null,
};

function renderChats() {
  return render(
    <MemoryRouter initialEntries={["/projects/id/project-1/chats/chat-1"]}>
      <Routes>
        <Route path="/projects/id/:projectId/chats/:chatId" element={<ProjectChats />} />
        <Route path="/jobs/:jobId" element={<div data-testid="job-route" />} />
      </Routes>
    </MemoryRouter>,
  );
}

function renderChatsAt(path: string) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="/chats/:chatId" element={<ProjectChats />} />
        <Route path="/projects/id/:projectId/chats/:chatId" element={<ProjectChats />} />
        <Route path="/jobs/:jobId" element={<div data-testid="job-route" />} />
      </Routes>
    </MemoryRouter>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  useStore.setState({ jobs: {} });
  vi.mocked(fetchChats).mockResolvedValue({ items: [chat] } as any);
  vi.mocked(fetchProjects).mockResolvedValue({
    items: [{ id: "project-1", name: "Payments", repoPaths: ["/repo/payments"] }],
  } as any);
  vi.mocked(fetchChatMessages).mockResolvedValue([]);
  vi.mocked(fetchChatJobs).mockResolvedValue([]);
  vi.mocked(fetchProjectTaskLinks).mockResolvedValue({
    items: [{
      id: "task-1",
      projectId: "project-1",
      repoPath: "/repo/payments",
      storyNodeId: "5-2-launch",
      dependsOn: [],
      jobId: null,
      trackerTicketRef: null,
      promptOverride: null,
      epicId: "5",
      state: "ready",
      trackerLinkId: null,
      createdAt: "2026-08-17T10:00:00Z",
      updatedAt: "2026-08-17T10:00:00Z",
    }],
  } as any);
});

describe("ProjectChats", () => {
  it("lists jobs launched from the selected chat and links to them", async () => {
    vi.mocked(fetchChatJobs).mockResolvedValue([
      { id: "job-9", title: "Implement launch", state: "running", chatId: "chat-1" },
      { id: "job-x", title: "Foreign job", state: "running", chatId: "chat-2" },
    ] as any);
    renderChats();
    const section = await screen.findByRole("region", { name: "Jobs launched from this chat" });
    const link = await within(section).findByRole("link", { name: "Implement launch" });
    expect(link).toHaveAttribute("href", "/jobs/job-9");
    expect(within(section).getByText("running")).toBeInTheDocument();
    expect(within(section).queryByText("Foreign job")).not.toBeInTheDocument();
    expect(fetchChatJobs).toHaveBeenCalledWith("chat-1");
  });

  it("shows an empty state and retries after a launched-jobs load failure", async () => {
    vi.mocked(fetchChatJobs).mockRejectedValueOnce(new Error("boom")).mockResolvedValueOnce([]);
    renderChats();
    const section = await screen.findByRole("region", { name: "Jobs launched from this chat" });
    await within(section).findByText("Failed to load jobs launched from this chat.");
    fireEvent.click(within(section).getByRole("button", { name: "Retry" }));
    expect(await within(section).findByText("No jobs launched from this chat yet.")).toBeInTheDocument();
  });

  it("shows live job state from the store for launched jobs", async () => {
    vi.mocked(fetchChatJobs).mockResolvedValue([
      { id: "job-9", title: "Implement launch", state: "running", chatId: "chat-1", updatedAt: "2026-08-17T10:00:00Z" },
    ] as any);
    renderChats();
    const section = await screen.findByRole("region", { name: "Jobs launched from this chat" });
    await within(section).findByText("running");
    act(() => {
      useStore.setState((state) => ({
        jobs: { ...state.jobs, "job-9": { ...state.jobs["job-9"]!, state: "completed", updatedAt: "2026-08-17T10:05:00Z" } },
      }));
    });
    expect(await within(section).findByText("completed")).toBeInTheDocument();
    expect(within(section).queryByText("running")).not.toBeInTheDocument();
  });

  it("ignores a launched-jobs response for a Chat that is no longer selected", async () => {
    const other = { ...chat, id: "chat-2", title: "Other conversation" };
    vi.mocked(fetchChats).mockResolvedValue({ items: [chat, other] } as any);
    let resolveFirst!: (jobs: any[]) => void;
    let resolveSecond!: (jobs: any[]) => void;
    vi.mocked(fetchChatJobs).mockImplementation((id) => new Promise((resolve) => {
      if (id === "chat-1") resolveFirst = resolve;
      else resolveSecond = resolve;
    }) as any);
    renderChats();
    await waitFor(() => expect(fetchChatJobs).toHaveBeenCalledWith("chat-1"));
    fireEvent.click(await screen.findByRole("link", { name: /Other conversation/i }));
    await waitFor(() => expect(fetchChatJobs).toHaveBeenCalledWith("chat-2"));
    await act(async () => {
      resolveSecond([{ id: "job-b", title: "Second chat job", state: "running", chatId: "chat-2" }]);
    });
    await act(async () => {
      resolveFirst([{ id: "job-a", title: "First chat job", state: "running", chatId: "chat-1" }]);
    });
    const section = screen.getByRole("region", { name: "Jobs launched from this chat" });
    expect(within(section).getByRole("link", { name: "Second chat job" })).toBeInTheDocument();
    expect(within(section).queryByText("First chat job")).not.toBeInTheDocument();
  });
  it.each([false, true])("reconciles a submitted draft after returning before completion, newer edit=%s", async (newerEdit) => {
    const other = { ...chat, id: "chat-2", title: "Other conversation" };
    vi.mocked(fetchChats).mockResolvedValue({ items: [chat, other] });
    let finish!: (value: Awaited<ReturnType<typeof sendChatTurn>>) => void;
    const pending = new Promise<Awaited<ReturnType<typeof sendChatTurn>>>((resolve) => { finish = resolve; });
    vi.mocked(sendChatTurn).mockReturnValueOnce(pending);
    renderChats();
    const first = await screen.findByPlaceholderText("Write a message…");
    await waitFor(() => expect(first).toBeEnabled());
    fireEvent.change(first, { target: { value: "Submitted draft" } });
    fireEvent.click(screen.getByRole("button", { name: "Send message" }));
    await waitFor(() => expect(sendChatTurn).toHaveBeenCalledWith("chat-1", "Submitted draft"));
    fireEvent.click(screen.getByRole("link", { name: /Other conversation/i }));
    await screen.findByRole("heading", { name: "Other conversation" });
    fireEvent.click(screen.getByRole("link", { name: /Architecture/i }));
    await screen.findByRole("heading", { name: "Architecture" });
    const returned = screen.getByPlaceholderText("Write a message…");
    await waitFor(() => expect(returned).toBeEnabled());
    expect(returned).toHaveValue("Submitted draft");
    if (newerEdit) {
      fireEvent.change(returned, { target: { value: "Newer edit" } });
      fireEvent.change(returned, { target: { value: "Submitted draft" } });
    }
    await act(async () => {
      finish({
        userMessage: { id: "sent-1", chatId: "chat-1", role: "user", content: "Submitted draft", createdAt: chat.createdAt },
        assistantMessage: { id: "reply-1", chatId: "chat-1", role: "assistant", content: "Old assistant reply", createdAt: chat.createdAt },
        state: "assistant", error: null,
      });
      await pending;
    });
    expect(returned).toHaveValue(newerEdit ? "Submitted draft" : "");
    expect(screen.queryByText("Old assistant reply")).not.toBeInTheDocument();
    expect(screen.queryByText("Assistant replied")).not.toBeInTheDocument();
  });

  it("does not let a delayed attachment replace the newly selected Chat", async () => {
    const other = { ...chat, id: "chat-2", title: "Other conversation" };
    vi.mocked(fetchChats).mockResolvedValue({ items: [chat, other] });
    let finish!: (value: Awaited<ReturnType<typeof attachChatToChain>>) => void;
    const pending = new Promise<Awaited<ReturnType<typeof attachChatToChain>>>((resolve) => { finish = resolve; });
    vi.mocked(attachChatToChain).mockReturnValueOnce(pending);
    renderChats();
    await screen.findByRole("button", { name: /Attach chain/i });
    fireEvent.change(screen.getByLabelText("Task Recipe chain"), { target: { value: "task-1" } });
    fireEvent.click(screen.getByRole("button", { name: /Attach chain/i }));
    fireEvent.click(screen.getByRole("link", { name: /Other conversation/i }));
    await screen.findByRole("heading", { name: "Other conversation" });
    await act(async () => { finish({ ...chat, taskLinkId: "task-1" }); await pending; });
    expect(screen.getByRole("heading", { name: "Other conversation" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Detach chain/i })).not.toBeInTheDocument();
    expect(screen.getByLabelText("Task Recipe chain")).toHaveValue("");
  });

  it("does not apply a failed send's delayed history recovery to another Chat", async () => {
    const other = { ...chat, id: "chat-2", title: "Other conversation" };
    vi.mocked(fetchChats).mockResolvedValue({ items: [chat, other] });
    let finish!: (value: Awaited<ReturnType<typeof fetchChatMessages>>) => void;
    const pending = new Promise<Awaited<ReturnType<typeof fetchChatMessages>>>((resolve) => { finish = resolve; });
    let reads = 0;
    vi.mocked(fetchChatMessages).mockImplementation(async (id) => {
      if (id === "chat-1" && ++reads > 1) return pending;
      return [];
    });
    vi.mocked(sendChatTurn).mockRejectedValueOnce(new Error("Old request failed"));
    renderChats();
    const input = await screen.findByPlaceholderText("Write a message…");
    await waitFor(() => expect(input).toBeEnabled());
    fireEvent.change(input, { target: { value: "For the first Chat" } });
    fireEvent.click(screen.getByRole("button", { name: "Send message" }));
    await waitFor(() => expect(reads).toBe(2));
    fireEvent.click(screen.getByRole("link", { name: /Other conversation/i }));
    await screen.findByRole("heading", { name: "Other conversation" });
    await act(async () => { finish([]); await pending; });
    expect(screen.queryByText("Old request failed")).not.toBeInTheDocument();
    expect(screen.getByPlaceholderText("Write a message…")).toHaveValue("");
    expect(screen.getByRole("button", { name: "Send message" })).toBeEnabled();
  });

  it("keeps unsent drafts scoped to their exact Chat", async () => {
    const other = { ...chat, id: "chat-2", title: "Other conversation" };
    vi.mocked(fetchChats).mockResolvedValue({ items: [chat, other] });
    renderChats();
    const first = await screen.findByPlaceholderText("Write a message…");
    await waitFor(() => expect(first).toBeEnabled());
    fireEvent.change(first, { target: { value: "First draft" } });
    fireEvent.click(screen.getByRole("link", { name: /Other conversation/i }));
    await screen.findByRole("heading", { name: "Other conversation" });
    const second = screen.getByPlaceholderText("Write a message…");
    await waitFor(() => expect(second).toBeEnabled());
    expect(second).toHaveValue("");
    fireEvent.change(second, { target: { value: "Second draft" } });
    fireEvent.click(screen.getByRole("link", { name: /Architecture/i }));
    await screen.findByRole("heading", { name: "Architecture" });
    expect(screen.getByPlaceholderText("Write a message…")).toHaveValue("First draft");
  });

  it("retries a failed read without sending another conversation command", async () => {
    vi.mocked(fetchChatMessages).mockRejectedValueOnce(new Error("Messages unavailable"));
    renderChats();
    expect(await screen.findByText("Messages unavailable")).toBeInTheDocument();
    expect(screen.queryByText("No messages yet.")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Retry loading messages" }));
    expect(await screen.findByText("No messages yet.")).toBeInTheDocument();
    expect(sendChatTurn).not.toHaveBeenCalled();
    expect(launchJobFromChat).not.toHaveBeenCalled();
  });

  it("disables Start until a chat title is entered", async () => {
    renderChats();
    const start = await screen.findByRole("button", { name: "Start" });
    expect(start).toBeDisabled();
    fireEvent.change(screen.getByPlaceholderText("New chat title"), { target: { value: "Plan" } });
    expect(start).toBeEnabled();
  });

  it("loads a deep-linked Chat within its owning Project", async () => {
    renderChats();

    expect(await screen.findAllByText("Architecture")).toHaveLength(2);
    expect(fetchChats).toHaveBeenCalledWith("project-1");
    expect(fetchChatMessages).toHaveBeenCalledWith("chat-1");
    // The Project shell already names and scopes the Project, so the page repeats neither.
    expect(screen.queryByLabelText("Chat Project")).not.toBeInTheDocument();
    expect(screen.queryByRole("heading", { level: 1 })).not.toBeInTheDocument();
  });

  it("keeps the send status live region mounted while idle", async () => {
    renderChats();

    await screen.findByLabelText("Message");
    const status = screen.getByTestId("send-status");
    expect(status).toHaveAttribute("aria-live", "polite");
    expect(status).toBeEmptyDOMElement();
  });

  it("starts a Chat in the current Project without asking for one", async () => {
    vi.mocked(createChat).mockResolvedValue({ ...chat, id: "chat-new", title: "Plan" } as any);
    renderChats();

    fireEvent.change(await screen.findByPlaceholderText("New chat title"), { target: { value: "Plan" } });
    fireEvent.click(screen.getByRole("button", { name: "Start" }));

    await waitFor(() => expect(createChat).toHaveBeenCalledWith({ title: "Plan", projectId: "project-1" }));
  });

  it("offers the Project picker and a single page heading on the global Chats page", async () => {
    renderChatsAt("/chats/chat-1");

    expect(await screen.findByLabelText("Chat Project")).toBeInTheDocument();
    expect(screen.getAllByRole("heading", { level: 1 }).map((heading) => heading.textContent)).toEqual(["Chats"]);
  });

  it("renders assistant markdown and relative message times", async () => {
    vi.mocked(fetchChatMessages).mockResolvedValue([
      { id: "m-1", chatId: "chat-1", role: "assistant", content: "Use **the queue**.", createdAt: "2026-08-17T10:01:00Z" },
    ] as any);
    renderChats();

    const strong = await screen.findByText("the queue");
    expect(strong.tagName).toBe("STRONG");
    expect(screen.queryByText(/\*\*/)).not.toBeInTheDocument();
    const time = document.querySelector('time[datetime="2026-08-17T10:01:00Z"]');
    expect(time).toHaveAttribute("title");
    expect(time?.textContent).toMatch(/ago|just now/);
  });

  it("sends on Enter and keeps Shift+Enter for a newline", async () => {
    vi.mocked(sendChatTurn).mockResolvedValue({
      userMessage: { id: "message-1", chatId: "chat-1", role: "user", content: "Hi", createdAt: "2026-08-17T10:01:00Z" },
      assistantMessage: null,
      state: "assistant",
      error: null,
    } as any);
    renderChats();

    const input = await screen.findByPlaceholderText("Write a message…");
    fireEvent.change(input, { target: { value: "Hi" } });
    fireEvent.keyDown(input, { key: "Enter", shiftKey: true });
    expect(sendChatTurn).not.toHaveBeenCalled();
    fireEvent.keyDown(input, { key: "Enter" });
    await waitFor(() => expect(sendChatTurn).toHaveBeenCalledWith("chat-1", "Hi"));
  });

  it("renders the persisted assistant response after sending", async () => {
    vi.mocked(sendChatTurn).mockResolvedValue({
      userMessage: {
        id: "message-1",
        chatId: "chat-1",
        role: "user",
        content: "What should we do?",
        createdAt: "2026-08-17T10:01:00Z",
      },
      assistantMessage: {
        id: "message-2",
        chatId: "chat-1",
        role: "assistant",
        content: "Compare the tradeoffs first.",
        createdAt: "2026-08-17T10:01:01Z",
      },
      state: "assistant",
      error: null,
    });
    renderChats();

    const input = await screen.findByPlaceholderText("Write a message…");
    fireEvent.change(input, { target: { value: "What should we do?" } });
    fireEvent.click(screen.getByRole("button", { name: "Send message" }));

    expect(await screen.findByText("Compare the tradeoffs first.")).toBeInTheDocument();
    expect(screen.getByText("Assistant replied")).toBeInTheDocument();
  });

  it("shows an explicit assistant failure and keeps the draft for retry", async () => {
    vi.mocked(sendChatTurn).mockResolvedValue({
      userMessage: {
        id: "message-1",
        chatId: "chat-1",
        role: "user",
        content: "Try this",
        createdAt: "2026-08-17T10:01:00Z",
      },
      assistantMessage: null,
      state: "error",
      error: "Assistant unavailable",
    });
    renderChats();

    const input = await screen.findByPlaceholderText("Write a message…");
    fireEvent.change(input, { target: { value: "Try this" } });
    fireEvent.click(screen.getByRole("button", { name: "Send message" }));

    expect(await screen.findByText("Assistant unavailable")).toBeInTheDocument();
    await waitFor(() => expect(input).toHaveValue("Try this"));
  });

  it("preselects a single-repository Project and launches a Job from the Chat", async () => {
    vi.mocked(launchJobFromChat).mockResolvedValue({ id: "job-1" } as any);
    renderChats();

    const launch = await screen.findByRole("button", { name: /Launch Job/i });
    expect(screen.getByLabelText("Repository for launched Job")).toHaveValue("/repo/payments");
    expect(launch).toBeEnabled();
    fireEvent.click(launch);

    await waitFor(() => {
      expect(launchJobFromChat).toHaveBeenCalledWith("chat-1", { repo: "/repo/payments" });
    });
    expect(await screen.findByTestId("job-route")).toBeInTheDocument();
  });

  it("attaches and detaches the selected Task Recipe chain", async () => {
    vi.mocked(attachChatToChain).mockResolvedValue({ ...chat, taskLinkId: "task-1" } as any);
    vi.mocked(detachChatFromChain).mockResolvedValue(chat as any);
    renderChats();

    await screen.findByRole("button", { name: /Attach chain/i });
    fireEvent.change(screen.getByLabelText("Task Recipe chain"), {
      target: { value: "task-1" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Attach chain/i }));

    await waitFor(() => expect(attachChatToChain).toHaveBeenCalledWith("chat-1", "task-1"));
    fireEvent.click(screen.getByRole("button", { name: /Detach chain/i }));
    await waitFor(() => expect(detachChatFromChain).toHaveBeenCalledWith("chat-1"));
  });

  it("labels repositories with the same folder name by their full path", async () => {
    vi.mocked(fetchProjects).mockResolvedValue({
      items: [{ id: "project-1", name: "Payments", repoPaths: ["/team-a/payments", "/team-b/payments", "/repo/ledger"] }],
    } as any);
    renderChats();

    const select = await screen.findByLabelText("Repository for launched Job");
    const labels = within(select).getAllByRole("option").map((option) => option.textContent);
    expect(labels).toEqual(expect.arrayContaining(["/team-a/payments", "/team-b/payments", "ledger"]));
  });

  it("drops the open conversation when the route no longer names a Chat", async () => {
    vi.mocked(fetchChatMessages).mockResolvedValue([
      { id: "m-1", chatId: "chat-1", role: "assistant", content: "# Summary\n\nDone.", createdAt: "2026-08-17T10:01:00Z" },
    ] as any);
    function Leave() {
      const navigate = useNavigate();
      return <button type="button" onClick={() => navigate("/chats")}>Leave</button>;
    }
    render(
      <MemoryRouter initialEntries={["/chats/chat-1"]}>
        <Leave />
        <Routes>
          <Route path="/chats" element={<ProjectChats />} />
          <Route path="/chats/:chatId" element={<ProjectChats />} />
        </Routes>
      </MemoryRouter>,
    );

    expect(await screen.findByRole("heading", { level: 2, name: "Architecture" })).toBeInTheDocument();
    // Assistant headings sit below the page and conversation headings.
    expect(await screen.findByRole("heading", { level: 3, name: "Summary" })).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Leave" }));
    await waitFor(() => expect(screen.queryByRole("heading", { level: 2, name: "Architecture" })).not.toBeInTheDocument());
    expect(screen.queryByText("Done.")).not.toBeInTheDocument();
  });

  it("exposes scoped actions for an unscoped Chat after explicit Project selection", async () => {
    const unscoped = { ...chat, projectId: null };
    vi.mocked(fetchChats).mockResolvedValue({ items: [unscoped] } as any);
    vi.mocked(launchJobFromChat).mockResolvedValue({ id: "job-1" } as any);

    renderChatsAt("/chats/chat-1");

    const projectSelect = await screen.findByLabelText("Project for Chat action");
    expect(screen.getByRole("button", { name: /Launch Job/i })).toBeDisabled();
    expect(screen.getByRole("button", { name: /Attach chain/i })).toBeDisabled();

    fireEvent.change(projectSelect, { target: { value: "project-1" } });
    await waitFor(() =>
      expect(fetchProjectTaskLinks).toHaveBeenCalledWith("project-1"),
    );
    fireEvent.change(screen.getByLabelText("Repository for launched Job"), {
      target: { value: "/repo/payments" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Launch Job/i }));

    await waitFor(() =>
      expect(launchJobFromChat).toHaveBeenCalledWith("chat-1", {
        repo: "/repo/payments",
      }),
    );
    expect(await screen.findByTestId("job-route")).toBeInTheDocument();
  });

  it("ignores a stale message fetch after selecting another Chat", async () => {
    const chatTwo = {
      ...chat,
      id: "chat-2",
      title: "Second chat",
    };
    vi.mocked(fetchChats).mockResolvedValue({ items: [chat, chatTwo] } as any);
    let resolveFirst!: (messages: any[]) => void;
    vi.mocked(fetchChatMessages).mockImplementation((id) => {
      if (id === "chat-1") {
        return new Promise((resolve) => {
          resolveFirst = resolve;
        });
      }
      return Promise.resolve([{
        id: "new-message",
        chatId: "chat-2",
        role: "user",
        content: "Current selection",
        createdAt: "2026-08-17T10:01:00Z",
      }] as any);
    });

    renderChats();
    await screen.findByText("Second chat");
    fireEvent.click(screen.getByRole("link", { name: /Second chat/i }));
    expect(await screen.findByText("Current selection")).toBeInTheDocument();

    await act(async () => {
      resolveFirst([{
        id: "stale-message",
        chatId: "chat-1",
        role: "user",
        content: "Stale selection",
        createdAt: "2026-08-17T10:00:00Z",
      }]);
    });

    expect(screen.queryByText("Stale selection")).not.toBeInTheDocument();
    expect(screen.getByText("Current selection")).toBeInTheDocument();
  });
});
