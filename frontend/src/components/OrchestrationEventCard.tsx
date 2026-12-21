/**
 * OrchestrationEventCard: one line in the job feed for a child job, sub-agent,
 * peer note or chat launch, so the timeline shows how this job relates to others.
 */

import { memo, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { Bot, CircleAlert, CircleCheck, GitBranch, MessageSquare, Send } from "lucide-react";
import { cn } from "../lib/utils";
import type { OrchestrationEntry } from "../store/types";

function text(value: unknown): string | null {
  return typeof value === "string" && value ? value : null;
}

function shortId(id: string): string {
  return id.length > 12 ? id.slice(0, 8) : id;
}

function seconds(ms: unknown): string | null {
  return typeof ms === "number" && Number.isFinite(ms) ? `${Math.max(0, Math.round(ms / 1000))}s` : null;
}

function jobLink(id: string): ReactNode {
  return <Link className="text-primary underline" to={`/jobs/${encodeURIComponent(id)}`}>{shortId(id)}</Link>;
}

const ORIGIN_LABEL: Record<string, string> = {
  task_chain: "task chain",
  follow_up: "follow-up",
};

function describe(entry: OrchestrationEntry, agentName: string): { icon: typeof Bot; tone: string; body: ReactNode } {
  const p = entry.payload;
  switch (entry.kind) {
    case "job.child_created": {
      const child = text(p.childJobId);
      const origin = text(p.origin);
      return {
        icon: GitBranch,
        tone: "text-amber-400/80 border-amber-500/20",
        body: <>Started child job {child ? jobLink(child) : "(unknown)"}{origin ? ` via ${ORIGIN_LABEL[origin] ?? origin}` : ""}</>,
      };
    }
    case "agent.spawned": {
      const description = text(p.description);
      return {
        icon: Bot,
        tone: "text-purple-400/80 border-purple-500/20",
        body: <>Sub-agent {agentName} started{description ? `: ${description}` : ""}</>,
      };
    }
    case "agent.completed": {
      const duration = seconds(p.durationMs);
      return {
        icon: CircleCheck,
        tone: "text-emerald-400/80 border-emerald-500/20",
        body: <>Sub-agent {agentName} finished{duration ? ` in ${duration}` : ""}</>,
      };
    }
    case "agent.failed": {
      const error = text(p.error);
      return {
        icon: CircleAlert,
        tone: "text-destructive border-destructive/30",
        body: <>Sub-agent {agentName} failed{error ? `: ${error}` : ""}</>,
      };
    }
    case "peer.message_sent": {
      const from = text(p.fromJobId);
      const to = text(p.toJobId);
      const status = text(p.status);
      const received = to === entry.jobId && from !== entry.jobId;
      const other = received ? from : to;
      return {
        icon: Send,
        tone: "text-blue-400/80 border-blue-500/20",
        body: <>{received ? "Received a peer note from" : "Sent a peer note to"} {other ? jobLink(other) : "(unknown)"}{status ? ` (${status})` : ""}</>,
      };
    }
    case "chat.job_launched": {
      const chat = text(p.chatId);
      return {
        icon: MessageSquare,
        tone: "text-sky-400/80 border-sky-500/20",
        body: <>Launched from chat {chat ? <Link className="text-primary underline" to={`/chats/${encodeURIComponent(chat)}`}>{shortId(chat)}</Link> : "(unknown)"}</>,
      };
    }
    default:
      return {
        icon: GitBranch,
        tone: "text-muted-foreground border-border",
        body: <>{String(entry.kind)}</>,
      };
  }
}

export const OrchestrationEventCard = memo(function OrchestrationEventCard({ entry, agentName }: {
  entry: OrchestrationEntry;
  /** Display name for the sub-agent this entry refers to; completed and failed events carry only its id. */
  agentName?: string;
}) {
  const name = agentName ?? text(entry.payload.name) ?? text(entry.payload.agentId) ?? "(unknown)";
  const { icon: Icon, tone, body } = describe(entry, name);
  return (
    <div data-testid="orchestration-event" data-kind={entry.kind} className={cn("my-1.5 flex items-start gap-2 rounded-md border px-3 py-1.5", tone)}>
      <Icon size={13} className="mt-0.5 shrink-0 opacity-80" aria-hidden="true" />
      <p className="min-w-0 flex-1 break-words text-[0.8125rem] text-foreground/80">{body}</p>
      <time dateTime={entry.timestamp} className="shrink-0 text-[0.75rem] text-muted-foreground/60">
        {new Date(entry.timestamp).toLocaleTimeString()}
      </time>
    </div>
  );
});
