import { useEffect, useState, type ReactNode } from "react";
import { useNavigate } from "react-router-dom";
import { Plus, AlertTriangle } from "lucide-react";
import { useStore } from "../store";
import { fetchScorecard } from "../api/client";
import { useBoardJobs } from "../hooks/useBoardJobs";
import { useIsMobile } from "../hooks/useIsMobile";
import { quotaUsedPercent } from "../lib/quota";
import { KanbanBoard } from "./KanbanBoard";
import { MobileJobList } from "./MobileJobList";
import { Button } from "./ui/button";
import { KanbanSkeleton } from "./KanbanSkeleton";
import { OrchestratorButton } from "./OrchestratorButton";
import { useBoardFilters } from "../hooks/useBoardFilters";
import { newJobPath } from "../hooks/useScope";

function QuotaWarningBanner() {
  const [quotaPct, setQuotaPct] = useState<number | null>(null);

  useEffect(() => {
    fetchScorecard(7)
      .then((sc) => setQuotaPct(quotaUsedPercent(sc.quotaJson)))
      .catch(() => {});
  }, []);

  if (quotaPct === null || quotaPct <= 80) return null;

  return (
    <div role="alert" className="rounded-lg border border-yellow-500/40 bg-yellow-500/10 px-4 py-2.5 mb-4 flex items-center gap-2 text-sm">
      <AlertTriangle size={16} className="text-yellow-400 shrink-0" aria-hidden="true" />
      <span className="text-yellow-200">
        Quota is {quotaPct.toFixed(0)}% used — new jobs may be throttled or denied.
      </span>
    </div>
  );
}

export interface DashboardScreenProps {
  /** Planned tasks shown at the top of In Progress, with their count. */
  plannedCards?: ReactNode;
  plannedCount?: number;
}

export function DashboardScreen({ plannedCards, plannedCount = 0 }: DashboardScreenProps = {}) {
  const navigate = useNavigate();
  const { scope, repo } = useBoardFilters();
  const newJob = newJobPath(scope, repo);
  const hasJobs = useStore((state) => Object.keys(state.jobs).length > 0);
  const { loading, error: loadError, retry } = useBoardJobs();
  const isMobile = useIsMobile();

  if (loading && !hasJobs) return <KanbanSkeleton />;

  return (
    <div>
      <QuotaWarningBanner />
      {loadError && (
        <div role="alert" className="rounded-lg border border-destructive/40 bg-destructive/10 px-4 py-2.5 mb-4 flex items-center gap-3 text-sm">
          <AlertTriangle size={16} className="text-destructive shrink-0" aria-hidden="true" />
          <span className="flex-1 text-foreground">Couldn't load jobs: {loadError}</span>
          <Button size="sm" variant="outline" onClick={retry}>Retry</Button>
        </div>
      )}
      <div className="flex items-center justify-between mb-4">
        <h1 className="text-lg font-semibold text-foreground truncate">{scope.projectId ? (scope.project?.name ?? "Project") : "Jobs"}</h1>
        <div className="flex items-center gap-2">
          {scope.projectId && <OrchestratorButton projectId={scope.projectId} />}
          <Button size="sm" className="hidden md:inline-flex" onClick={() => navigate(newJob)}>
            <Plus size={16} />
            New Job
            <kbd className="ml-1 rounded border border-white/20 px-1 py-px font-mono text-[0.6875rem] leading-none opacity-70">Alt+N</kbd>
          </Button>
        </div>
      </div>
      {/* Mount one layout only, so each card (and its DOM id) exists once. */}
      {isMobile
        ? <MobileJobList inProgressPrepend={plannedCards} inProgressPrependCount={plannedCount} />
        : <KanbanBoard inProgressPrepend={plannedCards} inProgressPrependCount={plannedCount} />}
      {/* Mobile FAB — thumb-zone primary action, hidden on tablet/desktop */}
      <Button
        size="icon"
        className="md:hidden fixed right-6 z-50 h-14 w-14 rounded-full shadow-lg"
        style={{ bottom: "calc(1.5rem + env(safe-area-inset-bottom, 0px))" }}
        onClick={() => navigate(newJob)}
        aria-label="Create a new coding job"
      >
        <Plus size={22} />
      </Button>
    </div>
  );
}
