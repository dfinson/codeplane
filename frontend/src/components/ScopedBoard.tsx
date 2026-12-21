import { useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { fetchOpenTaskLinks, startTaskLink } from "../api/client";
import type { TaskLinkResponse } from "../api/types";
import { useScope } from "../hooks/useScope";
import { useStore } from "../store";
import { DashboardScreen } from "./DashboardScreen";
import { TaskLinkCard } from "./TaskLinkCard";
import { TaskLinkInspector } from "./TaskLinkInspector";
import { Sheet } from "./ui/sheet";

const PLANNED_QUERY_KEY = ["task-links", "open"] as const;

/**
 * The one board, rendered for the global scope (`/`) and each project scope
 * (`/projects/id/:id/board`). Planned work (task links without a job yet)
 * joins the In Progress lane; everything else is the job board itself.
 */
export function ScopedBoard() {
  const scope = useScope();
  const { taskLinkId } = useParams<{ taskLinkId?: string }>();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const boardVersion = useStore((state) => state.projectBoardVersion);
  const [starting, setStarting] = useState<string | null>(null);

  const { data: planned } = useQuery({
    queryKey: [...PLANNED_QUERY_KEY, scope.projectId ?? "", boardVersion],
    queryFn: async () => (await fetchOpenTaskLinks(scope.projectId ?? undefined)).items,
    placeholderData: (previous) => previous,
  });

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

  const closeInspector = () =>
    navigate(scope.projectId ? `/projects/id/${encodeURIComponent(scope.projectId)}/board` : "/");

  return (
    <>
      <DashboardScreen plannedCards={cards} plannedCount={planned?.length ?? 0} />
      {scope.projectId && taskLinkId && (
        <Sheet open onClose={closeInspector} title="Task" className="w-[min(36rem,100vw)] sm:w-[min(36rem,90vw)]">
          <TaskLinkInspector projectId={scope.projectId} taskId={taskLinkId} />
        </Sheet>
      )}
    </>
  );
}
