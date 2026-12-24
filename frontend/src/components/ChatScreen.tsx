import { Suspense, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { AlertTriangle, MessageCircle, Plus } from "lucide-react";
import { toast } from "sonner";
import { useStore } from "../store";
import { startGlobalOrchestrator, startProjectCoordinator } from "../api/client";
import { useScope } from "../hooks/useScope";
import { useBoardJobs } from "../hooks/useBoardJobs";
import { GLOBAL_PROJECT_ID, isCoordinator, orchestratorPath } from "../lib/jobRole";
import { lazyRetry } from "../lib/lazyRetry";
import { Button } from "./ui/button";
import { Spinner } from "./ui/spinner";

const OrchestratorView = lazyRetry(() =>
  import("./OrchestratorView").then((module) => ({ default: module.OrchestratorView })),
);

/**
 * Chat is one conversation per scope: globally the CodePlane orchestrator, in
 * a project that project's orchestrator. There is nothing to pick from, so it
 * opens straight into the conversation.
 */
export function ChatScreen() {
  const scope = useScope();
  const { jobId } = useParams<{ jobId?: string }>();
  const navigate = useNavigate();
  const { loading, error, retry } = useBoardJobs();
  const [starting, setStarting] = useState(false);
  const ownProjectId = scope.projectId ?? GLOBAL_PROJECT_ID;

  // The scope's orchestrator; a restarted one supersedes the older session.
  const ownId = useStore((state) => {
    let best: { id: string; updatedAt: string } | null = null;
    for (const job of Object.values(state.jobs)) {
      if (!isCoordinator(job) || job.archivedAt || job.projectId !== ownProjectId) continue;
      if (!best || Date.parse(job.updatedAt) > Date.parse(best.updatedAt)) best = job;
    }
    return best?.id ?? null;
  });
  const conversationId = jobId ?? ownId;
  const ownLabel = scope.projectId ? `${scope.project?.name ?? "Project"} orchestrator` : "CodePlane orchestrator";

  async function start() {
    setStarting(true);
    try {
      const { jobId: started } = scope.projectId
        ? await startProjectCoordinator(scope.projectId)
        : await startGlobalOrchestrator();
      navigate(orchestratorPath({ id: started, projectId: ownProjectId }));
    } catch (cause) {
      toast.error(cause instanceof Error ? cause.message : String(cause));
    } finally {
      setStarting(false);
    }
  }

  return (
    <section
      aria-label={ownLabel}
      className="flex h-full min-h-[34rem] flex-col overflow-hidden rounded-lg border border-border bg-card"
    >
      {conversationId ? (
        <div className="min-h-0 flex-1 overflow-y-auto md:flex md:flex-col md:overflow-hidden">
          <Suspense fallback={<div className="flex justify-center py-20"><Spinner size="lg" /></div>}>
            <OrchestratorView key={conversationId} jobId={conversationId} />
          </Suspense>
        </div>
      ) : loading ? (
        <div className="flex flex-1 justify-center py-20"><Spinner size="lg" /></div>
      ) : error ? (
        <div role="alert" className="m-4 flex items-center gap-2 rounded-md border border-destructive/40 bg-destructive/10 px-3 py-2 text-sm">
          <AlertTriangle size={14} className="shrink-0 text-destructive" aria-hidden="true" />
          <span className="min-w-0 flex-1 text-foreground">Couldn't load the conversation: {error}</span>
          <Button size="sm" variant="outline" onClick={retry}>Retry</Button>
        </div>
      ) : (
        <div className="flex flex-1 flex-col items-center justify-center gap-3 p-8 text-center text-sm text-muted-foreground">
          <MessageCircle size={28} aria-hidden="true" />
          <p className="max-w-md">
            {scope.projectId
              ? `Talk to the ${ownLabel}. It plans and delegates this project's work.`
              : "Talk to the CodePlane orchestrator. It can read every project and setting and delegate work into projects."}
          </p>
          <Button size="sm" onClick={() => void start()} loading={starting}>
            <Plus size={14} /> Start the conversation
          </Button>
        </div>
      )}
    </section>
  );
}
