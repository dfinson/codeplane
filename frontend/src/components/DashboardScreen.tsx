import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { Plus, AlertTriangle } from "lucide-react";
import { useStore, beginJobRead } from "../store";
import type { JobSummary } from "../store";
import { fetchJobs, fetchScorecard } from "../api/client";
import { quotaUsedPercent } from "../lib/quota";
import { KanbanBoard } from "./KanbanBoard";
import { MobileJobList } from "./MobileJobList";
import { Button } from "./ui/button";
import { KanbanSkeleton } from "./KanbanSkeleton";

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

const PAGE_SIZE = 100;
// Canceled jobs never appear on the board, so the server skips them. Completed
// jobs still load because resolution filtering happens on the client.
const DASHBOARD_STATES = "preparing,queued,running,waiting_for_approval,review,completed,failed";

export function DashboardScreen() {
  const navigate = useNavigate();
  const hasJobs = useStore((state) => Object.keys(state.jobs).length > 0);
  const connected = useStore((state) => state.connectionStatus === "connected");
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [streamSync, setStreamSync] = useState(0);
  const wasConnected = useRef(connected);

  // Events emitted while the stream was down are not replayed, so reload the
  // board each time the stream (re)connects after this screen mounted.
  useEffect(() => {
    if (connected && !wasConnected.current) setStreamSync((n) => n + 1);
    wasConnected.current = connected;
  }, [connected]);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setLoadError(null);
    (async () => {
      let cursor: string | null = null;
      do {
        const readSeq = beginJobRead();
        const result = await fetchJobs({ state: DASHBOARD_STATES, limit: PAGE_SIZE, archived: false, cursor: cursor ?? undefined });
        if (cancelled) return;
        useStore.getState().upsertJobs(result.items as JobSummary[], readSeq);
        cursor = result.hasMore ? result.cursor : null;
      } while (cursor);
    })()
      .catch((err) => {
        if (!cancelled) setLoadError(err instanceof Error ? err.message : String(err));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => { cancelled = true; };
  }, [attempt, streamSync]);

  if (loading && !hasJobs) return <KanbanSkeleton />;

  return (
    <div>
      <QuotaWarningBanner />
      {loadError && (
        <div role="alert" className="rounded-lg border border-destructive/40 bg-destructive/10 px-4 py-2.5 mb-4 flex items-center gap-3 text-sm">
          <AlertTriangle size={16} className="text-destructive shrink-0" aria-hidden="true" />
          <span className="flex-1 text-foreground">Couldn't load jobs: {loadError}</span>
          <Button size="sm" variant="outline" onClick={() => setAttempt((n) => n + 1)}>Retry</Button>
        </div>
      )}
      <div className="flex items-center justify-between mb-4">
        <h1 className="text-lg font-semibold text-foreground">Jobs</h1>
        <Button size="sm" className="hidden md:inline-flex" onClick={() => navigate("/jobs/new")}>
          <Plus size={16} />
          New Job
          <kbd className="ml-1 rounded border border-white/20 px-1 py-px font-mono text-[0.6875rem] leading-none opacity-70">Alt+N</kbd>
        </Button>
      </div>
      <KanbanBoard />
      <MobileJobList />
      {/* Mobile FAB — thumb-zone primary action, hidden on tablet/desktop */}
      <Button
        size="icon"
        className="md:hidden fixed right-6 z-50 h-14 w-14 rounded-full shadow-lg"
        style={{ bottom: "calc(1.5rem + env(safe-area-inset-bottom, 0px))" }}
        onClick={() => navigate("/jobs/new")}
        aria-label="Create a new coding job"
      >
        <Plus size={22} />
      </Button>
    </div>
  );
}
