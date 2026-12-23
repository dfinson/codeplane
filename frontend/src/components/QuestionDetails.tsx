import { ExternalLink, FileText } from "lucide-react";
import type { DecisionLink } from "../api/types";
import { AgentMarkdown } from "./AgentMarkdown";

// Artifact links open inline so PDFs and images render in the new tab instead of downloading.
function linkHref(url: string): string {
  return /^\/api\/artifacts\/[^/?#]+$/.test(url) ? `${url}?inline=true` : url;
}

/**
 * The evidence an agent attached to a question: the options it weighed, links to
 * read before answering, and an optional Markdown note such as a specification excerpt.
 */
export function QuestionDetails({ alternatives, links, specNote }: {
  alternatives?: string[] | null;
  links?: DecisionLink[] | null;
  specNote?: string | null;
}) {
  const options = alternatives?.filter((a) => a.trim()) ?? [];
  const refs = links ?? [];
  if (!options.length && !refs.length && !specNote) return null;
  return (
    <div className="space-y-2 text-xs">
      {options.length > 0 && (
        <div>
          <p className="text-muted-foreground">Alternatives considered</p>
          <ul className="mt-0.5 list-disc space-y-0.5 pl-5 text-foreground/80">
            {options.map((option, index) => <li key={index}>{option}</li>)}
          </ul>
        </div>
      )}
      {refs.length > 0 && (
        <ul className="flex flex-wrap gap-1.5" aria-label="Links from the agent">
          {refs.map((link, index) => (
            <li key={index}>
              <a
                href={linkHref(link.url)}
                target="_blank"
                rel="noreferrer"
                className="inline-flex min-h-[44px] items-center gap-1 rounded border border-border bg-muted/40 px-2 text-foreground/80 hover:text-foreground sm:min-h-0 sm:py-0.5"
              >
                {link.url.startsWith("/api/artifacts/") ? <FileText size={11} aria-hidden="true" /> : <ExternalLink size={11} aria-hidden="true" />}
                {link.label}
              </a>
            </li>
          ))}
        </ul>
      )}
      {specNote && (
        <details className="rounded border border-border/60 bg-background/40">
          <summary className="cursor-pointer px-2 py-1.5 text-muted-foreground hover:text-foreground">Note from the agent</summary>
          <div className="max-h-80 overflow-y-auto border-t border-border/60 px-3 py-2">
            <AgentMarkdown content={specNote} />
          </div>
        </details>
      )}
    </div>
  );
}
