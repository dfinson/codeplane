import { useMemo, useState } from "react";
import { Search, X } from "lucide-react";
import { useStore, selectJobTranscript, selectConversationTitles } from "../store";
import { formatDateTime, timeAgo } from "../lib/time";
import { cn } from "../lib/utils";
import { transcriptAnchor } from "../lib/transcriptIdentity";

export interface ConversationTurn {
  anchor: string;
  /** Sidecar-written title for this exchange. */
  title: string;
  question: string;
  answer: string;
  timestamp: string;
}

/**
 * One entry per exchange the sidecar has titled: a message you sent and the reply
 * that followed it. Exchanges still being answered, or that could not be titled,
 * have no entry.
 */
export function useConversationTurns(jobId: string): ConversationTurn[] {
  const transcript = useStore(selectJobTranscript(jobId));
  const titles = useStore(selectConversationTitles(jobId));
  return useMemo(() => {
    const turns: ConversationTurn[] = [];
    let current: ConversationTurn | null = null;
    for (const entry of transcript) {
      if (entry.kind === "message.user" && entry.content.trim()) {
        const title = entry.eventId ? titles[entry.eventId] : undefined;
        current = title
          ? { anchor: transcriptAnchor(entry), title, question: entry.content.trim(), answer: "", timestamp: entry.timestamp }
          : null;
        if (current) turns.push(current);
      } else if (entry.kind === "message.assistant" && current) {
        current.answer = current.answer ? `${current.answer}\n${entry.content}` : entry.content;
      }
    }
    return turns;
  }, [transcript, titles]);
}

/**
 * The table of contents of a conversation: sidecar titles for its exchanges,
 * newest last, searchable across the titles, your messages and the replies.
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
      ? turns.filter((t) => [t.title, t.question, t.answer].some((text) => text.toLowerCase().includes(needle)))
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
        {shown.length === 0 ? (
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
              <span className="line-clamp-2 text-sm text-foreground">{turn.title}</span>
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
