import { useState, useEffect, useRef, useCallback } from "react";
import { ChevronDown, ChevronRight, CheckCircle2, Loader2, Circle, ListTree, ChevronsDownUp, ChevronsUpDown } from "lucide-react";
import { useStore, selectActivityTimeline, selectJobPlan, selectHoveredPlanItemId } from "../store";
import type { ActivityTimelineActivity } from "../store";
import { PlanPanel } from "./PlanPanel";
import { Tooltip } from "./ui/tooltip";
import { cn } from "../lib/utils";
import { activityHeading, distinctSteps } from "../lib/activityTimeline";

/** Terminal job states where the agent is no longer working. */
const TERMINAL_STATES = new Set([
  "review", "completed", "failed", "canceled", "archived",
]);

function ActivityStatusIcon({ status }: { status: string }) {
  if (status === "done") return <CheckCircle2 size={14} className="text-emerald-400 shrink-0" />;
  if (status === "active") return <Loader2 size={14} className="text-blue-400 animate-spin shrink-0" />;
  return <Circle size={14} className="text-muted-foreground/60 shrink-0" />;
}

function StepDot({ active }: { active: boolean }) {
  return (
    <span
      className={cn(
        "w-2 h-2 rounded-full shrink-0 mt-[5px]",
        active ? "bg-blue-400" : "bg-muted-foreground/70",
      )}
    />
  );
}

const ACTION_BADGE: Record<string, { icon: string; cls: string; tip: string }> = {
  allow: { icon: "○", cls: "text-muted-foreground/60", tip: "Allow — proceeded automatically" },
  warn: { icon: "◐", cls: "text-amber-400", tip: "Warn — proceeded with a rollback savepoint" },
  transform: { icon: "◐", cls: "text-amber-400", tip: "Transform — advisory change suggested" },
  escalate: { icon: "●", cls: "text-red-400", tip: "Escalate — sent for review before continuing" },
  deny: { icon: "●", cls: "text-red-400", tip: "Deny — blocked; requires your approval" },
};

/** Renders a single step with a brief flash when its title is updated (merge). */
function StepButton({
  step,
  isActive,
  isSelected,
  isVisible,
  searchActive,
  onStepClick,
}: {
  step: { turnId: string; title: string; recommendedAction?: string | null };
  isActive: boolean;
  isSelected: boolean;
  isVisible: boolean;
  searchActive?: boolean;
  onStepClick: (turnId: string) => void;
}) {
  const prevTitle = useRef(step.title);
  const [updated, setUpdated] = useState(false);

  useEffect(() => {
    if (prevTitle.current !== step.title) {
      prevTitle.current = step.title;
      setUpdated(true);
      const timer = setTimeout(() => setUpdated(false), 1200);
      return () => clearTimeout(timer);
    }
  }, [step.title]);

  return (
    <button
      ref={isSelected && searchActive ? (el) => el?.scrollIntoView({ block: "nearest", behavior: "smooth" }) : undefined}
      onClick={() => onStepClick(step.turnId)}
      className={cn(
        "flex items-start gap-1.5 w-full text-left py-2 px-2 rounded-sm transition-colors hover:bg-accent/50",
        isSelected && "bg-primary/10 ring-1 ring-primary/50",
        !isSelected && isVisible && "bg-primary/5 border-l-2 border-primary/30",
        updated && "animate-step-title-update",
      )}
    >
      <StepDot active={isActive} />
      <span
        className={cn(
          "text-[0.8125rem] leading-snug transition-opacity duration-300 flex-1",
          isActive ? "text-foreground font-medium" : "text-foreground/70",
          updated && "text-blue-400",
        )}
        title={step.title}
      >
        {step.title}
      </span>
      {(() => {
        const badge = step.recommendedAction ? ACTION_BADGE[step.recommendedAction] : undefined;
        return badge ? (
          <Tooltip content={badge.tip}>
            <span
              className={cn("text-[0.75rem] shrink-0 leading-none cursor-help", badge.cls)}
            >
              {badge.icon}
            </span>
          </Tooltip>
        ) : null;
      })()}
    </button>
  );
}


