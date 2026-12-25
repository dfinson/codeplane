import { useMemo, useRef, type ReactNode } from "react";
import { useHotkeys } from "react-hotkeys-hook";
import { Search, ArrowDownUp, FolderGit2, X } from "lucide-react";
import { useShallow } from "zustand/react/shallow";
import { useStore, selectSignoffJobs, selectActiveJobs, selectAttentionJobs } from "../store";
import { KanbanColumn } from "./KanbanColumn";
import { BoardView } from "./BoardView";
import { KANBAN_COLUMNS } from "../constants/kanban";
import { Input } from "./ui/input";
import { Button } from "./ui/button";
import { Tooltip } from "./ui/tooltip";
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuLabel, DropdownMenuRadioGroup, DropdownMenuRadioItem, DropdownMenuTrigger,
} from "./ui/dropdown-menu";
import { SORT_OPTIONS, useBoardFilters, type SortKey } from "../hooks/useBoardFilters";
import { pathBasename } from "../lib/paths";
import { useJobCardProps } from "../hooks/useJobCardProps";

const ALL_REPOS = "__all__";

/**
 * Repo filter. The picker appears only when the scope spans more than one
 * repository; an active filter is always shown so it can be cleared.
 */
export function RepoFilter({ repoPaths, repo, onChange, className }: {
  repoPaths: string[];
  repo: string | null;
  onChange: (repo: string | null) => void;
  className?: string;
}) {
  const label = repo ? pathBasename(repo) || repo : "All repos";
  if (repoPaths.length < 2) {
    if (!repo) return null;
    return (
      <Tooltip content={`Clear the ${label} repository filter`}>
        <Button variant="outline" size="sm" className={className ?? "h-8 gap-1.5 text-xs"} onClick={() => onChange(null)} aria-label={`Clear repository filter ${label}`}>
          <FolderGit2 size={12} />
          <span className="max-w-[10rem] truncate">{label}</span>
          <X size={12} />
        </Button>
      </Tooltip>
    );
  }
  return (
    <DropdownMenu>
      <Tooltip content={repo ? `Filtered to ${label}. Choose another repository` : "Filter by repository"}>
        <DropdownMenuTrigger asChild>
          <Button variant="outline" size="sm" className={className ?? "h-8 gap-1.5 text-xs"} aria-label={`Repository: ${label}`}>
            <FolderGit2 size={12} />
            <span className="max-w-[10rem] truncate">{label}</span>
          </Button>
        </DropdownMenuTrigger>
      </Tooltip>
      <DropdownMenuContent align="end">
        <DropdownMenuLabel>Repository</DropdownMenuLabel>
        <DropdownMenuRadioGroup value={repo ?? ALL_REPOS} onValueChange={(v) => onChange(v === ALL_REPOS ? null : v)}>
          <DropdownMenuRadioItem value={ALL_REPOS}>All repos</DropdownMenuRadioItem>
          {repoPaths.map((path) => (
            <DropdownMenuRadioItem key={path} value={path}>{pathBasename(path)}</DropdownMenuRadioItem>
          ))}
        </DropdownMenuRadioGroup>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

export interface KanbanBoardProps {
  /** Extra cards rendered at the top of In Progress (planned tasks), with their count. */
  inProgressPrepend?: ReactNode;
  inProgressPrependCount?: number;
}

export function KanbanBoard({ inProgressPrepend, inProgressPrependCount = 0 }: KanbanBoardProps = {}) {
  const activeJobs = useStore(useShallow(selectActiveJobs));
  const signoffJobs = useStore(useShallow(selectSignoffJobs));
  const attentionJobs = useStore(useShallow(selectAttentionJobs));
  const filters = useBoardFilters();
  const { query, sort, repo, process, inScopeOnly, scope } = filters;
  const { onOpen, identityOf, decisionOf } = useJobCardProps();
  const filterInputRef = useRef<HTMLInputElement>(null);

  // "/" focuses the filter input (skip when already inside an input/textarea)
  useHotkeys("/", () => {
    const active = document.activeElement;
    if (active && (active.tagName === "INPUT" || active.tagName === "TEXTAREA")) return;
    filterInputRef.current?.focus();
  }, { preventDefault: true, useKey: true });

  const filteredActive = useMemo(() => process(activeJobs), [activeJobs, process]);
  const filteredSignoff = useMemo(() => process(signoffJobs), [signoffJobs, process]);
  const filteredAttention = useMemo(() => process(attentionJobs), [attentionJobs, process]);
  const scopedActive = useMemo(() => inScopeOnly(activeJobs).length, [activeJobs, inScopeOnly]);
  const scopedSignoff = useMemo(() => inScopeOnly(signoffJobs).length, [signoffJobs, inScopeOnly]);
  const scopedAttention = useMemo(() => inScopeOnly(attentionJobs).length, [attentionJobs, inScopeOnly]);

  const currentSortLabel = SORT_OPTIONS.find((o) => o.key === sort)!.label;
  const hasQuery = !!query.trim();

  return (
    <div className="flex flex-col gap-3 h-[calc(100dvh-140px)] max-md:hidden">
      {/* Toolbar */}
      <div className="flex items-center gap-2 shrink-0">
        <div className="relative flex-1">
          <Search size={14} className="absolute left-2.5 top-1/2 -translate-y-1/2 text-muted-foreground pointer-events-none" />
          <Input
            ref={filterInputRef}
            value={query}
            onChange={(e) => filters.setQuery(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Escape") {
                filters.setQuery("");
                filterInputRef.current?.blur();
              }
            }}
            placeholder="Filter active jobs…"
            aria-label="Filter active jobs"
            className="pl-8 pr-8 h-8 text-sm"
          />
          {!query && (
            <kbd className="pointer-events-none absolute right-2 top-1/2 -translate-y-1/2 hidden md:inline rounded border border-border px-1 py-px font-mono text-[0.75rem] text-muted-foreground leading-none">
              /
            </kbd>
          )}
        </div>
        <RepoFilter repoPaths={scope.repoPaths} repo={repo} onChange={filters.setRepo} />
        <DropdownMenu>
          <Tooltip content="Sort jobs">
            <DropdownMenuTrigger asChild>
              <Button variant="outline" size="sm" className="h-8 gap-1.5 text-xs" aria-label={`Sort by: ${currentSortLabel}`}>
                <ArrowDownUp size={12} />
                {currentSortLabel}
              </Button>
            </DropdownMenuTrigger>
          </Tooltip>
          <DropdownMenuContent align="end" aria-label="Sort options">
            <DropdownMenuRadioGroup value={sort} onValueChange={(v) => filters.setSort(v as SortKey)}>
              {SORT_OPTIONS.map((opt) => (
                <DropdownMenuRadioItem key={opt.key} value={opt.key}>{opt.label}</DropdownMenuRadioItem>
              ))}
            </DropdownMenuRadioGroup>
          </DropdownMenuContent>
        </DropdownMenu>
      </div>

      {/* Board */}
      <BoardView filters={filters} jobs={[...activeJobs, ...signoffJobs, ...attentionJobs]}
        cards={{ onOpen, identityOf, decisionOf }} plans={inProgressPrepend} planCount={inProgressPrependCount}>
      <div className="grid grid-cols-3 gap-3 flex-1 min-h-0 max-lg:grid-cols-2">
        <KanbanColumn
          title={KANBAN_COLUMNS.IN_PROGRESS}
          jobs={filteredActive}
          onOpen={onOpen}
          identityOf={identityOf} decisionOf={decisionOf}
          filtered={hasQuery && scopedActive > 0}
          prepend={inProgressPrepend}
          prependCount={inProgressPrependCount}
        />
        <KanbanColumn title={KANBAN_COLUMNS.AWAITING_INPUT} jobs={filteredSignoff} onOpen={onOpen} identityOf={identityOf} decisionOf={decisionOf} filtered={hasQuery && scopedSignoff > 0} />
        <KanbanColumn title={KANBAN_COLUMNS.FAILED} jobs={filteredAttention} onOpen={onOpen} identityOf={identityOf} decisionOf={decisionOf} filtered={hasQuery && scopedAttention > 0} />
      </div>
      </BoardView>
    </div>
  );
}
