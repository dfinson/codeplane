import { useEffect, useMemo, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { Plus } from "lucide-react";
import { fetchProjectBoard, fetchProjectBoardApprovals, fetchProjectBoardDeliveries, fetchProjectBoardPage } from "../api/client";
import type { ProjectBoard as Board, ProjectBoardColumn, ProjectBoardItem, ProjectBoardPage } from "../api/types";
import { useStore } from "../store";
import { Button } from "./ui/button";
import { KanbanSkeleton } from "./KanbanSkeleton";
import { TaskLinkInspector } from "./TaskLinkInspector";
import { TrackerOperation } from "./TrackerSyncPanel";
import { JobLineage } from "./JobLineage";
import type { LineageJob } from "./JobLineage";

const columns: Array<{ id: ProjectBoardColumn; title: string }> = [
  { id: "ready_blocked", title: "Ready / blocked" },
  { id: "in_progress", title: "In Progress" },
  { id: "needs_decision", title: "Needs a decision" },
  { id: "failed", title: "Failed" },
];

export function RepoBoard() {
  const { projectId, taskLinkId } = useParams<{ projectId: string; taskLinkId?: string }>();
  return projectId ? <ProjectBoard key={projectId} projectId={projectId} taskId={taskLinkId} /> :
    <p role="alert">No Project was selected.</p>;
}

function ProjectBoard({ projectId, taskId }: { projectId: string; taskId?: string }) {
  const board = useStore((state) => state.projectBoards[projectId]);
  const version = useStore((state) => state.projectBoardVersion);
  const connection = useStore((state) => state.connectionStatus);
  const [refresh, setRefresh] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  useEffect(() => {
    const timer = window.setInterval(() => setRefresh((value) => value + 1), 30000);
    return () => window.clearInterval(timer);
  }, []);
  const boardPages = useStore((state) => state.projectBoardPages);
  const boardJobs = useMemo(() => {
    const pages = [...Object.values(board?.columns ?? {})];
    for (const [key, page] of Object.entries(boardPages)) {
      if ((JSON.parse(key) as unknown[])[0] === projectId) pages.push(page);
    }
    const jobs = new Map<string, LineageJob>();
    for (const page of pages) for (const item of page?.items ?? []) if (item.job) jobs.set(item.job.id, item.job);
    return [...jobs.values()];
  }, [board, boardPages, projectId]);
  useEffect(() => {
    const controller = new AbortController();
    if (!useStore.getState().projectBoards[projectId]) setLoading(true);
    setError(null);
    const timer = setTimeout(() => {
      fetchProjectBoard(projectId, controller.signal).then((value) => {
        if (controller.signal.aborted) return;
        if (value.project.id !== projectId) throw new Error("Board response belongs to a different Project.");
        useStore.setState((state) => ({ projectBoards: { ...state.projectBoards, [projectId]: value } }));
      }).catch((cause: unknown) => { if (!controller.signal.aborted) setError(String(cause)); })
        .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    }, 150);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [projectId, version, connection, refresh]);
  const params = new URLSearchParams({ projectId });
  if (board?.project.repoPaths.length === 1) params.set("repo", board.project.repoPaths[0]!);
  if (!board && loading) return <KanbanSkeleton />;
  return <div className="space-y-4">
    <header className="flex flex-wrap items-center gap-2">
      {board && <p className="min-w-0 flex-1 text-xs text-muted-foreground" aria-label="Persisted Project totals">
        {plural(board.totals.taskCount, "task")} / {plural(board.totals.linkedJobCount, "linked job")} / {plural(board.totals.standaloneJobCount, "standalone job")} / {board.totals.reviewJobCount} in review
      </p>}
      <div className="ml-auto flex gap-2">
        <Button asChild size="sm" variant="outline"><Link to="/recipes">Recipes</Link></Button>
        <Button asChild size="sm"><Link to={`/jobs/new?${params}`}><Plus size={14} />New Job</Link></Button>
      </div>
    </header>
    {error && <div role="alert" className="rounded-lg border border-destructive/40 p-3 text-sm">Couldn't refresh the board: {error}. <Button size="sm" variant="outline" onClick={() => setRefresh((value) => value + 1)}>Retry</Button></div>}
    {board && <>
      {taskId && <div><TaskLinkInspector projectId={projectId} taskId={taskId} /><Button asChild size="sm" variant="ghost"><Link to={`/projects/id/${encodeURIComponent(projectId)}/board`}>Close task inspector</Link></Button></div>}
      <div className="pb-2">
        <div className="grid grid-cols-1 items-stretch gap-3 sm:grid-cols-2 xl:grid-cols-4">
        {columns.map((column) => <BoardColumn key={column.id} projectId={projectId} column={column} board={board} version={version + refresh} connection={connection} boardJobs={boardJobs} />)}
        </div>
      </div>
      <ProjectAttention projectId={projectId} board={board} version={version + refresh} connection={connection} />
    </>}
  </div>;
}

function WorkCard({ item, projectId, boardJobs }: { item: ProjectBoardItem; projectId: string; boardJobs: LineageJob[] }) {
  const job = item.job;
  const label = item.tasks[0]?.storyNodeId ?? item.tasks[0]?.trackerTicketRef ?? job?.title ?? job?.id ?? item.id;
  const jobUrl = job ? `/jobs/${encodeURIComponent(job.id)}` : null;
  return <article className="space-y-2 rounded-lg border border-border bg-card p-3 text-sm" aria-label={`Work item: ${label}`}>
    <h3 className="break-words font-semibold">{label}</h3>
    {item.tasks.map((task) => <div key={task.id} className="flex flex-wrap items-center justify-between gap-2">
      <span className="text-xs text-muted-foreground">Task {task.storyNodeId ?? task.trackerTicketRef ?? task.id}: {task.state}</span>
      <Link className="text-xs text-primary underline" to={`/projects/id/${encodeURIComponent(projectId)}/board/task/${encodeURIComponent(task.id)}`}>Inspect task</Link>
    </div>)}
    {item.taskCount > item.tasks.length && <p className="text-xs text-muted-foreground">{item.taskCount} linked tasks, showing {item.tasks.length} identifiers.</p>}
    {job && <div className="space-y-1">
      <p className="text-xs">Job: {job.state}{job.resolution ? ` / delivery: ${job.resolution}` : ""}{job.archivedAt ? " / archived" : ""}</p>
      <p className="break-all text-xs text-muted-foreground">{job.repo} {job.branch ? `/ ${job.branch}` : ""}</p>
      <JobLineage jobId={job.id} parentJobId={job.parentJobId} related={boardJobs} interactive />
      {job.failureReason && <p className="text-xs text-destructive">{job.failureReason}</p>}
    </div>}
    {item.hasFailure && !job?.failureReason && <p className="text-xs text-destructive">Failed</p>}
    {item.pendingApprovalCount > 0 && <p className="text-xs text-amber-500">{plural(item.pendingApprovalCount, "approval")} waiting</p>}
    {item.deliveryAttentionCount > 0 && <p className="text-xs text-amber-500">{plural(item.deliveryAttentionCount, "tracker update")} need attention</p>}
    {item.recipe && <div className="space-y-1 border-t border-border pt-2">
      <p className="text-xs font-medium">{item.recipe.name} / revision {item.recipe.revision} / {item.recipe.state}</p>
      {item.recipe.reason && <p className="text-xs text-muted-foreground">{item.recipe.reason}</p>}
      {item.recipe.steps.map((step) => <p key={step.id} className="text-xs"><Link className="text-primary underline" to={`${jobUrl}?${new URLSearchParams({ run: item.recipe!.runId, step: step.id })}`}>{step.title}</Link>: {step.state}{step.reason ? ` / ${step.reason}` : ""}</p>)}
      {item.recipe.remainingStepCount > 0 && <p className="text-xs text-muted-foreground">{item.recipe.remainingStepCount} more step states in the run inspector.</p>}
    </div>}
    {jobUrl && <Button asChild size="sm" variant="outline"><Link to={jobUrl}>Open Job{item.recipe ? " and run" : ""}</Link></Button>}
  </article>;
}

function plural(count: number, noun: string) {
  return `${count} ${noun}${count === 1 ? "" : "s"}`;
}

function BoardColumn({ projectId, column, board, version, connection, boardJobs }: {
  projectId: string; column: { id: ProjectBoardColumn; title: string }; board: Board; version: number; connection: string; boardJobs: LineageJob[];
}) {
  const [after, setAfter] = useState("");
  const [refresh, setRefresh] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const key = JSON.stringify([projectId, column.id, after]);
  const cached = useStore((state) => state.projectBoardPages[key]);
  const page: ProjectBoardPage | undefined = after ? cached : board.columns[column.id];
  useEffect(() => {
    if (!after) return;
    const controller = new AbortController();
    setError(null);
    setLoading(true);
    fetchProjectBoardPage(projectId, column.id, after, controller.signal).then((value) => {
      if (!controller.signal.aborted) useStore.setState((state) => ({ projectBoardPages: { ...state.projectBoardPages, [key]: value } }));
    }).catch((cause: unknown) => { if (!controller.signal.aborted) setError(String(cause)); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [projectId, column.id, after, key, version, refresh, connection]);
  return <section aria-label={column.title} className="min-h-24 md:min-h-72 space-y-3 rounded-xl bg-muted/40 p-3">
    <h2 className="flex items-center justify-between gap-2 text-sm font-semibold">{column.title}<span className="rounded-full bg-muted px-2 py-0.5 text-xs">{board.totals.workCounts[column.id] ?? 0}</span></h2>
    {page?.items.map((item) => <WorkCard key={item.id} projectId={projectId} item={item} boardJobs={boardJobs} />)}
    {page?.items.length === 0 && <p className="rounded-lg border border-dashed border-border px-3 py-5 text-center text-xs text-muted-foreground">No work here yet.</p>}
    {loading && <p role="status" className="text-xs text-muted-foreground">Reading this column...</p>}
    {error && <div role="alert"><p className="text-xs text-destructive">{error}</p><Button size="sm" variant="outline" onClick={() => setRefresh((value) => value + 1)}>Retry page</Button></div>}
    <div className="flex flex-wrap gap-2">
      {after && <Button size="sm" variant="outline" onClick={() => setAfter("")}>First page</Button>}
      {page?.nextCursor && <Button size="sm" variant="outline" disabled={loading} onClick={() => setAfter(page.nextCursor!)}>More work</Button>}
    </div>
  </section>;
}

function ProjectAttention({ projectId, board, version, connection }: { projectId: string; board: Board; version: number; connection: string }) {
  const [approvalAfter, setApprovalAfter] = useState("");
  const [deliveryAfter, setDeliveryAfter] = useState("");
  const [refresh, setRefresh] = useState(0);
  const [approvalError, setApprovalError] = useState<string | null>(null);
  const [deliveryError, setDeliveryError] = useState<string | null>(null);
  const approvalKey = JSON.stringify([projectId, approvalAfter]);
  const deliveryKey = JSON.stringify([projectId, deliveryAfter]);
  const approvals = useStore((state) => state.projectApprovalPages[approvalKey]);
  const deliveries = useStore((state) => state.projectDeliveryPages[deliveryKey]);
  useEffect(() => {
    const controller = new AbortController();
    setApprovalError(null);
    fetchProjectBoardApprovals(projectId, approvalAfter, controller.signal).then((value) => {
      if (!controller.signal.aborted) useStore.setState((state) => ({ projectApprovalPages: { ...state.projectApprovalPages, [approvalKey]: value } }));
    }).catch((cause: unknown) => { if (!controller.signal.aborted) setApprovalError(String(cause)); });
    return () => controller.abort();
  }, [projectId, approvalAfter, approvalKey, version, refresh, connection]);
  useEffect(() => {
    const controller = new AbortController();
    setDeliveryError(null);
    fetchProjectBoardDeliveries(projectId, deliveryAfter, controller.signal).then((value) => {
      if (controller.signal.aborted) return;
      useStore.getState().hydrateTrackerOperations(value.items);
      useStore.setState((state) => ({ projectDeliveryPages: { ...state.projectDeliveryPages, [deliveryKey]: value } }));
    }).catch((cause: unknown) => { if (!controller.signal.aborted) setDeliveryError(String(cause)); });
    return () => controller.abort();
  }, [projectId, deliveryAfter, deliveryKey, version, refresh, connection]);
  // A paged cursor keeps the section (and its reset buttons) visible even when
  // the later page is empty after items were resolved elsewhere.
  const hasContent = board.totals.pendingApprovalCount > 0 || board.totals.deliveryAttentionCount > 0
    || !!approvals?.items.length || !!deliveries?.items.length || !!approvalError || !!deliveryError
    || !!approvalAfter || !!deliveryAfter;
  if (!hasContent) return null;
  return <section className="space-y-3 rounded-lg border border-amber-500/30 bg-card p-4" aria-label="Project attention queue">
    <header className="flex flex-wrap items-center justify-between gap-2">
      <h2 className="text-sm font-semibold">Needs your attention</h2>
      {(approvalError || deliveryError) && <Button size="sm" variant="outline" onClick={() => setRefresh((value) => value + 1)}>Retry</Button>}
    </header>
    <p className="text-xs text-muted-foreground">{plural(board.totals.pendingApprovalCount, "pending approval")} / {plural(board.totals.deliveryAttentionCount, "tracker update")} need attention</p>
    {approvalError && <p role="alert" className="text-sm text-destructive">Approval read failed: {approvalError}</p>}
    {approvals?.items.map((approval) => <article key={approval.id} className="flex flex-wrap items-start justify-between gap-3 rounded-md border border-border p-3 text-sm">
      <div className="min-w-0 flex-1 space-y-1">
        <h3 className="font-medium">{approval.description}</h3>
        {approval.proposedAction && <details><summary className="cursor-pointer text-xs text-muted-foreground">Show details</summary><pre className="mt-2 max-h-40 overflow-auto whitespace-pre-wrap break-words rounded bg-muted/50 p-2 font-mono text-xs">{approval.proposedAction}</pre></details>}
      </div>
      <Button asChild size="sm"><Link to={`/jobs/${encodeURIComponent(approval.jobId)}`}>Review in job</Link></Button>
    </article>)}
    <div className="flex gap-2">
      {approvalAfter && <Button size="sm" variant="outline" onClick={() => setApprovalAfter("")}>First approvals</Button>}
      {approvals?.nextCursor && <Button size="sm" variant="outline" onClick={() => setApprovalAfter(approvals.nextCursor!)}>More approvals</Button>}
    </div>
    {deliveryError && <p role="alert" className="text-sm text-destructive">Delivery read failed: {deliveryError}</p>}
    {deliveries?.items.map((operation) => <TrackerOperation key={operation.id} operation={operation} />)}
    <div className="flex gap-2">
      {deliveryAfter && <Button size="sm" variant="outline" onClick={() => setDeliveryAfter("")}>First deliveries</Button>}
      {deliveries?.nextCursor && <Button size="sm" variant="outline" onClick={() => setDeliveryAfter(deliveries.nextCursor!)}>More deliveries</Button>}
    </div>
  </section>;
}
