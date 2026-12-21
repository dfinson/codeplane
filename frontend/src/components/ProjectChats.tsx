import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { AlertCircle, ArrowLeft, CheckCircle2, Link2, MessageSquare, Play, Send, Unlink } from "lucide-react";
import { toast } from "sonner";
import { useShallow } from "zustand/react/shallow";
import { useStore, beginJobRead } from "../store";
import { selectChatJobVersion } from "../store/selectors";
import type { JobSummary } from "../store";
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
} from "../api/client";
import type { Chat, ChatMessage, ProjectResponse, TaskLinkResponse } from "../api/types";
import { Button } from "./ui/button";
import { Input } from "./ui/input";
import { Spinner } from "./ui/spinner";
import { Textarea } from "./ui/textarea";
import { selectClassName } from "./ui/select";
import { AgentMarkdown } from "./AgentMarkdown";
import { cn } from "../lib/utils";
import { formatDateTime, timeAgo } from "../lib/time";
import { pathBasename } from "../lib/paths";

type SendState = "idle" | "sending" | "awaiting-assistant" | "assistant" | "error";
type ChatAction = "idle" | "launching" | "attaching" | "detaching";

export function ProjectChats() {
  const { projectId, chatId } = useParams<{ projectId?: string; chatId?: string }>();
  const navigate = useNavigate();
  const [projects, setProjects] = useState<ProjectResponse[]>([]);
  const [chats, setChats] = useState<Chat[]>([]);
  const [selected, setSelected] = useState<Chat | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [taskLinks, setTaskLinks] = useState<TaskLinkResponse[]>([]);
  const [newChatProjectId, setNewChatProjectId] = useState(projectId ?? "");
  const [title, setTitle] = useState("");
  const [message, setMessage] = useState("");
  const [loading, setLoading] = useState(true);
  const [listError, setListError] = useState<string | null>(null);
  const [reload, setReload] = useState(0);
  const [messagesLoading, setMessagesLoading] = useState(false);
  const [messagesError, setMessagesError] = useState<string | null>(null);
  const [launchedJobIds, setLaunchedJobIds] = useState<string[]>([]);
  const launchedJobs = useStore(useShallow((state) => launchedJobIds.flatMap((id) => state.jobs[id] ? [state.jobs[id]] : [])));
  const [launchedJobsState, setLaunchedJobsState] = useState<"loading" | "ready" | "error">("loading");
  const [sendState, setSendState] = useState<SendState>("idle");
  const [sendError, setSendError] = useState<string | null>(null);
  const [launchRepo, setLaunchRepo] = useState("");
  const [actionProjectId, setActionProjectId] = useState(projectId ?? "");
  const [chainTaskLinkId, setChainTaskLinkId] = useState("");
  const [chatAction, setChatAction] = useState<ChatAction>("idle");
  const [actionError, setActionError] = useState<string | null>(null);
  const selectionRequest = useRef(0);
  const listRequest = useRef(0);
  const taskLinksRequest = useRef(0);
  const actionRequest = useRef(0);
  const sendRequest = useRef(0);
  const messageReadRequest = useRef(0);
  const createRequest = useRef(0);
  const activeChatId = useRef<string | null>(null);
  const messagesScrollRef = useRef<HTMLDivElement>(null);
  const messagesContentRef = useRef<HTMLDivElement>(null);
  const drafts = useRef(new Map<string, { text: string; version: number }>());
  const draftGeneration = useRef(0);
  const invalidateSelection = useCallback(() => {
    selectionRequest.current += 1;
    actionRequest.current += 1;
    sendRequest.current += 1;
    messageReadRequest.current += 1;
    createRequest.current += 1;
    activeChatId.current = null;
  }, []);

  useEffect(() => setNewChatProjectId(projectId ?? ""), [projectId]);

  const loadMessages = useCallback(async (chat: Chat, request: number) => {
    const readRequest = ++messageReadRequest.current;
    const isCurrent = () => selectionRequest.current === request && messageReadRequest.current === readRequest;
    setMessagesLoading(true);
    setMessagesError(null);
    try {
      const nextMessages = await fetchChatMessages(chat.id);
      if (nextMessages.some((item) => item.chatId !== chat.id)) throw new Error("Response belongs to another Chat.");
      if (isCurrent()) setMessages(nextMessages);
    } catch (error) {
      if (isCurrent()) setMessagesError(error instanceof Error ? error.message : String(error));
    } finally {
      if (isCurrent()) setMessagesLoading(false);
    }
  }, []);

  const loadLaunchedJobs = useCallback(async (chat: Chat, request: number, quiet = false) => {
    const isCurrent = () => selectionRequest.current === request;
    if (!quiet) {
      setLaunchedJobIds([]);
      setLaunchedJobsState("loading");
    }
    try {
      const readSeq = beginJobRead();
      const jobs = (await fetchChatJobs(chat.id)).filter((job) => job.chatId === chat.id);
      if (!isCurrent()) return;
      // Live job state arrives through SSE into the store, so the list reads it from there.
      useStore.getState().upsertJobs(jobs as JobSummary[], readSeq);
      setLaunchedJobIds(jobs.map((job) => job.id));
      setLaunchedJobsState("ready");
    } catch {
      // A background refresh keeps the list it already shows.
      if (isCurrent() && !quiet) setLaunchedJobsState("error");
    }
  }, []);

  const chatJobVersion = useStore(selectChatJobVersion(selected?.id));
  const seenChatJobVersion = useRef<{ chatId: string | null; version: number }>({ chatId: null, version: 0 });
  useEffect(() => {
    const seen = seenChatJobVersion.current;
    seenChatJobVersion.current = { chatId: selected?.id ?? null, version: chatJobVersion };
    // Selecting a Chat already loads its Jobs, so only a version change on the same Chat refetches.
    if (!selected || seen.chatId !== selected.id || seen.version === chatJobVersion) return;
    void loadLaunchedJobs(selected, selectionRequest.current, true);
  }, [chatJobVersion, loadLaunchedJobs, selected]);

  const selectChat = useCallback(async (chat: Chat) => {
    const request = ++selectionRequest.current;
    activeChatId.current = chat.id;
    actionRequest.current += 1;
    sendRequest.current += 1;
    setSelected(chat);
    setMessages([]);
    setMessage(drafts.current.get(chat.id)?.text ?? "");
    setSendState("idle");
    setSendError(null);
    setLaunchRepo("");
    setActionProjectId(chat.projectId ?? "");
    setChainTaskLinkId(chat.taskLinkId ?? "");
    setActionError(null);
    setChatAction("idle");
    await Promise.all([loadMessages(chat, request), loadLaunchedJobs(chat, request)]);
  }, [loadLaunchedJobs, loadMessages]);

  useEffect(() => {
    let cancelled = false;
    const request = ++listRequest.current;
    invalidateSelection();
    setLoading(true);
    setListError(null);
    setChats([]);
    setProjects([]);
    setSelected(null);
    setMessages([]);
    setLaunchedJobIds([]);
    setTaskLinks([]);
    Promise.all([fetchChats(projectId), fetchProjects()])
      .then(([chatResponse, projectResponse]) => {
        if (cancelled || listRequest.current !== request) return;
        setChats(chatResponse.items);
        setProjects(projectResponse.items);
      })
      .catch(() => {
        if (!cancelled && listRequest.current === request) {
          setChats([]);
          setProjects([]);
          setSelected(null);
          setMessages([]);
          setListError("Failed to load chats.");
          toast.error("Failed to load chats");
        }
      })
      .finally(() => {
        if (!cancelled && listRequest.current === request) setLoading(false);
      });
    return () => {
      cancelled = true;
      invalidateSelection();
    };
  }, [invalidateSelection, projectId, reload]);

  // Selecting from the URL is separate from loading the list, so moving between
  // chats does not refetch the list. A layout effect selects before paint, so a
  // deep link never shows the list first.
  const missingChatToast = useRef<string | null>(null);
  useLayoutEffect(() => {
    if (loading || listError || (chatId && selected?.id === chatId)) return;
    const target = chatId ? chats.find((chat) => chat.id === chatId) : undefined;
    if (target) {
      void selectChat(target);
      return;
    }
    if (chatId && missingChatToast.current !== chatId) {
      missingChatToast.current = chatId;
      toast.error("Chat not found in this Project.");
    }
    // The route owns selection: with no matching chat, drop the old conversation
    // and cancel its pending actions. Drafts stay cached per chat.
    if (selected) {
      invalidateSelection();
      setSelected(null);
      setMessages([]);
      setMessage("");
      setLaunchedJobIds([]);
      setSendState("idle");
      setSendError(null);
      setChatAction("idle");
      setActionError(null);
    }
  }, [chatId, chats, invalidateSelection, listError, loading, selectChat, selected]);

  useEffect(() => {
    const request = ++taskLinksRequest.current;
    setTaskLinks([]);
    setLaunchRepo("");
    if (!actionProjectId) {
      setChainTaskLinkId("");
      return;
    }
    void fetchProjectTaskLinks(actionProjectId)
      .then(({ items }) => {
        if (taskLinksRequest.current === request) setTaskLinks(items);
      })
      .catch((error) => {
        if (taskLinksRequest.current === request) {
          setTaskLinks([]);
          setChainTaskLinkId("");
          setActionError(error instanceof Error ? error.message : String(error));
        }
      });
  }, [actionProjectId]);

  const actionRepos = projects.find((project) => project.id === actionProjectId)?.repoPaths ?? [];
  // Checkouts that share a folder name show their full path so the right one is launched.
  const repoNameCounts = new Map<string, number>();
  for (const repo of actionRepos) repoNameCounts.set(pathBasename(repo), (repoNameCounts.get(pathBasename(repo)) ?? 0) + 1);
  const duplicateRepoNames = new Set([...repoNameCounts].filter(([, count]) => count > 1).map(([name]) => name));
  const effectiveLaunchRepo = launchRepo || (actionRepos.length === 1 ? actionRepos[0] ?? "" : "");

  // Follow new messages only while the reader is already near the bottom, so
  // reading history is not interrupted. Switching chats always starts at the end.
  const pinnedToBottom = useRef(true);
  const lastScrolledChat = useRef<string | null>(null);
  const lastScrollTop = useRef(0);
  useEffect(() => {
    const pane = messagesScrollRef.current;
    if (!pane) return;
    const chatChanged = lastScrolledChat.current !== (selected?.id ?? null);
    lastScrolledChat.current = selected?.id ?? null;
    if (chatChanged || pinnedToBottom.current) {
      pane.scrollTop = pane.scrollHeight;
      pinnedToBottom.current = true;
    }
  }, [messages, selected?.id]);

  // Late layout changes (launched jobs loading above the pane, rendered
  // markdown growing inside it) must not leave a pinned reader mid-history.
  useEffect(() => {
    const pane = messagesScrollRef.current;
    if (!pane || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(() => {
      if (pinnedToBottom.current) pane.scrollTop = pane.scrollHeight;
    });
    observer.observe(pane);
    if (messagesContentRef.current) observer.observe(messagesContentRef.current);
    return () => observer.disconnect();
  }, [selected?.id]);

  function chatUrl(chat: Chat): string {
    return chat.projectId
      ? `/projects/id/${encodeURIComponent(chat.projectId)}/chats/${encodeURIComponent(chat.id)}`
      : `/chats/${encodeURIComponent(chat.id)}`;
  }

  async function startChat() {
    if (!title.trim()) return;
    const request = ++createRequest.current;
    const selection = selectionRequest.current;
    const targetProject = newChatProjectId;
    try {
      const chat = await createChat({
        title: title.trim(),
        projectId: targetProject || null,
      });
      if (createRequest.current !== request || selectionRequest.current !== selection) {
        toast.success(`Chat "${chat.title}" created. Your current selection was not changed.`);
        return;
      }
      if (chat.projectId !== (targetProject || null)) throw new Error("Chat response belongs to another Project.");
      setChats((items) => [chat, ...items]);
      setTitle("");
      navigate(chatUrl(chat));
      await selectChat(chat);
    } catch (error) {
      toast.error(String(error));
    }
  }

  async function sendMessage() {
    const content = message.trim();
    if (!selected || !content || messagesLoading || messagesError || sendState === "sending" || sendState === "awaiting-assistant") return;

    const optimisticId = `sending-${Date.now()}`;
    const request = selectionRequest.current;
    const operation = ++sendRequest.current;
    messageReadRequest.current += 1;
    const selectedChatId = selected.id;
    const draftVersion = drafts.current.get(selectedChatId)?.version;
    const isCurrent = () => selectionRequest.current === request && sendRequest.current === operation;
    const optimistic: ChatMessage = {
      id: optimisticId,
      chatId: selected.id,
      role: "user",
      content,
      createdAt: new Date().toISOString(),
    };
    setMessages((items) => [...items, optimistic]);
    setSendState("sending");
    setSendError(null);
    await Promise.resolve();
    if (!isCurrent()) return;
    setSendState("awaiting-assistant");

    try {
      const turn = await sendChatTurn(selectedChatId, content);
      if (turn.userMessage.chatId !== selectedChatId || (turn.assistantMessage && turn.assistantMessage.chatId !== selectedChatId)) {
        throw new Error("The response belongs to another Chat. Reload this conversation.");
      }
      const submittedDraft = drafts.current.get(selectedChatId);
      if (turn.state !== "error" && submittedDraft && submittedDraft.version === draftVersion) {
        drafts.current.delete(selectedChatId);
        setMessage((visible) => activeChatId.current === selectedChatId
          && !drafts.current.has(selectedChatId) && visible === submittedDraft.text ? "" : visible);
      }
      if (!isCurrent()) return;
      setMessages((items) => [
        ...items.filter((item) => item.id !== optimisticId),
        turn.userMessage,
        ...(turn.assistantMessage ? [turn.assistantMessage] : []),
      ]);
      if (turn.state === "error") {
        setSendState("error");
        setSendError(turn.error ?? "The assistant could not respond.");
        return;
      }

      setMessage((draft) => draft.trim() === content ? "" : draft);
      setSendState("assistant");
    } catch (error) {
      if (!isCurrent()) return;
      try {
        const persisted = await fetchChatMessages(selectedChatId);
        if (isCurrent()) setMessages(persisted);
      } catch {
        if (isCurrent()) {
          setMessages((items) => items.filter((item) => item.id !== optimisticId));
        }
      }
      if (!isCurrent()) return;
      setSendState("error");
      setSendError(error instanceof Error ? error.message : String(error));
    }
  }

  function updateSelectedChat(updated: Chat) {
    setSelected(updated);
    setChats((items) => items.map((item) => item.id === updated.id ? updated : item));
    setChainTaskLinkId(updated.taskLinkId ?? "");
    setActionProjectId(updated.projectId ?? "");
  }

  function invalidateAction() {
    actionRequest.current += 1;
    setChatAction("idle");
    setActionError(null);
  }

  async function launchJob() {
    if (!selected || !effectiveLaunchRepo) {
      setActionError("Select a repository before launching a Job.");
      return;
    }
    setChatAction("launching");
    setActionError(null);
    const operation = ++actionRequest.current;
    const selection = selectionRequest.current;
    const targetChatId = selected.id;
    const isCurrent = () => actionRequest.current === operation && selectionRequest.current === selection;
    try {
      const job = await launchJobFromChat(targetChatId, { repo: effectiveLaunchRepo });
      toast.success("Job launched from Chat");
      if (isCurrent()) navigate(`/jobs/${encodeURIComponent(job.id)}`);
    } catch (error) {
      if (isCurrent()) setActionError(error instanceof Error ? error.message : String(error));
      else toast.error(`Earlier Chat launch: ${error instanceof Error ? error.message : String(error)}`);
    } finally {
      if (isCurrent()) setChatAction("idle");
    }
  }

  async function attachChain() {
    if (!selected || !chainTaskLinkId) {
      setActionError("Select a Task Recipe chain to attach.");
      return;
    }
    setChatAction("attaching");
    setActionError(null);
    const operation = ++actionRequest.current;
    const selection = selectionRequest.current;
    const targetChatId = selected.id;
    const isCurrent = () => actionRequest.current === operation && selectionRequest.current === selection;
    try {
      const updated = await attachChatToChain(targetChatId, chainTaskLinkId);
      if (!isCurrent()) return;
      if (updated.id !== targetChatId) throw new Error("Attachment response belongs to another Chat.");
      updateSelectedChat(updated);
      toast.success("Chat attached to chain");
    } catch (error) {
      if (isCurrent()) setActionError(error instanceof Error ? error.message : String(error));
      else toast.error(`Earlier Chat attachment: ${error instanceof Error ? error.message : String(error)}`);
    } finally {
      if (isCurrent()) setChatAction("idle");
    }
  }

  async function detachChain() {
    if (!selected) return;
    setChatAction("detaching");
    setActionError(null);
    const operation = ++actionRequest.current;
    const selection = selectionRequest.current;
    const targetChatId = selected.id;
    const isCurrent = () => actionRequest.current === operation && selectionRequest.current === selection;
    try {
      const updated = await detachChatFromChain(targetChatId);
      if (!isCurrent()) return;
      if (updated.id !== targetChatId) throw new Error("Detachment response belongs to another Chat.");
      updateSelectedChat(updated);
      toast.success("Chat detached from chain");
    } catch (error) {
      if (isCurrent()) setActionError(error instanceof Error ? error.message : String(error));
      else toast.error(`Earlier Chat detachment: ${error instanceof Error ? error.message : String(error)}`);
    } finally {
      if (isCurrent()) setChatAction("idle");
    }
  }

  if (loading) return <div className="flex justify-center py-20"><Spinner size="lg" /></div>;
  if (listError) return (
    <div role="alert" className="space-y-3 rounded-lg border border-border bg-card p-4">
      <p>{listError}</p>
      <Button variant="secondary" onClick={() => setReload((value) => value + 1)}>Retry loading chats</Button>
    </div>
  );

  const composerLocked = messagesLoading || Boolean(messagesError) || sendState === "sending" || sendState === "awaiting-assistant";
  const listUrl = projectId ? `/projects/id/${encodeURIComponent(projectId)}/chats` : "/chats";
  // On phones only one pane shows. A chat id that did not resolve falls back to
  // the list so the user is never left on an empty pane with no way back.
  const showConversation = Boolean(chatId && (selected?.id === chatId || chats.some((chat) => chat.id === chatId)));

  return (
    // The floor keeps the message area usable on short screens; the page
    // scrolls instead of squeezing the conversation to nothing.
    <div className="flex h-full min-h-[34rem] flex-col gap-4">
      {!projectId && <h1 className="shrink-0 text-xl font-semibold">Chats</h1>}
      <div className="grid min-h-0 flex-1 grid-rows-[minmax(0,1fr)] gap-4 md:grid-cols-[18rem_minmax(0,1fr)] xl:grid-cols-[20rem_minmax(0,1fr)]">
        <aside
          aria-label="Chat list"
          className={cn("min-h-0 flex-col gap-2 rounded-lg border border-border bg-card p-2", showConversation ? "hidden md:flex" : "flex")}
        >
          <div className="shrink-0 space-y-2 p-1">
            <div className="flex gap-2">
              <Input
                value={title}
                onChange={(event) => { createRequest.current += 1; setTitle(event.target.value); }}
                placeholder="New chat title"
                onKeyDown={(event) => event.key === "Enter" && void startChat()}
              />
              <Button onClick={() => void startChat()} disabled={!title.trim()}>Start</Button>
            </div>
            {!projectId && (
              <select
                value={newChatProjectId}
                onChange={(event) => { createRequest.current += 1; setNewChatProjectId(event.target.value); }}
                aria-label="Chat Project"
                className={cn(selectClassName, "w-full")}
              >
                <option value="">Unscoped</option>
                {projects.map((project) => (
                  <option key={project.id} value={project.id}>{project.name}</option>
                ))}
              </select>
            )}
          </div>
          <div className="min-h-0 flex-1 space-y-0.5 overflow-y-auto">
            {chats.length === 0 ? (
              <p className="px-3 py-4 text-sm text-muted-foreground">No chats yet. Name one above to start.</p>
            ) : chats.map((chat) => (
              <Link
                key={chat.id}
                to={chatUrl(chat)}
                onClick={() => void selectChat(chat)}
                aria-current={selected?.id === chat.id ? "page" : undefined}
                className={cn(
                  "block w-full rounded-md px-3 py-2 text-left text-sm no-underline text-foreground",
                  selected?.id === chat.id ? "bg-accent" : "hover:bg-accent/50",
                )}
              >
                <span className="block truncate font-medium">{chat.title}</span>
                <time
                  dateTime={chat.lastMessageAt}
                  title={formatDateTime(chat.lastMessageAt)}
                  className="text-xs text-muted-foreground"
                >
                  {timeAgo(chat.lastMessageAt)}
                </time>
              </Link>
            ))}
          </div>
        </aside>

        <section
          aria-label="Conversation"
          className={cn("min-h-0 min-w-0 flex-col rounded-lg border border-border bg-card", showConversation ? "flex" : "hidden md:flex")}
        >
          {selected ? (
            <>
              <header className="shrink-0 space-y-3 border-b border-border px-4 py-3">
                <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                  <Link
                    to={listUrl}
                    className="inline-flex items-center gap-1 text-sm text-muted-foreground no-underline hover:text-foreground md:hidden"
                  >
                    <ArrowLeft size={14} /> All chats
                  </Link>
                  <h2 className="min-w-0 flex-1 truncate text-base font-semibold">{selected.title}</h2>
                  <div className="flex items-center gap-3 text-xs text-muted-foreground">
                    {!projectId && (
                      <span>{projects.find((project) => project.id === selected.projectId)?.name ?? "Unscoped"}</span>
                    )}
                    {selected.projectId && selected.taskLinkId && (
                      <Link
                        to={`/projects/id/${encodeURIComponent(selected.projectId)}/board/task/${encodeURIComponent(selected.taskLinkId)}`}
                        className="hover:text-foreground"
                      >
                        Supervising chain
                      </Link>
                    )}
                  </div>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  {!selected.projectId && (
                    <select
                      aria-label="Project for Chat action"
                      value={actionProjectId}
                      onChange={(event) => {
                        invalidateAction();
                        setActionProjectId(event.target.value);
                        setChainTaskLinkId("");
                        setActionError(null);
                      }}
                      className={cn(selectClassName, "w-full sm:w-auto sm:max-w-48")}
                    >
                      <option value="">Project for actions…</option>
                      {projects.map((project) => (
                        <option key={project.id} value={project.id}>{project.name}</option>
                      ))}
                    </select>
                  )}
                  <div className="flex min-w-0 items-center gap-2">
                    <select
                      aria-label="Repository for launched Job"
                      value={effectiveLaunchRepo}
                      onChange={(event) => { invalidateAction(); setLaunchRepo(event.target.value); }}
                      className={cn(selectClassName, "min-w-0 max-w-48")}
                    >
                      <option value="">Repository…</option>
                      {actionRepos.map((repo) => (
                        <option key={repo} value={repo} title={repo}>
                          {duplicateRepoNames.has(pathBasename(repo)) ? repo : pathBasename(repo) || repo}
                        </option>
                      ))}
                    </select>
                    <Button
                      size="sm"
                      onClick={() => void launchJob()}
                      loading={chatAction === "launching"}
                      disabled={!effectiveLaunchRepo || chatAction !== "idle"}
                    >
                      <Play size={12} /> Launch Job
                    </Button>
                  </div>
                  <div className="flex min-w-0 items-center gap-2">
                    <select
                      aria-label="Task Recipe chain"
                      value={chainTaskLinkId}
                      onChange={(event) => { invalidateAction(); setChainTaskLinkId(event.target.value); }}
                      className={cn(selectClassName, "min-w-0 max-w-48")}
                    >
                      <option value="">Task Recipe chain…</option>
                      {taskLinks.map((link) => (
                        <option key={link.id} value={link.id}>
                          {link.storyNodeId ?? link.trackerTicketRef ?? link.id}
                        </option>
                      ))}
                    </select>
                    {selected.taskLinkId ? (
                      <Button
                        size="sm"
                        variant="secondary"
                        onClick={() => void detachChain()}
                        loading={chatAction === "detaching"}
                        disabled={chatAction !== "idle"}
                      >
                        <Unlink size={12} /> Detach chain
                      </Button>
                    ) : (
                      <Button
                        size="sm"
                        variant="secondary"
                        onClick={() => void attachChain()}
                        loading={chatAction === "attaching"}
                        disabled={!chainTaskLinkId || chatAction !== "idle"}
                      >
                        <Link2 size={12} /> Attach chain
                      </Button>
                    )}
                  </div>
                </div>
                {actionError && (
                  <p role="alert" className="text-xs text-red-500">{actionError}</p>
                )}
                <section aria-label="Jobs launched from this chat" className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs">
                  <span className="font-medium text-muted-foreground">
                    Launched jobs{launchedJobsState === "ready" && launchedJobs.length > 0 ? ` (${launchedJobs.length})` : ""}:
                  </span>
                  {launchedJobsState === "loading" ? (
                    <span role="status" className="text-muted-foreground">Loading jobs...</span>
                  ) : launchedJobsState === "error" ? (
                    <span role="alert" className="flex items-center gap-2 text-red-500">
                      <span>Failed to load jobs launched from this chat.</span>
                      <Button size="sm" variant="secondary" onClick={() => void loadLaunchedJobs(selected, selectionRequest.current)}>
                        Retry
                      </Button>
                    </span>
                  ) : launchedJobs.length === 0 ? (
                    <span className="text-muted-foreground">No jobs launched from this chat yet.</span>
                  ) : (
                    <ul className="flex max-h-16 flex-wrap items-center gap-x-3 gap-y-1 overflow-y-auto">
                      {launchedJobs.map((job) => (
                        <li key={job.id} className="flex min-w-0 items-center gap-1.5">
                          <Link to={`/jobs/${encodeURIComponent(job.id)}`} className="max-w-64 truncate text-sm hover:underline">
                            {job.title || job.id}
                          </Link>
                          <span className="shrink-0 text-muted-foreground">{job.state}</span>
                        </li>
                      ))}
                    </ul>
                  )}
                </section>
              </header>

              <div
                ref={messagesScrollRef}
                data-testid="chat-messages"
                className="min-h-[10rem] flex-1 overflow-y-auto px-4"
                onScroll={(event) => {
                  const pane = event.currentTarget;
                  const nearBottom = pane.scrollHeight - pane.scrollTop - pane.clientHeight < 80;
                  // Only an upward scroll unpins. Layout shifts can fire scroll
                  // events that leave the pane briefly away from the bottom.
                  if (nearBottom) pinnedToBottom.current = true;
                  else if (pane.scrollTop < lastScrollTop.current) pinnedToBottom.current = false;
                  lastScrollTop.current = pane.scrollTop;
                }}
              >
                <div ref={messagesContentRef}>
                {messagesLoading ? (
                  <p role="status" className="py-6 text-sm text-muted-foreground">Loading messages...</p>
                ) : messagesError ? (
                  <div role="alert" className="space-y-2 py-6">
                    <p className="text-sm text-red-500">{messagesError}</p>
                    <Button size="sm" variant="secondary" onClick={() => void loadMessages(selected, selectionRequest.current)}>
                      Retry loading messages
                    </Button>
                  </div>
                ) : messages.length === 0 ? (
                  <p className="py-6 text-sm text-muted-foreground">No messages yet.</p>
                ) : messages.map((item) => (
                  item.role === "user" ? (
                    <div key={item.id} className="flex justify-end gap-2 py-3 sm:gap-3">
                      <div className="min-w-0 max-w-[85%] rounded-lg border border-primary/25 bg-primary/[0.18] px-3 py-2">
                        <span className="sr-only">You said:</span>
                        <p className="whitespace-pre-wrap break-words text-[0.9375rem] leading-relaxed sm:text-sm">{item.content}</p>
                        <MessageTime iso={item.createdAt} />
                      </div>
                    </div>
                  ) : (
                    <div key={item.id} className="min-w-0 py-3 text-[0.9375rem] leading-relaxed sm:text-sm">
                      <span className="sr-only">Assistant said:</span>
                      <AgentMarkdown content={item.content} headingOffset={2} />
                      <MessageTime iso={item.createdAt} />
                    </div>
                  )
                ))}
                </div>
              </div>

              <footer className="shrink-0 border-t border-border px-4 py-3">
                <div className="flex items-end gap-2">
                  <Textarea
                    autoResize
                    rows={1}
                    value={message}
                    onChange={(event) => {
                      setMessage(event.target.value);
                      drafts.current.set(selected.id, { text: event.target.value, version: ++draftGeneration.current });
                    }}
                    placeholder="Write a message…"
                    aria-label="Message"
                    disabled={composerLocked}
                    className="min-h-9 max-h-32 overflow-y-auto"
                    onKeyDown={(event) => {
                      if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
                        event.preventDefault();
                        void sendMessage();
                      }
                    }}
                  />
                  <Button
                    onClick={() => void sendMessage()}
                    disabled={composerLocked}
                    aria-label="Send message"
                  >
                    <Send size={14} />
                  </Button>
                </div>
                {/* Always mounted so screen readers announce status changes. */}
                <div className={cn("text-xs", sendState !== "idle" && "mt-2")} aria-live="polite" data-testid="send-status">
                  {sendState === "sending" && <span className="text-muted-foreground">Sending…</span>}
                  {sendState === "awaiting-assistant" && <span className="text-muted-foreground">Waiting for assistant…</span>}
                  {sendState === "assistant" && (
                    <span className="inline-flex items-center gap-1 text-green-500"><CheckCircle2 size={12} /> Assistant replied</span>
                  )}
                  {sendState === "error" && (
                    <span className="inline-flex items-center gap-1 text-red-500"><AlertCircle size={12} /> {sendError}</span>
                  )}
                </div>
              </footer>
            </>
          ) : (
            <div className="flex flex-1 flex-col items-center justify-center gap-2 p-8 text-center text-sm text-muted-foreground">
              <MessageSquare size={20} />
              <p>{chats.length === 0 ? "Start a chat from the list to begin." : "Select a chat to view it."}</p>
            </div>
          )}
        </section>
      </div>
    </div>
  );
}

function MessageTime({ iso }: { iso: string }) {
  return (
    <time dateTime={iso} title={formatDateTime(iso)} className="mt-1 block text-[0.6875rem] text-muted-foreground">
      {timeAgo(iso)}
    </time>
  );
}
