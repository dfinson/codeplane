import { useCallback, useEffect, useMemo, useState } from "react";
import { ListTree, PanelLeftClose } from "lucide-react";
import { useStore } from "../store";
import { ActivityPanel } from "./ActivityPanel";
import { ActivityTimeline } from "./ActivityTimeline";
import { CuratedFeed } from "./CuratedFeed";
import { ProgressPeekBar } from "./ProgressPanel";
import { ConversationToc, useConversationTurns } from "./ConversationToc";

/** A request from outside the chat to jump to a step, e.g. from the review tab. */
export interface SessionChatNavigation {
  seq: number;
  turnId?: string;
}

interface SessionChatProps {
  jobId: string;
  jobState: string;
  sdk?: string;
  prompt?: string;
  promptTimestamp?: string;
  interactive: boolean;
  pausable: boolean;
  /** A persistent conversational session (the project orchestrator). */
  conversational?: boolean;
  mobileProgressOpen: boolean;
  onMobileProgressOpenChange: (open: boolean) => void;
  navigation?: SessionChatNavigation | null;
  onViewStepChanges?: (filePaths: string[], label: string, scrollToSeq?: number, turnId?: string) => void;
  /** Height of the chat column on phones, below whatever chrome sits above it. */
  mobileHeightClass?: string;
}

/**
 * The conversation with one agent session beside its Progress table of
 * contents. Job detail and the project orchestrator share it, so both read
 * the same way: the TOC on the left (a drawer on phones, opened from the peek
 * bar), the feed on the right, scrolling and selection kept in sync.
 */
