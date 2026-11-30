import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { fetchProjectTaskLinks, fetchTaskLinkInspection, startTaskLink } from "../api/client";
import type { TaskLinkResponse } from "../api/types";
import { useStore } from "../store";
import { selectTaskLinkVersion } from "../store/selectors";
import { Button } from "./ui/button";

function taskLabel(task: Pick<TaskLinkResponse, "id" | "storyNodeId" | "trackerTicketRef">): string {
  return task.storyNodeId ?? task.trackerTicketRef ?? task.id;
}

interface ChainEntry {
  task: TaskLinkResponse;
  depth: number;
}

/** Orders a chain's tasks by dependency depth (longest predecessor path), then creation time. */
function orderTaskChain(tasks: TaskLinkResponse[], chainRootId: string): ChainEntry[] {
  const members = tasks.filter((task) => task.chainRootId === chainRootId);
  const byId = new Map(members.map((task) => [task.id, task]));
  const depths = new Map<string, number>();
  const visiting = new Set<string>();
  const depthOf = (id: string): number => {
    const known = depths.get(id);
    if (known !== undefined) return known;
    if (visiting.has(id)) return 0;
    visiting.add(id);
    const task = byId.get(id);
    let depth = 0;
    for (const predecessor of task?.dependsOn ?? []) {
      if (byId.has(predecessor)) depth = Math.max(depth, depthOf(predecessor) + 1);
    }
    visiting.delete(id);
    depths.set(id, depth);
    return depth;
  };
  return members
    .map((task) => ({ task, depth: depthOf(task.id) }))
    .sort((a, b) => a.depth - b.depth || a.task.createdAt.localeCompare(b.task.createdAt) || a.task.id.localeCompare(b.task.id));
}

function TaskChain({ projectId, task, refresh }: { projectId: string; task: TaskLinkResponse; refresh: unknown }) {
  const [links, setLinks] = useState<TaskLinkResponse[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let disposed = false;
    setError(null);
    fetchProjectTaskLinks(projectId).then((value) => {
      if (!disposed) setLinks(value.items);
    }).catch((cause: unknown) => { if (!disposed) setError(String(cause)); });
    return () => { disposed = true; };
  }, [projectId, refresh]);
  const chain = useMemo(() => links ? orderTaskChain(links, task.chainRootId) : [], [links, task.chainRootId]);
  const successors = useMemo(() => (links ?? []).filter((link) => link.dependsOn.includes(task.id)), [links, task.id]);
  const root = chain.find((entry) => entry.task.id === task.chainRootId)?.task;
  const rootLabel = root ? taskLabel(root) : task.chainRootId;
  const taskUrl = (id: string) => `/projects/id/${encodeURIComponent(projectId)}/board/task/${encodeURIComponent(id)}`;

  if (error) return <p role="alert" className="text-sm text-destructive">Unable to read the task chain: {error}</p>;
  if (!links) return <p role="status" className="text-xs text-muted-foreground">Reading task chain...</p>;
  return <div className="space-y-3">
    <section aria-label="Task chain" className="space-y-2">
      <h3 className="text-sm font-medium">Task chain</h3>
      {chain.length <= 1 ? <p className="text-sm text-muted-foreground">This task is not part of a multi-task chain.</p> : <>
        <p className="text-xs text-muted-foreground">{chain.length} tasks share chain root {rootLabel}. Each level starts after its predecessors deliver.</p>
        <ol className="space-y-1">
          {chain.map(({ task: member, depth }) => {
            const current = member.id === task.id;
            return <li key={member.id} style={{ paddingLeft: `${depth * 1.25}rem` }} aria-current={current ? "step" : undefined}
              className={`flex flex-wrap items-center gap-2 rounded-md border p-2 text-sm ${current ? "border-primary/50 bg-primary/5" : "border-border"}`}>
              <span className="text-xs text-muted-foreground">Level {depth + 1}</span>
              {current ? <span className="break-all font-medium">{taskLabel(member)} (this task)</span> :
                <Link className="break-all text-primary underline" to={taskUrl(member.id)}>{taskLabel(member)}</Link>}
              <span className="text-xs text-muted-foreground">{member.state}</span>
              {member.jobId && <Link className="text-xs text-primary underline" to={`/jobs/${encodeURIComponent(member.jobId)}`}>Open Job</Link>}
            </li>;
          })}
        </ol>
      </>}
    </section>
    <section aria-label="Unblocks" className="space-y-1">
      <h3 className="text-sm font-medium">Unblocks</h3>
      {successors.length === 0 ? <p className="text-sm text-muted-foreground">No task waits on this one.</p> :
        <ul className="flex flex-wrap gap-3 text-sm">
          {successors.map((successor) => <li key={successor.id}>
            <Link className="break-all text-primary underline" to={taskUrl(successor.id)}>{taskLabel(successor)}</Link>
            <span className="ml-1 text-xs text-muted-foreground">{successor.state}</span>
          </li>)}
        </ul>}
    </section>
  </div>;
}

export function TaskLinkInspector({ projectId, taskId }: { projectId: string; taskId: string }) {
  return <SelectedTaskInspector key={JSON.stringify([projectId, taskId])} projectId={projectId} taskId={taskId} />;
}

