import { useState, useMemo, useRef, useEffect, type KeyboardEvent as ReactKeyboardEvent } from "react";
import { useHotkeys } from "react-hotkeys-hook";
import { Search, ArrowDownUp } from "lucide-react";
import { useShallow } from "zustand/react/shallow";
import { useStore, selectSignoffJobs, selectActiveJobs, selectAttentionJobs } from "../store";
import type { JobSummary } from "../store";
import { KanbanColumn } from "./KanbanColumn";
import { KANBAN_COLUMNS } from "../constants/kanban";
import { Input } from "./ui/input";
import { Button } from "./ui/button";

type SortKey = "newest" | "oldest" | "updated" | "alpha";

const SORT_OPTIONS: { key: SortKey; label: string }[] = [
  { key: "newest", label: "Newest" },
  { key: "oldest", label: "Oldest" },
  { key: "updated", label: "Recently Updated" },
  { key: "alpha", label: "A → Z" },
];

function sortJobs(jobs: JobSummary[], sort: SortKey): JobSummary[] {
  const copy = [...jobs];
  switch (sort) {
    case "newest":
      return copy.sort((a, b) => new Date(b.createdAt).getTime() - new Date(a.createdAt).getTime());
    case "oldest":
      return copy.sort((a, b) => new Date(a.createdAt).getTime() - new Date(b.createdAt).getTime());
    case "updated":
      return copy.sort((a, b) => new Date(b.updatedAt).getTime() - new Date(a.updatedAt).getTime());
    case "alpha":
      return copy.sort((a, b) => (a.title ?? a.id).localeCompare(b.title ?? b.id));
  }
}

function filterJobs(jobs: JobSummary[], query: string): JobSummary[] {
  if (!query.trim()) return jobs;
  const q = query.trim().toLowerCase();
  return jobs.filter(
    (j) =>
      (j.title ?? "").toLowerCase().includes(q) ||
      j.id.toLowerCase().includes(q) ||
      (j.repo ?? "").toLowerCase().includes(q) ||
      (j.branch ?? "").toLowerCase().includes(q) ||
      j.prompt.toLowerCase().includes(q),
  );
}