function ActivitySection({
  activity,
  isLast,
  selectedTurnId,
  visibleStepTurnId,
  onStepClick,
  searchActive,
  highlightPlanItemId,
  expandSignal,
  fallbackLabel,
}: {
  activity: ActivityTimelineActivity;
  isLast: boolean;
  selectedTurnId: string | null;
  visibleStepTurnId?: string | null;
  onStepClick: (turnId: string) => void;
  searchActive?: boolean;
  highlightPlanItemId?: string | null;
  expandSignal: { gen: number; expand: boolean };
  /** Heading for work no operator request or agent plan has named yet. */
  fallbackLabel?: string;
}) {
  const [expanded, setExpanded] = useState(activity.status === "active");

  // Respond to expand-all / collapse-all signal from parent
  const expandGen = useRef(expandSignal.gen);
  useEffect(() => {
    if (expandSignal.gen !== expandGen.current) {
      expandGen.current = expandSignal.gen;
      setExpanded(expandSignal.expand);
    }
  }, [expandSignal]);

  // Highlight when the hovered plan item matches this activity's plan link
  const isLinkedToHoveredPlan = !!highlightPlanItemId && activity.planItemId === highlightPlanItemId;

  // When search is driving the sidebar, auto-expand the activity containing
  // the matched step and collapse everything else.
  const containsSelected = !!selectedTurnId && activity.steps.some((s) => s.turnId === selectedTurnId);
  useEffect(() => {
    if (!searchActive) return; // only react when search is active
    setExpanded(containsSelected);
  }, [searchActive, containsSelected]);

  // Phase 4: Auto-expand when the user scrolls to content belonging to this activity
  const containsVisible = !!visibleStepTurnId && activity.steps.some((s) => s.turnId === visibleStepTurnId);
  useEffect(() => {
    if (containsVisible) setExpanded(true); // expand only — don't collapse others
  }, [containsVisible]);

  const label = activityHeading(activity, fallbackLabel);
  const steps = distinctSteps({ ...activity, label });
  const firstTurnId = activity.steps[0]?.turnId;
  // A heading with nothing distinct beneath it is itself the link to its work.
  const isLeaf = steps.length === 0;
  // When the step in view is not listed (it repeats the heading), the heading carries the highlight.
  const leafHighlighted =
    (containsSelected || containsVisible) &&
    !steps.some((s) => s.turnId === selectedTurnId || s.turnId === visibleStepTurnId);

  return (
    <div>
      <button
        onClick={() => {
          if (isLeaf) {
            if (firstTurnId) onStepClick(firstTurnId);
          } else {
            setExpanded((e) => !e);
          }
        }}
        aria-expanded={isLeaf ? undefined : expanded}
        className={cn(
          "flex items-center gap-1.5 w-full text-left py-1.5 hover:bg-accent/50 rounded-sm transition-colors group",
          isLinkedToHoveredPlan && "bg-primary/5 ring-1 ring-primary/30",
          leafHighlighted && "bg-primary/10",
        )}
      >
        {isLeaf ? (
          <span className="w-[13px] shrink-0" aria-hidden />
        ) : expanded ? (
          <ChevronDown size={13} className="text-muted-foreground shrink-0" />
        ) : (
          <ChevronRight size={13} className="text-muted-foreground shrink-0" />
        )}
        <span
          className={cn(
            "text-sm font-semibold leading-snug truncate flex-1",
            activity.status === "active" ? "text-foreground" : "text-muted-foreground",
          )}
          title={label}
        >
          {label}
        </span>
        <ActivityStatusIcon status={activity.status} />
      </button>
      {expanded && !isLeaf && (
        <div className="ml-3 pl-2 border-l-2 border-border space-y-0.5 pb-1">
          {steps.map((step, i) => {
            const isActive = isLast && i === steps.length - 1 && activity.status === "active";
            const isSelected = selectedTurnId === step.turnId;
            const isVisible = !!visibleStepTurnId && visibleStepTurnId === step.turnId;
            return (
              <StepButton
                key={step.turnId}
                step={step}
                isActive={isActive}
                isSelected={isSelected}
                isVisible={isVisible}
                searchActive={searchActive}
                onStepClick={onStepClick}
              />
            );
          })}
        </div>
      )}
    </div>
  );
}

