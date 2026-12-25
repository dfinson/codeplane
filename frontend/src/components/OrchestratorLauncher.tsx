import { useEffect, useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { useHotkeys } from "react-hotkeys-hook";
import { Crown, Maximize2 } from "lucide-react";
import { useStore } from "../store";
import { useScope } from "../hooks/useScope";
import { GLOBAL_PROJECT_ID, coordinatorPresence, orchestratorPath } from "../lib/jobRole";
import { cn } from "../lib/utils";
import { OrchestratorConversation } from "./OrchestratorConversation";
import { useScopeOrchestrator } from "../hooks/useScopeOrchestrator";
import { Sheet } from "./ui/sheet";
import { Tooltip } from "./ui/tooltip";

const JOB_DETAIL = /^\/jobs\/[^/]+$/;

/**
 * The scope's orchestrator is one button away on every page: a floating
 * button opens its conversation in a side panel over whatever you are looking
 * at. Hidden where it would sit on top of the same conversation or on a job's
 * own bottom bar.
 */
export function OrchestratorLauncher() {
  const scope = useScope();
  const { pathname } = useLocation();
  const terminalDrawerOpen = useStore((s) => s.terminalDrawerOpen);
  const orchestrator = useScopeOrchestrator(scope.projectId);
  const [open, setOpen] = useState(false);
  const hidden = scope.view === "chat" || (JOB_DETAIL.test(pathname) && pathname !== "/jobs/new") || terminalDrawerOpen;

  // A link followed inside the panel (a session, the inbox) replaces it.
  useEffect(() => setOpen(false), [pathname]);
  useHotkeys("alt+c", () => setOpen((o) => !o), { enabled: !hidden, preventDefault: true });

  if (hidden) return null;

  const label = scope.projectId ? `${scope.project?.name ?? "Project"} orchestrator` : "CodePlane orchestrator";
  const presence = orchestrator ? coordinatorPresence(orchestrator.state) : null;
  const status = presence === "needs_you" ? "needs you" : presence === "working" ? "working" : null;
  const fullPage = orchestrator
    ? orchestratorPath({ id: orchestrator.id, projectId: scope.projectId ?? GLOBAL_PROJECT_ID })
    : scope.projectId ? `/projects/id/${encodeURIComponent(scope.projectId)}/chat` : "/chat";

  return (
    <>
      <Tooltip content={`Talk to the ${label} (Alt+C)`}>
        <button
          type="button"
          onClick={() => setOpen(true)}
          aria-label={status ? `Open the ${label}, ${status}` : `Open the ${label}`}
          aria-haspopup="dialog"
          aria-expanded={open}
          className={cn(
            "fixed right-6 z-40 flex h-12 items-center gap-2 rounded-full border border-border bg-card px-4 text-sm font-medium text-foreground shadow-lg",
            "transition-colors hover:bg-accent focus:outline-none focus-visible:ring-2 focus-visible:ring-ring",
            // On the phone board the New Job button owns the corner, so stack above it.
            scope.view === "board" ? "bottom-[calc(6rem+env(safe-area-inset-bottom,0px))] md:bottom-6" : "bottom-[calc(1.5rem+env(safe-area-inset-bottom,0px))]",
          )}
        >
          <span className="relative inline-flex">
            <Crown size={16} className="text-amber-400" aria-hidden="true" />
            {status && (
              <span
                aria-hidden="true"
                className={cn(
                  "absolute -right-1 -top-1 h-2 w-2 rounded-full ring-2 ring-card",
                  presence === "needs_you" ? "bg-amber-400" : "bg-emerald-400",
                )}
              />
            )}
          </span>
          <span className="hidden sm:inline">Orchestrator</span>
        </button>
      </Tooltip>
      <Sheet
        open={open}
        onClose={() => setOpen(false)}
        title="Orchestrator"
        className="w-full sm:w-[min(46rem,95vw)]"
        bodyClassName="p-0 flex flex-col overflow-hidden"
        headerActions={(
          <Tooltip content="Open as a full page">
            <Link
              to={fullPage}
              aria-label="Open as a full page"
              className="rounded-md p-1 text-muted-foreground transition-colors hover:bg-accent hover:text-foreground focus:outline-none focus:ring-1 focus:ring-ring"
            >
              <Maximize2 size={15} />
            </Link>
          </Tooltip>
        )}
      >
        <OrchestratorConversation
          projectId={scope.projectId}
          projectName={scope.project?.name}
          mobileHeightClass="h-[calc(100dvh-138px)]"
        />
      </Sheet>
    </>
  );
}
