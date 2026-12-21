import { useState } from "react";
import { useLocation, useNavigate, useParams } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle } from "lucide-react";
import { toast } from "sonner";
import { fetchOpenTaskLinks, startTaskLink } from "../api/client";
import type { TaskLinkResponse } from "../api/types";
import { useBoardFilters } from "../hooks/useBoardFilters";
import { PLANNED_QUERY_KEY } from "../lib/queryKeys";
import { useStore } from "../store";
import { DashboardScreen } from "./DashboardScreen";
import { TaskLinkCard } from "./TaskLinkCard";
import { TaskLinkInspector } from "./TaskLinkInspector";
import { Button } from "./ui/button";
import { Sheet } from "./ui/sheet";

/** Applies the board's search box to the fields a planned card shows. */
function matchesTaskLink(taskLink: TaskLinkResponse, query: string): boolean {
  const q = query.trim().toLowerCase();
  if (!q) return true;
  return [taskLink.id, taskLink.storyNodeId, taskLink.repoPath, taskLink.trackerTicketRef, taskLink.promptOverride]
    .some((field) => (field ?? "").toLowerCase().includes(q));
}

/**
 * The one board, rendered for the global scope (`/`) and each project scope
 * (`/projects/id/:id/board`). Planned work (task links without a job yet)
 * joins the In Progress lane; everything else is the job board itself.
 */
export function ScopedBoard() {
  const { scope, query, repo } = useBoardFilters();
  const { taskLinkId } = useParams<{ taskLinkId?: string }>();
  const navigate = useNavigate();
  const { search } = useLocation();
  const queryClient = useQueryClient();
  const boardVersion = useStore((state) => state.projectBoardVersion);
  const [starting, setStarting] = useState<string | null>(null);

  const scopeKey = scope.projectId ?? "";
  const { data, error, refetch } = useQuery({
    queryKey: [...PLANNED_QUERY_KEY, scopeKey, boardVersion],
    queryFn: async () => (await fetchOpenTaskLinks(scope.projectId ?? undefined)).items,
    // Keep cards steady while a board refresh refetches, but never show another scope's tasks.
    placeholderData: (previous, previousQuery) => (previousQuery?.queryKey[2] === scopeKey ? previous : undefined),
  });
  const planned = data?.filter((taskLink) => (!repo || taskLink.repoPath === repo) && matchesTaskLink(taskLink, query));

  const start = async (taskLink: TaskLinkResponse) => {
    setStarting(taskLink.id);
    try {
      await startTaskLink(taskLink.projectId, taskLink.id);
      await queryClient.invalidateQueries({ queryKey: PLANNED_QUERY_KEY });
    } catch (cause) {
      toast.error(`Couldn't start task: ${String(cause)}`);
    } finally {
      setStarting(null);
    }
  };

  const cards = planned?.length
    ? planned.map((taskLink) => (
        <TaskLinkCard
          key={taskLink.id}
          taskLink={taskLink}
          highlighted={taskLink.id === taskLinkId}
          starting={starting === taskLink.id}
          onStart={start}
        />
      ))
    : null;

  // Back from an open inspector returns to the board, so closing replaces the entry and keeps the filters.
  const closeInspector = () =>
    navigate(
      { pathname: scope.projectId ? `/projects/id/${encodeURIComponent(scope.projectId)}/board` : "/", search },
      { replace: true },
    );

  return (
    <>
      {error && (
        <div role="alert" className="mx-4 mt-3 flex items-center gap-2 rounded-md border border-red-500/30 bg-red-500/10 px-3 py-2 text-sm text-red-300">
          <AlertTriangle size={14} className="shrink-0" />
          <span className="flex-1">Planned tasks could not be loaded.</span>
          <Button size="sm" variant="ghost" onClick={() => void refetch()}>Retry</Button>
        </div>
      )}
      <DashboardScreen plannedCards={cards} plannedCount={planned?.length ?? 0} />
      {scope.projectId && taskLinkId && (
        <Sheet open onClose={closeInspector} title="Task" className="w-[min(36rem,100vw)] sm:w-[min(36rem,90vw)]">
          <TaskLinkInspector projectId={scope.projectId} taskId={taskLinkId} />
        </Sheet>
      )}
    </>
  );
}
