import { useMemo, useState } from "react";
import { Search, X } from "lucide-react";
import { useStore, selectJobTranscript, selectConversationTitles } from "../store";
import { formatDateTime, timeAgo } from "../lib/time";
import { cn } from "../lib/utils";
import { transcriptAnchor } from "../lib/transcriptIdentity";

export interface ConversationTurn {
  anchor: string;
  /** Sidecar-written title for this exchange, once the reply finished. */
  title: string | null;
  question: string;
  answer: string;
  timestamp: string;
}

/** One entry per message you sent, paired with the reply that followed it. */
export function useConversationTurns(jobId: string): ConversationTurn[] {
  const transcript = useStore(selectJobTranscript(jobId));
  const titles = useStore(selectConversationTitles(jobId));
  return useMemo(() => {
    const turns: ConversationTurn[] = [];
    for (const entry of transcript) {
      if (entry.kind === "message.user" && entry.content.trim()) {
        turns.push({ anchor: transcriptAnchor(entry), title: (entry.eventId && titles[entry.eventId]) || null, question: entry.content.trim(), answer: "", timestamp: entry.timestamp });
      } else if (entry.kind === "message.assistant" && turns.length > 0) {
        const last = turns[turns.length - 1]!;
        last.answer = last.answer ? `${last.answer}\n${entry.content}` : entry.content;
      }
    }
    return turns;
  }, [transcript, titles]);
}

function firstLine(text: string): string {
  return text.split("\n").find((line) => line.trim())?.trim() ?? text;
}

/**
 * The table of contents of a conversation: what you asked, newest last,
 * searchable across both your messages and the replies.
 */
export function ConversationToc({
  jobId,
  activeAnchor,
  onSelect,
  className,
}: {
  jobId: string;
  activeAnchor?: string | null;
  onSelect: (anchor: string) => void;
  className?: string;
}) {
  const turns = useConversationTurns(jobId);
  const [query, setQuery] = useState("");
  const needle = query.trim().toLowerCase();
  const shown = useMemo(
    () => needle
      ? turns.filter((t) => [t.title ?? "", t.question, t.answer].some((text) => text.toLowerCase().includes(needle)))
      : turns,
    [turns, needle],
  );

  return (
    <nav aria-label="Conversation contents" className={cn("flex min-h-0 flex-col", className)}>
      <div className="relative shrink-0 p-2">
        <Search size={13} className="pointer-events-none absolute left-4 top-1/2 -translate-y-1/2 text-muted-foreground" aria-hidden="true" />
        <input
          type="search"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="Search conversation"
          aria-label="Search conversation"
          className="h-8 w-full rounded-md border border-border bg-background pl-7 pr-7 text-sm outline-none focus:border-primary"
        />
        {query && (
          <button type="button" aria-label="Clear search" onClick={() => setQuery("")} className="absolute right-4 top-1/2 -translate-y-1/2 text-muted-foreground hover:text-foreground">
            <X size={13} />
          </button>
        )}
      </div>
      <ol className="min-h-0 flex-1 space-y-0.5 overflow-y-auto px-2 pb-2">
        {turns.length === 0 ? (
          <li className="px-2 py-3 text-xs text-muted-foreground">Your messages appear here.</li>
        ) : shown.length === 0 ? (
          <li className="px-2 py-3 text-xs text-muted-foreground">Nothing matches "{query.trim()}".</li>
        ) : shown.map((turn) => (
          <li key={turn.anchor}>
            <button
              type="button"
              onClick={() => onSelect(turn.anchor)}
              aria-current={activeAnchor === turn.anchor ? "true" : undefined}
              className={cn(
                "flex w-full min-h-[44px] flex-col gap-0.5 rounded-md px-2 py-1.5 text-left md:min-h-0",
                activeAnchor === turn.anchor ? "bg-accent" : "hover:bg-accent/50",
              )}
            >
              {turn.title ? (
                <span className="line-clamp-2 text-sm text-foreground">{turn.title}</span>
              ) : (
                <span className="line-clamp-2 text-sm italic text-muted-foreground" title="Title appears once the reply finishes">
                  {firstLine(turn.question)}
                </span>
              )}
              {turn.timestamp && (
                <time dateTime={turn.timestamp} title={formatDateTime(turn.timestamp)} className="text-xs text-muted-foreground">
                  {timeAgo(turn.timestamp)}
                </time>
              )}
            </button>
          </li>
        ))}
      </ol>
    </nav>
  );
}