export function ActivityTimeline({
  jobId,
  jobState,
  onStepClick,
  selectedTurnId,
  searchActive,
  visibleStepTurnId,
}: {
  jobId: string;
  jobState?: string;
  onStepClick: (turnId: string) => void;
  selectedTurnId?: string | null;
  searchActive?: boolean;
  visibleStepTurnId?: string | null;
}) {
  const timeline = useStore(selectActivityTimeline(jobId));
  const planSteps = useStore(selectJobPlan(jobId));
  const hoveredPlanItemId = useStore(selectHoveredPlanItemId);
  const jobTitle = useStore((s) => s.jobs[jobId]?.title ?? "");

  // Expand-all / collapse-all toggle
  const [allExpanded, setAllExpanded] = useState(false);
  const [expandSignal, setExpandSignal] = useState({ gen: 0, expand: false });
  const toggleAll = useCallback(() => {
    const next = !allExpanded;
    setAllExpanded(next);
    setExpandSignal((prev) => ({ gen: prev.gen + 1, expand: next }));
  }, [allExpanded]);

  // When the job has reached a terminal state, force all activities to "done"
  // so the spinner stops.
  const jobFinished = !!jobState && TERMINAL_STATES.has(jobState);
  const activities = jobFinished
    ? timeline.activities.map((a) => a.status === "active" ? { ...a, status: "done" as const } : a)
    : timeline.activities;

  if (activities.length === 0 && planSteps.length === 0) {
    return (
      <div className="flex flex-col items-center gap-3 px-4 py-6">
        <ListTree size={20} className="text-muted-foreground" />
        <span className="text-xs text-muted-foreground text-center leading-relaxed">Activity will appear here as the agent works</span>
      </div>
    );
  }

  return (
    <div className="flex flex-col h-full">
      {/* Plan panel — pinned at top of sidebar */}
      {planSteps.length > 0 && <PlanPanel jobId={jobId} jobState={jobState} />}
      {/* Activity log section header — only when plan is visible to separate them */}
      {planSteps.length > 0 && activities.length > 0 && (
        <div className="flex items-center gap-2 px-3 py-2 border-b border-border">
          <ListTree size={12} className="text-muted-foreground shrink-0" />
          <span className="text-xs font-semibold text-muted-foreground">Activity Log</span>
          {activities.length > 1 && (
            <Tooltip content={allExpanded ? "Collapse all activities" : "Expand all activities"}>
              <button
                onClick={toggleAll}
                className="ml-auto text-muted-foreground/60 hover:text-muted-foreground transition-colors"
              >
                {allExpanded ? <ChevronsDownUp size={13} /> : <ChevronsUpDown size={13} />}
              </button>
            </Tooltip>
          )}
          <span className={cn("text-[0.75rem] text-muted-foreground/50 tabular-nums shrink-0", activities.length <= 1 && "ml-auto")}>{activities.length}</span>
        </div>
      )}
      {/* Minimal toggle header when no plan panel but multiple activities */}
      {planSteps.length === 0 && activities.length > 1 && (
        <div className="flex items-center justify-end px-3 py-1.5">
          <Tooltip content={allExpanded ? "Collapse all activities" : "Expand all activities"}>
            <button
              onClick={toggleAll}
              className="text-muted-foreground/60 hover:text-muted-foreground transition-colors"
            >
              {allExpanded ? <ChevronsDownUp size={13} /> : <ChevronsUpDown size={13} />}
            </button>
          </Tooltip>
        </div>
      )}
      <div className="flex-1 overflow-y-auto px-3 py-2 space-y-1">
        {activities.map((activity, i) => (
          <ActivitySection
            key={activity.activityId}
            activity={activity}
            isLast={i === activities.length - 1}
            selectedTurnId={selectedTurnId ?? null}
            visibleStepTurnId={visibleStepTurnId}
            onStepClick={onStepClick}
            searchActive={searchActive}
            highlightPlanItemId={hoveredPlanItemId}
            expandSignal={expandSignal}
            fallbackLabel={i === 0 ? jobTitle : undefined}
          />
        ))}
      </div>
    </div>
  );
}
