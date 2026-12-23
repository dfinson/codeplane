import { useState, useEffect, useRef, useCallback, type ReactNode } from "react";
import { ChevronDown, ChevronRight, CheckCircle2, Loader2, Circle, XCircle, ListTree, ListChecks, ChevronsDownUp, ChevronsUpDown } from "lucide-react";
import { Tooltip } from "./ui/tooltip";
import { cn } from "../lib/utils";
import type { ProgressSection, ProgressSectionStatus } from "../lib/progressToc";
import { ProgressBar, useProgressToc } from "./ProgressPanel";

function SectionStatusIcon({ status }: { status: ProgressSectionStatus }) {
  if (status === "done") return <CheckCircle2 size={14} className="text-emerald-400 shrink-0" />;
  if (status === "active") return <Loader2 size={14} className="text-blue-400 animate-spin shrink-0" />;
  if (status === "failed") return <XCircle size={14} className="text-red-400 shrink-0" />;
  return <Circle size={14} className="text-muted-foreground/40 shrink-0" />;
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


function ProgressSectionRow({
  section,
  selectedTurnId,
  visibleStepTurnId,
  onStepClick,
  searchActive,
  expandSignal,
  touch,
}: {
  section: ProgressSection;
  selectedTurnId: string | null;
  visibleStepTurnId?: string | null;
  onStepClick: (turnId: string) => void;
  searchActive?: boolean;
  expandSignal: { gen: number; expand: boolean };
  touch?: boolean;
}) {
  const [expanded, setExpanded] = useState(section.status === "active");

  const expandGen = useRef(expandSignal.gen);
  useEffect(() => {
    if (expandSignal.gen !== expandGen.current) {
      expandGen.current = expandSignal.gen;
      setExpanded(expandSignal.expand);
    }
  }, [expandSignal]);

  // Search drives the list: open the section holding the match, close the rest.
  const containsSelected = !!selectedTurnId && section.turnIds.includes(selectedTurnId);
  useEffect(() => {
    if (!searchActive) return;
    setExpanded(containsSelected);
  }, [searchActive, containsSelected]);

  // Follow the reader: open the section whose turn is on screen, never close others.
  const containsVisible = !!visibleStepTurnId && section.turnIds.includes(visibleStepTurnId);
  useEffect(() => {
    if (containsVisible) setExpanded(true);
  }, [containsVisible]);

  const firstTurnId = section.turnIds[0];
  const hasTurns = section.turns.length > 0;
  const hasWork = section.turnIds.length > 0;
  // The turn in view is not listed (it repeats the heading), so the heading carries the highlight.
  const headingHighlighted =
    (containsSelected || containsVisible) &&
    !section.turns.some((t) => t.turnId === selectedTurnId || t.turnId === visibleStepTurnId);

  const jump = () => {
    if (firstTurnId) onStepClick(firstTurnId);
  };
  const onRowClick = () => {
    if (touch && hasWork) jump();
    else if (hasTurns) setExpanded((e) => !e);
    else jump();
  };
  const Chevron = expanded ? ChevronDown : ChevronRight;

  return (
    <div>
      <div
        className={cn(
          "flex items-center gap-2 w-full rounded-sm transition-colors",
          headingHighlighted && "bg-primary/10",
        )}
      >
        <button
          type="button"
          onClick={onRowClick}
          disabled={!hasWork}
          aria-expanded={!touch && hasTurns ? expanded : undefined}
          className={cn(
            "flex items-center gap-2 flex-1 min-w-0 text-left px-1 rounded-sm hover:bg-accent/50 transition-colors disabled:hover:bg-transparent disabled:cursor-default",
            touch ? "py-3" : "py-1.5",
          )}
        >
          {section.unplanned ? (
            <ListTree size={14} className="text-muted-foreground/60 shrink-0" />
          ) : (
            <SectionStatusIcon status={section.status} />
          )}
          <span
            className={cn(
              "text-sm leading-snug truncate flex-1",
              section.status === "active" && "text-foreground font-semibold",
              section.status === "done" && "text-muted-foreground",
              section.status === "failed" && "text-foreground",
              section.status === "pending" && "text-muted-foreground/70",
            )}
            title={section.label}
          >
            {section.label}
          </span>
          {hasWork && (
            <span className="text-[0.75rem] text-muted-foreground/60 tabular-nums shrink-0">
              {section.turnIds.length}
            </span>
          )}
          {!touch && (hasTurns ? (
            <Chevron size={13} className="text-muted-foreground shrink-0" />
          ) : (
            <span className="w-[13px] shrink-0" aria-hidden />
          ))}
        </button>
        {touch && (hasTurns ? (
          <button
            type="button"
            onClick={() => setExpanded((e) => !e)}
            aria-expanded={expanded}
            aria-label={expanded ? `Hide turns in ${section.label}` : `Show turns in ${section.label}`}
            className="p-3 -my-1 text-muted-foreground hover:text-foreground"
          >
            <Chevron size={15} />
          </button>
        ) : (
          <span className="w-[39px] shrink-0" aria-hidden />
        ))}
      </div>
      {expanded && hasTurns && (
        <div className="ml-[7px] pl-3 border-l border-border space-y-0.5 pb-1">
          {section.turns.map((turn, i) => (
            <StepButton
              key={turn.turnId}
              step={turn}
              isActive={section.status === "active" && i === section.turns.length - 1}
              isSelected={selectedTurnId === turn.turnId}
              isVisible={!!visibleStepTurnId && visibleStepTurnId === turn.turnId}
              searchActive={searchActive}
              onStepClick={onStepClick}
            />
          ))}
        </div>
      )}
    </div>
  );
}

/**
 * The job's Progress list: one table of contents whose sections come from the
 * plan (or the activity groupings when there is no plan), with each turn filed
 * under its section.
 */
export function ActivityTimeline({
  jobId,
  jobState,
  onStepClick,
  selectedTurnId,
  searchActive,
  visibleStepTurnId,
  headerLeading,
  collapsed,
  onToggleCollapsed,
  touch,
}: {
  jobId: string;
  jobState?: string;
  onStepClick: (turnId: string) => void;
  selectedTurnId?: string | null;
  searchActive?: boolean;
  visibleStepTurnId?: string | null;
  /** Control rendered at the start of the header, such as a panel close button. */
  headerLeading?: ReactNode;
  /** When set, the header toggles the list and only the header and bar show while collapsed. */
  collapsed?: boolean;
  onToggleCollapsed?: () => void;
  /** Taller rows; tapping a section jumps to its first turn. */
  touch?: boolean;
}) {
  const toc = useProgressToc(jobId, jobState);

  const [allExpanded, setAllExpanded] = useState(false);
  const [expandSignal, setExpandSignal] = useState({ gen: 0, expand: false });
  const toggleAll = useCallback(() => {
    const next = !allExpanded;
    setAllExpanded(next);
    setExpandSignal((prev) => ({ gen: prev.gen + 1, expand: next }));
  }, [allExpanded]);

  const complete = toc.total > 0 && toc.done === toc.total;
  const title = (
    <>
      <ListChecks size={13} className={cn("shrink-0", complete ? "text-emerald-400" : "text-muted-foreground")} />
      <span className="text-[0.75rem] font-semibold text-muted-foreground uppercase tracking-wide">Progress</span>
    </>
  );

  return (
    <div className="flex flex-col h-full">
      <div className="shrink-0 px-3 pt-2 pb-2 space-y-1.5">
        <div className="flex items-center gap-2">
          {headerLeading}
          {onToggleCollapsed ? (
            <button
              type="button"
              onClick={onToggleCollapsed}
              aria-expanded={!collapsed}
              className="flex items-center gap-1.5 min-w-0 hover:text-foreground"
            >
              {collapsed ? (
                <ChevronRight size={12} className="text-muted-foreground shrink-0" />
              ) : (
                <ChevronDown size={12} className="text-muted-foreground shrink-0" />
              )}
              {title}
            </button>
          ) : (
            <div className="flex items-center gap-1.5 min-w-0">{title}</div>
          )}
          {!collapsed && toc.sections.some((s) => s.turns.length > 0) && (
            <Tooltip content={allExpanded ? "Collapse all sections" : "Expand all sections"}>
              <button
                type="button"
                onClick={toggleAll}
                aria-label={allExpanded ? "Collapse all sections" : "Expand all sections"}
                className="ml-auto text-muted-foreground/60 hover:text-muted-foreground transition-colors"
              >
                {allExpanded ? <ChevronsDownUp size={13} /> : <ChevronsUpDown size={13} />}
              </button>
            </Tooltip>
          )}
          {toc.total > 0 && (
            <span
              className={cn(
                "text-[0.75rem] text-muted-foreground/60 tabular-nums shrink-0",
                (collapsed || !toc.sections.some((s) => s.turns.length > 0)) && "ml-auto",
              )}
            >
              {toc.done}/{toc.total}
            </span>
          )}
        </div>
        {toc.total > 0 && <ProgressBar done={toc.done} total={toc.total} />}
      </div>

      {!collapsed && (toc.total === 0 ? (
        <div className="flex flex-col items-center gap-3 px-4 py-6">
          <ListTree size={20} className="text-muted-foreground" />
          <span className="text-xs text-muted-foreground text-center leading-relaxed">Activity will appear here as the agent works</span>
        </div>
      ) : (
        <div className="flex-1 overflow-y-auto px-2 pb-2 space-y-0.5">
          {toc.sections.map((section) => (
            <ProgressSectionRow
              key={section.id}
              section={section}
              selectedTurnId={selectedTurnId ?? null}
              visibleStepTurnId={visibleStepTurnId}
              onStepClick={onStepClick}
              searchActive={searchActive}
              expandSignal={expandSignal}
              touch={touch}
            />
          ))}
        </div>
      ))}
    </div>
  );
}