function SelectedTaskInspector({ projectId, taskId }: { projectId: string; taskId: string }) {
  const key = JSON.stringify([projectId, taskId]);
  const inspection = useStore((state) => state.taskLinkInspections[key]);
  const connection = useStore((state) => state.connectionStatus);
  const taskLinkVersion = useStore(selectTaskLinkVersion(projectId));
  const [refresh, setRefresh] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);
  const active = useRef(true);
  const reserved = useRef(false);
  const navigate = useNavigate();
  useLayoutEffect(() => {
    active.current = true;
    return () => { active.current = false; };
  }, []);
  const loaded = useRef(inspection !== undefined);
  loaded.current = inspection !== undefined;
  const lastRefresh = useRef(refresh);
  useEffect(() => {
    let disposed = false;
    // Live task-link updates refetch in the background so an already loaded inspection keeps Start usable.
    const explicit = lastRefresh.current !== refresh;
    lastRefresh.current = refresh;
    if (explicit || !loaded.current) setLoading(true);
    setError(null);
    fetchTaskLinkInspection(projectId, taskId).then((value) => {
      if (!disposed) useStore.setState((state) => ({ taskLinkInspections: { ...state.taskLinkInspections, [key]: value } }));
    }).catch((cause: unknown) => { if (!disposed) setError(String(cause)); })
      .finally(() => { if (!disposed) setLoading(false); });
    return () => { disposed = true; };
  }, [projectId, taskId, key, connection, refresh, taskLinkVersion]);

  async function start() {
    if (!inspection?.canStart || loading || error || reserved.current) return;
    reserved.current = true;
    setStarting(true);
    try {
      const task = await startTaskLink(projectId, taskId);
      if (active.current && task.jobId) navigate(`/jobs/${encodeURIComponent(task.jobId)}`);
      else if (active.current) throw new Error("Start returned no Job identity.");
    } catch (cause: unknown) {
      if (active.current) setError(String(cause));
    } finally {
      reserved.current = false;
      if (active.current) setStarting(false);
    }
  }

  return <section aria-label="Task inspector" className="mb-4 space-y-4 rounded-lg border border-primary/30 bg-card p-4">
    <header className="flex flex-wrap items-center justify-between gap-3">
      <h2 className="font-semibold">Task inspector</h2>
      <Button variant="outline" size="sm" disabled={loading || starting} onClick={() => setRefresh((value) => value + 1)}>Refresh eligibility</Button>
    </header>
    {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
    {loading && <p role="status" className="text-sm text-muted-foreground">Reading exact task and Start eligibility...</p>}
    {inspection && <>
      <p className="text-sm font-medium">{inspection.task.storyNodeId ?? inspection.task.trackerTicketRef ?? taskId}</p>
      {inspection.promptSource === "historical_reference" && <p className="rounded-md border border-border p-3 text-sm">Only a historical task reference is stored. This is the complete launch instruction, not a reconstructed source definition. The agent must locate the original requirements or report them missing.</p>}
      <div><h3 className="mb-2 text-sm font-medium">Complete launch prompt</h3><pre className="max-h-96 overflow-auto whitespace-pre-wrap break-words rounded-md bg-muted/40 p-3 text-sm">{inspection.prompt}</pre></div>
      <div className="space-y-2">
        <h3 className="text-sm font-medium">Predecessor and delivery conditions</h3>
        <p className="text-xs text-muted-foreground">Dependencies require a completed Job with merged or PR-created delivery. An agent finishing a turn is not that delivery, and a tracker update remains a separate outcome.</p>
        {inspection.dependencies.length === 0 && <p className="text-sm text-muted-foreground">No predecessor conditions.</p>}
        {inspection.dependencies.map((dependency) => <div key={dependency.taskLinkId} className="rounded-md border border-border p-3 text-sm">
          <p className="break-all font-medium">{dependency.storyNodeId ?? dependency.trackerTicketRef ?? dependency.taskLinkId}</p>
          <p className="break-all text-xs text-muted-foreground">{dependency.repoPath}</p>
          <p>{dependency.satisfied ? "Satisfied" : "Not satisfied"} / {dependency.jobState ?? "No Job"} / {dependency.resolution ?? "No delivery resolution"}</p>
          <div className="flex flex-wrap gap-3">
            <Link className="text-primary underline" to={`/projects/id/${encodeURIComponent(projectId)}/board/task/${encodeURIComponent(dependency.taskLinkId)}`}>Inspect predecessor task</Link>
            {dependency.jobId && <Link className="text-primary underline" to={`/jobs/${encodeURIComponent(dependency.jobId)}`}>Open predecessor Job</Link>}
          </div>
        </div>)}
      </div>
      <TaskChain projectId={projectId} task={inspection.task} refresh={`${connection}:${refresh}:${taskLinkVersion}`} />
      <dl className="grid gap-3 text-sm sm:grid-cols-2">
        <div><dt className="text-xs text-muted-foreground">Execution provider / requested model</dt><dd>{inspection.sdk} / {inspection.model ?? "Provider default, not a served-model claim"}</dd></div>
        <div><dt className="text-xs text-muted-foreground">Preset / mode</dt><dd>{inspection.preset} / {inspection.mode}</dd></div>
        <div><dt className="text-xs text-muted-foreground">Recipe revision</dt><dd>{inspection.recipeRevisionId ?? "No recipe revision selected for this Task's Start path"}</dd></div>
        <div><dt className="text-xs text-muted-foreground">Chain gate</dt><dd>{inspection.requiresChainApproval ? "Approval required" : "No attached-chain gate"}</dd></div>
      </dl>
      {inspection.pendingApprovalIds.length > 0 && <p className="break-words text-sm">Pending approval identities: {inspection.pendingApprovalIds.join(", ")}</p>}
      {inspection.disabledReason && <p className="text-sm">{inspection.disabledReason}</p>}
      <div className="flex flex-wrap gap-2">
        {inspection.task.jobId ? <Button asChild variant="outline"><Link to={`/jobs/${encodeURIComponent(inspection.task.jobId)}`}>Open linked Job</Link></Button> :
          <Button disabled={!inspection.canStart || loading || starting || error !== null} onClick={() => void start()}>{starting ? "Starting task..." : "Start inspected task"}</Button>}
      </div>
    </>}
  </section>;
}