export function KanbanBoard() {
  const activeJobs = useStore(useShallow(selectActiveJobs));
  const signoffJobs = useStore(useShallow(selectSignoffJobs));
  const attentionJobs = useStore(useShallow(selectAttentionJobs));

  const [query, setQuery] = useState("");
  const [sort, setSort] = useState<SortKey>("newest");
  const [sortOpen, setSortOpen] = useState(false);
  const filterInputRef = useRef<HTMLInputElement>(null);

  // "/" focuses the filter input (skip when already inside an input/textarea)
  useHotkeys("/", () => {
    const active = document.activeElement;
    if (active && (active.tagName === "INPUT" || active.tagName === "TEXTAREA")) return;
    filterInputRef.current?.focus();
  }, { preventDefault: true, useKey: true });

  const process = (jobs: JobSummary[]) => sortJobs(filterJobs(jobs, query), sort);

  // eslint-disable-next-line react-hooks/exhaustive-deps
  const filteredActive = useMemo(() => process(activeJobs), [activeJobs, query, sort]);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const filteredSignoff = useMemo(() => process(signoffJobs), [signoffJobs, query, sort]);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const filteredAttention = useMemo(() => process(attentionJobs), [attentionJobs, query, sort]);

  const currentSortLabel = SORT_OPTIONS.find((o) => o.key === sort)!.label;
  const hasQuery = !!query.trim();

  const sortRef = useRef<HTMLDivElement>(null);
  const sortButtonRef = useRef<HTMLButtonElement>(null);
  const optionRefs = useRef<(HTMLButtonElement | null)[]>([]);

  const closeSort = (returnFocus: boolean) => {
    setSortOpen(false);
    if (returnFocus) sortButtonRef.current?.focus();
  };

  const chooseSort = (key: SortKey) => {
    setSort(key);
    closeSort(true);
  };

  useEffect(() => {
    if (!sortOpen) return;
    const selected = SORT_OPTIONS.findIndex((o) => o.key === sort);
    optionRefs.current[Math.max(selected, 0)]?.focus();
    const onPointerDown = (e: PointerEvent) => {
      if (sortRef.current && !sortRef.current.contains(e.target as Node)) closeSort(false);
    };
    document.addEventListener("pointerdown", onPointerDown);
    return () => document.removeEventListener("pointerdown", onPointerDown);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sortOpen]);

  const onSortListKeyDown = (e: ReactKeyboardEvent<HTMLDivElement>) => {
    const current = optionRefs.current.findIndex((el) => el === document.activeElement);
    const last = SORT_OPTIONS.length - 1;
    let next: number | null = null;
    if (e.key === "ArrowDown") next = current >= last ? 0 : current + 1;
    else if (e.key === "ArrowUp") next = current <= 0 ? last : current - 1;
    else if (e.key === "Home") next = 0;
    else if (e.key === "End") next = last;
    else if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      closeSort(true);
      return;
    } else if (e.key === "Tab") {
      closeSort(false);
      return;
    }
    if (next != null) {
      e.preventDefault();
      optionRefs.current[next]?.focus();
    }
  };

  return (
    <div className="flex flex-col gap-3 h-[calc(100dvh-140px)] max-md:hidden">
      {/* Toolbar */}
      <div className="flex items-center gap-2 shrink-0">
        <div className="relative flex-1">
          <Search size={14} className="absolute left-2.5 top-1/2 -translate-y-1/2 text-muted-foreground pointer-events-none" />
          <Input
            ref={filterInputRef}
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Escape") {
                setQuery("");
                filterInputRef.current?.blur();
              }
            }}
            placeholder="Filter active jobs…"
            className="pl-8 pr-8 h-8 text-sm"
          />
          {!query && (
            <kbd className="pointer-events-none absolute right-2 top-1/2 -translate-y-1/2 hidden md:inline rounded border border-border px-1 py-px font-mono text-[0.6875rem] text-muted-foreground leading-none">
              /
            </kbd>
          )}
        </div>
        <div className="relative" ref={sortRef}>
          <Button
            ref={sortButtonRef}
            variant="outline"
            size="sm"
            className="h-8 gap-1.5 text-xs"
            onClick={() => setSortOpen((v) => !v)}
            onKeyDown={(e) => {
              if (e.key === "ArrowDown" || e.key === "ArrowUp") {
                e.preventDefault();
                setSortOpen(true);
              }
            }}
            aria-haspopup="listbox"
            aria-expanded={sortOpen}
            aria-label={`Sort by: ${currentSortLabel}`}
          >
            <ArrowDownUp size={12} />
            {currentSortLabel}
          </Button>
          {sortOpen && (
            <div
              role="listbox"
              aria-label="Sort options"
              onKeyDown={onSortListKeyDown}
              className="absolute right-0 top-full mt-1 z-50 min-w-[160px] rounded-md border border-border bg-popover shadow-md py-1"
            >
              {SORT_OPTIONS.map((opt, i) => (
                <button
                  key={opt.key}
                  ref={(el) => { optionRefs.current[i] = el; }}
                  role="option"
                  aria-selected={sort === opt.key}
                  tabIndex={sort === opt.key ? 0 : -1}
                  className={`w-full text-left px-3 py-1.5 text-xs hover:bg-accent focus:bg-accent focus:outline-none transition-colors ${sort === opt.key ? "text-primary font-medium" : "text-foreground"}`}
                  onClick={() => chooseSort(opt.key)}
                >
                  {opt.label}
                </button>
              ))}
            </div>
          )}
        </div>
      </div>

      {/* Board */}
      <div className="grid grid-cols-3 gap-3 flex-1 min-h-0 max-lg:grid-cols-2">
        <KanbanColumn title={KANBAN_COLUMNS.IN_PROGRESS} jobs={filteredActive} filtered={hasQuery && activeJobs.length > 0} />
        <KanbanColumn title={KANBAN_COLUMNS.AWAITING_INPUT} jobs={filteredSignoff} filtered={hasQuery && signoffJobs.length > 0} />
        <KanbanColumn title={KANBAN_COLUMNS.FAILED} jobs={filteredAttention} filtered={hasQuery && attentionJobs.length > 0} />
      </div>
    </div>
  );
}
