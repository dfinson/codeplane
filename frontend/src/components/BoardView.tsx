import type { ReactNode } from "react";
import type { JobSummary } from "../store";
import type { useBoardFilters } from "../hooks/useBoardFilters";
import type { useJobCardProps } from "../hooks/useJobCardProps";
import { Button } from "./ui/button";
import { KanbanColumn } from "./KanbanColumn";

type Position = NonNullable<JobSummary["factory"]>;

function keyOf(position: Position) {
  return `${position.sourceId}:${position.workflowId}`;
}

/** Only change the grouping. Standard and Factory share the same jobs and card actions. */
export function BoardView({ filters, jobs, cards, plans, planCount, children }: {
  filters: ReturnType<typeof useBoardFilters>;
  jobs: JobSummary[];
  cards: ReturnType<typeof useJobCardProps>;
  plans?: ReactNode;
  planCount: number;
  children: ReactNode;
}) {
  const flows = new Map<string, Position>();
  if (filters.factory) {
    for (const { factory } of filters.inScopeOnly(jobs)) {
      if (factory) flows.set(keyOf(factory), factory);
    }
  }
  const keys = [...flows.keys()].sort();
  const selected = filters.workflow && flows.has(filters.workflow) ? filters.workflow : keys[0];
  const current = selected ? flows.get(selected) : undefined;
  const phases = current?.phases ?? [];
  const columns = phases.map((title) => ({ title, jobs: [] as JobSummary[] }));
  const unknown: JobSummary[] = [];
  const other: JobSummary[] = [];
  if (filters.factory) {
    for (const job of filters.process(jobs)) {
      const position = job.factory;
      if (!position || keyOf(position) !== selected) {
        other.push(job);
      } else {
        const index = position.phase ? phases.indexOf(position.phase) : -1;
        (columns[index]?.jobs ?? unknown).push(job);
      }
    }
  }
  return (
    <>
      <div className="flex flex-wrap items-center gap-2 shrink-0 max-md:mb-3">
        <div className="inline-flex gap-1 rounded-lg bg-muted p-1" role="group" aria-label="Board view">
          {["Standard", "Factory"].map((label) => {
            const active = filters.factory === (label === "Factory");
            return (
              <Button key={label} size="sm" variant={active ? "outline" : "ghost"}
                aria-pressed={active} onClick={() => filters.setFactory(label === "Factory")}>
                {label}
              </Button>
            );
          })}
        </div>
        {keys.length > 1 ? (
          <select aria-label="Factory workflow" className="max-w-full rounded-md border border-border bg-background p-2 text-sm"
            value={selected} onChange={(event) => filters.setWorkflow(event.target.value)}>
            {keys.map((key) => {
              const flow = flows.get(key)!;
              return <option key={key} value={key}>{flow.sourceName} / {flow.workflowName}</option>;
            })}
          </select>
        ) : current && <span className="truncate text-sm">{current.sourceName} / {current.workflowName}</span>}
      </div>
      {!filters.factory ? children : (
        <div className="flex min-h-0 flex-1 gap-3 overflow-auto max-md:flex-col [&>*]:shrink-0 max-md:[&>*]:h-auto md:[&>*]:w-80 [&_span]:break-words">
          {columns.map((column) => <KanbanColumn key={column.title} {...column} {...cards} />)}
          {unknown.length > 0 && <KanbanColumn title="Unknown phase" jobs={unknown} {...cards} />}
          {(other.length > 0 || plans || !current) && (
            <KanbanColumn title="Other jobs" jobs={other} prepend={plans} prependCount={planCount} {...cards} />
          )}
        </div>
      )}
    </>
  );
}
