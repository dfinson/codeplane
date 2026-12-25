import { Suspense, useState } from "react";
import { AlertTriangle, MessageCircle, Plus } from "lucide-react";
import { toast } from "sonner";
import { startGlobalOrchestrator, startProjectCoordinator } from "../api/client";
import { useBoardJobs } from "../hooks/useBoardJobs";
import { useScopeOrchestrator } from "../hooks/useScopeOrchestrator";
import { lazyRetry } from "../lib/lazyRetry";
import { Button } from "./ui/button";
import { Spinner } from "./ui/spinner";

const OrchestratorView = lazyRetry(() =>
  import("./OrchestratorView").then((module) => ({ default: module.OrchestratorView })),
);

/**
 * One conversation per scope: globally the CodePlane orchestrator, in a
 * project that project's orchestrator. Shared by the full-page Chat route and
 * the floating orchestrator panel.
 */
export function OrchestratorConversation({
  projectId,
  projectName,
  jobId,
  onStarted,
  mobileHeightClass,
}: {
  projectId: string | null;
  projectName?: string;
  /** An explicit conversation (deep link); otherwise the scope's own. */
  jobId?: string;
  onStarted?: (jobId: string) => void;
  /** Phone height of the chat; the panel has less chrome above it than the page. */
  mobileHeightClass?: string;
}) {
  const { loading, error, retry } = useBoardJobs();
  const [starting, setStarting] = useState(false);
  const [startedId, setStartedId] = useState<string | null>(null);
  const own = useScopeOrchestrator(projectId);
  const conversationId = jobId ?? own?.id ?? startedId;
  const ownLabel = projectId ? `${projectName ?? "Project"} orchestrator` : "CodePlane orchestrator";

  async function start() {
    setStarting(true);
    try {
      const { jobId: started } = projectId
        ? await startProjectCoordinator(projectId)
        : await startGlobalOrchestrator();
      setStartedId(started);
      onStarted?.(started);
    } catch (cause) {
      toast.error(cause instanceof Error ? cause.message : String(cause));
    } finally {
      setStarting(false);
    }
  }

  if (conversationId) {
    return (
      <div className="min-h-0 flex-1 overflow-y-auto md:flex md:flex-col md:overflow-hidden">
        <Suspense fallback={<div className="flex justify-center py-20"><Spinner size="lg" /></div>}>
          <OrchestratorView key={conversationId} jobId={conversationId} mobileHeightClass={mobileHeightClass} />
        </Suspense>
      </div>
    );
  }
  if (loading) return <div className="flex flex-1 justify-center py-20"><Spinner size="lg" /></div>;
  if (error) {
    return (
      <div role="alert" className="m-4 flex items-center gap-2 rounded-md border border-destructive/40 bg-destructive/10 px-3 py-2 text-sm">
        <AlertTriangle size={14} className="shrink-0 text-destructive" aria-hidden="true" />
        <span className="min-w-0 flex-1 text-foreground">Couldn't load the conversation: {error}</span>
        <Button size="sm" variant="outline" onClick={retry}>Retry</Button>
      </div>
    );
  }
  return (
    <div className="flex flex-1 flex-col items-center justify-center gap-3 p-8 text-center text-sm text-muted-foreground">
      <MessageCircle size={28} aria-hidden="true" />
      <p className="max-w-md">
        {projectId
          ? `Talk to the ${ownLabel}. It plans and delegates this project's work.`
          : "Talk to the CodePlane orchestrator. It can read every project and setting and delegate work into projects."}
      </p>
      <Button size="sm" onClick={() => void start()} loading={starting}>
        <Plus size={14} /> Start the conversation
      </Button>
    </div>
  );
}
