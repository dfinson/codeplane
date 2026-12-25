import { useNavigate, useParams } from "react-router-dom";
import { useScope } from "../hooks/useScope";
import { GLOBAL_PROJECT_ID, orchestratorPath } from "../lib/jobRole";
import { OrchestratorConversation } from "./OrchestratorConversation";

/**
 * Full-page view of the scope's orchestrator conversation. Day to day it opens
 * from the floating orchestrator button; this route keeps deep links working.
 */
export function ChatScreen() {
  const scope = useScope();
  const { jobId } = useParams<{ jobId?: string }>();
  const navigate = useNavigate();
  const ownLabel = scope.projectId ? `${scope.project?.name ?? "Project"} orchestrator` : "CodePlane orchestrator";

  return (
    <section
      aria-label={ownLabel}
      className="flex h-full min-h-[34rem] flex-col overflow-hidden rounded-lg border border-border bg-card"
    >
      <OrchestratorConversation
        projectId={scope.projectId}
        projectName={scope.project?.name}
        jobId={jobId}
        onStarted={(started) => navigate(orchestratorPath({ id: started, projectId: scope.projectId ?? GLOBAL_PROJECT_ID }))}
      />
    </section>
  );
}