export function SessionChat({
  jobId,
  jobState,
  sdk,
  prompt,
  promptTimestamp,
  interactive,
  pausable,
  conversational = false,
  mobileProgressOpen,
  onMobileProgressOpenChange,
  navigation,
  onViewStepChanges,
  mobileHeightClass = "h-[calc(100dvh-92px)]",
}: SessionChatProps) {
  const [scrollToTurnId, setScrollToTurnId] = useState<string | null>(null);
  const [selectedTurnId, setSelectedTurnId] = useState<string | null>(null);
  const [searchActive, setSearchActive] = useState(false);
  const [visibleTurnId, setVisibleTurnId] = useState<string | null>(null);
  useEffect(() => {
    setScrollToTurnId(null);
    setSelectedTurnId(null);
    setSearchActive(false);
    setVisibleTurnId(null);
  }, [jobId]);

  // Map a transcript turnId to the nearest Progress step turnId. Many
  // transcript turns have no step of their own; walking backward through the
  // transcript finds the closest preceding step.
  const activityTimeline = useStore((s) => s.activityTimelines[jobId]);
  const transcript = useStore((s) => s.transcript[jobId]);
  const stepTurnIds = useMemo(
    () => activityTimeline?.activities.flatMap((a) => a.steps.map((s) => s.turnId)) ?? [],
    [activityTimeline],
  );
  const stepTurnIdSet = useMemo(() => new Set(stepTurnIds), [stepTurnIds]);
  const mapToStepTurnId = useCallback((turnId: string | null): string | null => {
    if (!turnId || stepTurnIdSet.size === 0) return turnId;
    if (stepTurnIdSet.has(turnId)) return turnId;
    if (!transcript) return turnId;
    const idx = transcript.findIndex((e) => e.turnId === turnId);
    if (idx < 0) return turnId;
    for (let i = idx - 1; i >= 0; i--) {
      const tid = transcript[i]?.turnId;
      if (tid && stepTurnIdSet.has(tid)) return tid;
    }
    for (let i = idx + 1; i < transcript.length; i++) {
      const tid = transcript[i]?.turnId;
      if (tid && stepTurnIdSet.has(tid)) return tid;
    }
    return turnId;
  }, [stepTurnIdSet, transcript]);
  const visibleStepTurnId = useMemo(() => mapToStepTurnId(visibleTurnId), [visibleTurnId, mapToStepTurnId]);

  useEffect(() => {
    if (!navigation?.turnId) return;
    setSelectedTurnId(mapToStepTurnId(navigation.turnId));
    setSearchActive(true);
    // Only a new navigation request moves the selection, not a remapped step list.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [navigation]);

  const selectStep = useCallback((turnId: string) => {
    setScrollToTurnId(turnId);
    setSelectedTurnId(turnId);
  }, []);

  if (conversational) {
    return (
      <ConversationLayout
        jobId={jobId}
        jobState={jobState}
        sdk={sdk}
        interactive={interactive}
        pausable={pausable}
        tocOpen={mobileProgressOpen}
        onTocOpenChange={onMobileProgressOpenChange}
        mobileHeightClass={mobileHeightClass}
      />
    );
  }

  return (
    <div className="flex flex-row relative md:h-full md:min-h-0">
      <ActivityPanel
        jobId={jobId}
        jobState={jobState}
        selectedTurnId={selectedTurnId}
        searchActive={searchActive}
        visibleStepTurnId={visibleStepTurnId}
        onStepClick={selectStep}
      />
      {mobileProgressOpen && (
        <div className="md:hidden absolute inset-0 z-30 flex">
          <div className="w-[85%] max-w-xs h-full bg-card border-r border-border shadow-xl animate-slide-left overflow-hidden pt-1">
            <ActivityTimeline
              jobId={jobId}
              jobState={jobState}
              touch
              onStepClick={(turnId) => {
                onMobileProgressOpenChange(false);
                selectStep(turnId);
              }}
              selectedTurnId={selectedTurnId}
              searchActive={searchActive}
              visibleStepTurnId={visibleStepTurnId}
              headerLeading={
                <button
                  onClick={() => onMobileProgressOpenChange(false)}
                  aria-label="Close progress"
                  className="p-1 -m-1 text-muted-foreground hover:text-foreground shrink-0"
                >
                  <PanelLeftClose size={15} />
                </button>
              }
            />
          </div>
          <div className="flex-1 bg-black/40" onClick={() => onMobileProgressOpenChange(false)} />
        </div>
      )}
      <div className="flex flex-col gap-4 flex-1 min-w-0">
        <div className={`${mobileHeightClass} md:h-full min-h-[22rem] flex flex-col`}>
          <ProgressPeekBar jobId={jobId} jobState={jobState} onOpen={() => onMobileProgressOpenChange(true)} />
          <div className="flex-1 min-h-0">
            <CuratedFeed
              jobId={jobId}
              sdk={sdk}
              interactive={interactive}
              conversational={conversational}
              jobState={jobState}
              pausable={pausable}
              prompt={prompt}
              promptTimestamp={promptTimestamp}
              onViewStepChanges={onViewStepChanges}
              onSearchHighlight={(turnId) => {
                setSelectedTurnId(turnId ? mapToStepTurnId(turnId) : null);
                setSearchActive(turnId !== null);
              }}
              onVisibleTurnId={setVisibleTurnId}
              visibleStepTurnId={visibleStepTurnId}
              scrollToSeq={navigation?.seq ?? null}
              scrollToTurnId={scrollToTurnId}
              stepTurnIds={stepTurnIds}
            />
          </div>
        </div>
      </div>
    </div>
  );
}

/**
 * The orchestrator conversation: a searchable contents list of what you asked
 * beside the chat. No job progress, steps or session handoffs; it is a chat.
 */
function ConversationLayout({
  jobId,
  jobState,
  sdk,
  interactive,
  pausable,
  tocOpen,
  onTocOpenChange,
  mobileHeightClass,
}: {
  jobId: string;
  jobState: string;
  sdk?: string;
  interactive: boolean;
  pausable: boolean;
  tocOpen: boolean;
  onTocOpenChange: (open: boolean) => void;
  mobileHeightClass: string;
}) {
  const [scrollToAnchor, setScrollToAnchor] = useState<string | null>(null);
  // Contents exist only once the sidecar has titled an exchange.
  const hasContents = useConversationTurns(jobId).length > 0;
  useEffect(() => setScrollToAnchor(null), [jobId]);
  const jumpTo = useCallback((anchor: string) => {
    // Clear first so choosing the same entry twice scrolls again.
    setScrollToAnchor(null);
    requestAnimationFrame(() => setScrollToAnchor(anchor));
  }, []);

  return (
    <div className="relative flex flex-row md:h-full md:min-h-0">
      {hasContents && (
        <aside className="hidden md:flex w-64 shrink-0 flex-col border-r border-border">
          <ConversationToc jobId={jobId} activeAnchor={scrollToAnchor} onSelect={jumpTo} className="h-full" />
        </aside>
      )}
      {hasContents && tocOpen && (
        <div className="md:hidden absolute inset-0 z-30 flex">
          <div className="w-[85%] max-w-xs h-full bg-card border-r border-border shadow-xl animate-slide-left overflow-hidden flex flex-col">
            <div className="flex items-center justify-between px-3 pt-2">
              <span className="text-sm font-medium">Contents</span>
              <button
                type="button"
                onClick={() => onTocOpenChange(false)}
                aria-label="Close contents"
                className="p-2 -m-1 text-muted-foreground hover:text-foreground"
              >
                <PanelLeftClose size={15} />
              </button>
            </div>
            <ConversationToc
              jobId={jobId}
              activeAnchor={scrollToAnchor}
              onSelect={(anchor) => {
                onTocOpenChange(false);
                jumpTo(anchor);
              }}
              className="flex-1"
            />
          </div>
          <div className="flex-1 bg-black/40" onClick={() => onTocOpenChange(false)} />
        </div>
      )}
      <div className={`${mobileHeightClass} md:h-full min-h-[22rem] flex-1 min-w-0 flex flex-col`}>
        {hasContents && (
          <button
            type="button"
            onClick={() => onTocOpenChange(true)}
            className="md:hidden flex items-center gap-2 border-b border-border px-3 py-2 text-sm text-muted-foreground min-h-[44px]"
          >
            <ListTree size={14} aria-hidden="true" />
            Contents
          </button>
        )}
        <div className="flex-1 min-h-0">
          <CuratedFeed
            jobId={jobId}
            sdk={sdk}
            interactive={interactive}
            conversational
            jobState={jobState}
            pausable={pausable}
            scrollToAnchor={scrollToAnchor}
          />
        </div>
      </div>
    </div>
  );
}
