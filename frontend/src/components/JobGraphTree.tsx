import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { MessageSquare } from "lucide-react";
import { fetchJobGraph } from "../api/client";
import type { JobGraphNode, JobGraphResponse } from "../api/types";
import { StateBadge } from "./StateBadge";

interface JobGraphTreeProps {
  jobId: string;
  /** Changes when the caller wants a fresh read, such as a manual refresh or a job state change. */
  refreshKey?: unknown;
}

interface Relation {
  kind: "peer_message" | "task_dependency";
  sourceJobId: string;
  targetJobId: string;
  count: number;
}

const linkClass = "text-primary underline-offset-2 hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-ring rounded";

function label(node: JobGraphNode | undefined, id: string) {
  return node?.title || id;
}

/** The whole parent and child tree this job belongs to, with peer and task relations between its jobs. */
export function JobGraphTree({ jobId, refreshKey }: JobGraphTreeProps) {
  const [graph, setGraph] = useState<JobGraphResponse | null>(null);
  const [error, setError] = useState(false);
  const [retry, setRetry] = useState(0);

  useEffect(() => {
    let cancelled = false;
    setError(false);
    fetchJobGraph(jobId).then(
      (result) => { if (!cancelled) setGraph(result); },
      () => { if (!cancelled) setError(true); },
    );
    return () => { cancelled = true; };
  }, [jobId, refreshKey, retry]);

  const { byId, children, relations } = useMemo(() => {
    const byId = new Map<string, JobGraphNode>();
    const children = new Map<string, JobGraphNode[]>();
    for (const node of graph?.nodes ?? []) {
      byId.set(node.id, node);
      if (node.parentJobId) {
        const siblings = children.get(node.parentJobId) ?? [];
        siblings.push(node);
        children.set(node.parentJobId, siblings);
      }
    }
    const grouped = new Map<string, Relation>();
    for (const edge of graph?.edges ?? []) {
      if (edge.kind === "parent") continue;
      const key = `${edge.kind}:${edge.sourceJobId}:${edge.targetJobId}`;
      const existing = grouped.get(key);
      if (existing) existing.count += 1;
      else grouped.set(key, { kind: edge.kind, sourceJobId: edge.sourceJobId, targetJobId: edge.targetJobId, count: 1 });
    }
    return { byId, children, relations: [...grouped.values()] };
  }, [graph]);

  const retryButton = (
    <button type="button" className={`${linkClass} ml-2`} onClick={() => setRetry((value) => value + 1)}>Retry</button>
  );
  if (error && !graph) {
    return <p role="alert" className="text-destructive">Couldn't load the job tree.{retryButton}</p>;
  }
  if (!graph) return <p role="status">Loading job tree...</p>;

  const refreshError = error && (
    <p role="alert" className="text-destructive">Couldn't refresh. Showing the last loaded tree.{retryButton}</p>
  );
  const root = byId.get(graph.rootJobId);
  if (!root) {
    return (
      <div className="space-y-2">
        {refreshError}
        <p className="text-muted-foreground">The first job in this tree is no longer available.</p>
      </div>
    );
  }
  const alone = graph.nodes.length === 1;

  const renderNode = (node: JobGraphNode) => {
    const kids = children.get(node.id) ?? [];
    const current = node.id === jobId;
    return (
      <li key={node.id} className="space-y-1">
        <div className="flex min-w-0 items-center gap-2" data-testid="job-graph-node">
          <StateBadge state={node.state} />
          {current
            ? <span aria-current="page" className="truncate font-semibold">{label(node, node.id)} (this job)</span>
            : <Link className={`${linkClass} truncate`} to={`/jobs/${encodeURIComponent(node.id)}`}>{label(node, node.id)}</Link>}
          {node.chatId && (node.parentJobId === null || byId.get(node.parentJobId)?.chatId !== node.chatId) && (
            <Link className={`${linkClass} inline-flex shrink-0 items-center gap-1 text-muted-foreground`} to={`/chats/${encodeURIComponent(node.chatId)}`}>
              <MessageSquare size={11} aria-hidden /> Source chat
            </Link>
          )}
          {node.depth >= graph.depthCap && (
            <span className="shrink-0 text-xs text-muted-foreground">Depth limit reached, no further child jobs</span>
          )}
        </div>
        {kids.length > 0 && (
          <ul className="ml-3 space-y-1 border-l border-border pl-3">
            {kids.map(renderNode)}
          </ul>
        )}
      </li>
    );
  };

  return (
    <div className="space-y-2">
      {refreshError}
      {alone
        ? <p className="text-muted-foreground">This job has no parent or child jobs.</p>
        : <ul aria-label="Job tree" className="space-y-1">{renderNode(root)}</ul>}
      {relations.length > 0 && (
        <div className="space-y-1">
          <h4 className="font-semibold">Links between these jobs</h4>
          <ul aria-label="Links between these jobs" className="space-y-1">
            {relations.map((relation) => (
              <li key={`${relation.kind}:${relation.sourceJobId}:${relation.targetJobId}`}>
                {relation.kind === "peer_message"
                  ? <>{label(byId.get(relation.sourceJobId), relation.sourceJobId)} sent {relation.count} peer note{relation.count === 1 ? "" : "s"} to {label(byId.get(relation.targetJobId), relation.targetJobId)}</>
                  : <>{label(byId.get(relation.targetJobId), relation.targetJobId)} waits on {label(byId.get(relation.sourceJobId), relation.sourceJobId)}</>}
              </li>
            ))}
          </ul>
        </div>
      )}
      {!alone && <p className="text-muted-foreground">Jobs nest at most {graph.depthCap} levels below the first job.</p>}
    </div>
  );
}
