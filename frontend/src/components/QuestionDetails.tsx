import { useState, type MouseEvent } from "react";
import { ExternalLink, FileText } from "lucide-react";
import type { DecisionLink } from "../api/types";
import { downloadArtifactUrl } from "../api/client";
import { isPreviewable, mimeTypeFromName } from "../lib/artifactPreview";
import { AgentMarkdown } from "./AgentMarkdown";
import { ArtifactPreviewDialog, type PreviewableArtifact } from "./ArtifactViewer";

const LINK_CLASS =
  "inline-flex min-h-[44px] items-center gap-1 rounded border border-border bg-muted/40 px-2 text-foreground/80 hover:text-foreground sm:min-h-0 sm:py-0.5";

function artifactId(url: string): string | null {
  return /^\/api\/artifacts\/([^/?#]+)$/.exec(url)?.[1] ?? null;
}

/**
 * The evidence an agent attached to a question: the options it weighed, links to
 * read before answering, and an optional Markdown note such as a specification excerpt.
 *
 * Artifact links open in the artifact viewer when the label's file type is one it
 * renders; any other artifact downloads, and external links open in a new tab.
 */
export function QuestionDetails({ alternatives, links, specNote }: {
  alternatives?: string[] | null;
  links?: DecisionLink[] | null;
  specNote?: string | null;
}) {
  const [preview, setPreview] = useState<PreviewableArtifact | null>(null);
  const [opener, setOpener] = useState<HTMLElement | null>(null);
  const options = alternatives?.filter((a) => a.trim()) ?? [];
  const refs = links ?? [];
  if (!options.length && !refs.length && !specNote) return null;

  const renderLink = (link: DecisionLink) => {
    const id = artifactId(link.url);
    if (!id) {
      return (
        <a href={link.url} target="_blank" rel="noreferrer" className={LINK_CLASS}>
          <ExternalLink size={11} aria-hidden="true" />
          {link.label}
        </a>
      );
    }
    const mimeType = mimeTypeFromName(link.label);
    const artifact = mimeType ? { id, name: link.label, mimeType } : null;
    if (!artifact || !isPreviewable(artifact)) {
      return (
        <a href={downloadArtifactUrl(id)} download className={LINK_CLASS}>
          <FileText size={11} aria-hidden="true" />
          {link.label}
        </a>
      );
    }
    return (
      <a
        href={downloadArtifactUrl(id)}
        aria-haspopup="dialog"
        onClick={(event: MouseEvent<HTMLAnchorElement>) => {
          event.preventDefault();
          setOpener(event.currentTarget);
          setPreview(artifact);
        }}
        className={LINK_CLASS}
      >
        <FileText size={11} aria-hidden="true" />
        {link.label}
      </a>
    );
  };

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
          {refs.map((link, index) => <li key={index}>{renderLink(link)}</li>)}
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
      {preview && (
        <ArtifactPreviewDialog
          artifact={preview}
          open
          onOpenChange={(open) => { if (!open) setPreview(null); }}
          returnFocusTo={opener}
        />
      )}
    </div>
  );
}