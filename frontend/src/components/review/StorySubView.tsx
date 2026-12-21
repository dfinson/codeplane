/**
 * Story sub-view — trail-based narrative code review story.
 *
 * Stories are pre-generated in the background. This component polls
 * until the story is ready, then renders it.
 */
import React, { useState, useEffect, useCallback, useMemo, useRef } from "react";
import { AlertTriangle, BookOpen, RefreshCw } from "lucide-react";
import { fetchJobStory, fetchJobStoryVersions } from "../../api/client";
import { useStore } from "../../store";
import { selectJobStory } from "../../store/selectors";
import type { StoryAnchor, StoryBlock, StoryResponse, StoryVersionSummary } from "../../api/types";
import { Spinner } from "../ui/spinner";
import { cn } from "../../lib/utils";

interface StorySubViewProps {
  jobId: string;
  /** Open a file in the Changes view, revealing `anchor` when given. Omitted when the job has no diff. */
  onOpenFile?: OpenFileHandler;
}

export type OpenFileHandler = (path: string, anchor?: StoryAnchor) => void;

/** The anchor to reveal for a reference: its first hunk-level anchor, if any. */
function revealAnchor(anchors: StoryAnchor[] | null | undefined): StoryAnchor | undefined {
  return anchors?.find((a) => a.hunkKey) ?? undefined;
}

/** `anchors: []` means the backend checked and the file is not in the current diff. */
function notInDiff(anchors: StoryAnchor[] | null | undefined): boolean {
  return Array.isArray(anchors) && anchors.length === 0;
}

/** e.g. "L12-18" or "old L40". Null when the anchor names a hunk but no lines. */
function lineLabel(anchor: StoryAnchor | undefined): string | null {
  if (anchor?.startLine == null) return null;
  const end = anchor.endLine != null && anchor.endLine !== anchor.startLine ? `-${anchor.endLine}` : "";
  return `${anchor.side === "old" ? "old " : ""}L${anchor.startLine}${end}`;
}

function openTitle(file: string, anchor: StoryAnchor | undefined): string {
  const label = lineLabel(anchor);
  return label ? `Open ${file} at ${label} in Changes` : `Open ${file} in Changes`;
}

const FILE_LINK_CLASS =
  "hover:underline underline-offset-2 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring rounded-sm text-left";

/** Split text on `backtick` spans and render inline <code> elements. */
function renderInlineCode(text: string): React.ReactNode[] {
  const parts = text.split(/(`[^`]+`)/g);
  return parts.map((part, i) => {
    if (part.startsWith("`") && part.endsWith("`")) {
      return (
        <code
          key={i}
          className="font-mono text-[0.85em] text-primary/80 bg-muted/40 px-1 py-px rounded break-all"
        >
          {part.slice(1, -1)}
        </code>
      );
    }
    return <span key={i}>{part}</span>;
  });
}

/** Split block text on double-newlines into separate <p> elements. */
function renderParagraphs(text: string, keyPrefix: string): React.ReactNode[] {
  const paragraphs = text.split(/\n\n+/).filter(Boolean);
  return paragraphs.map((p, i) => (
    <p key={`${keyPrefix}-p${i}`} className="m-0">{renderInlineCode(p.trim())}</p>
  ));
}

/** Render a unified diff snippet with add/remove line highlighting. */
function DiffCard({
  file,
  snippet,
  anchors,
  onOpenFile,
}: {
  file: string;
  snippet: string;
  anchors?: StoryAnchor[] | null;
  onOpenFile?: OpenFileHandler;
}) {
  const anchor = revealAnchor(anchors);
  const missing = notInDiff(anchors);
  // Strip the "diff --git" header and "---/+++" lines, keep only hunks
  const lines = snippet.split("\n");
  const hunkLines: string[] = [];
  let inHunk = false;
  for (const line of lines) {
    if (line.startsWith("@@")) {
      inHunk = true;
      hunkLines.push(line);
    } else if (inHunk) {
      hunkLines.push(line);
    }
  }
  const displayLines = hunkLines.length > 0 ? hunkLines : lines;

  return (
    <div className="rounded border border-border/50 bg-muted/20 overflow-hidden my-2">
      <div className="flex items-center gap-2 px-3 py-1.5 bg-muted/30 border-b border-border/30 min-w-0">
        {onOpenFile && !missing ? (
          <button
            type="button"
            onClick={() => onOpenFile(file, anchor)}
            className={cn("font-mono text-[0.75rem] text-primary/80 truncate min-w-0", FILE_LINK_CLASS)}
            title={openTitle(file, anchor)}
          >
            {file}
          </button>
        ) : (
          <span className="font-mono text-[0.75rem] text-primary/80 truncate min-w-0">{file}</span>
        )}
        {lineLabel(anchor) && !missing && (
          <span className="font-mono text-[0.6875rem] text-muted-foreground shrink-0">{lineLabel(anchor)}</span>
        )}
        {missing && onOpenFile && (
          <span className="text-[0.6875rem] text-muted-foreground shrink-0" title="This file is not in the job's current diff">
            not in current diff
          </span>
        )}
      </div>
      <pre className="px-0 py-1 font-mono text-[0.75rem] overflow-x-auto whitespace-pre m-0">
        {displayLines.map((line, i) => {
          let cls = "text-foreground/60 px-3";
          if (line.startsWith("+") && !line.startsWith("+++")) {
            cls = "text-green-400/90 bg-green-400/10 px-3";
          } else if (line.startsWith("-") && !line.startsWith("---")) {
            cls = "text-red-400/90 bg-red-400/10 px-3";
          } else if (line.startsWith("@@")) {
            cls = "text-blue-400/60 px-3";
          }
          return <div key={i} className={cls}>{line || " "}</div>;
        })}
      </pre>
    </div>
  );
}

/** Build a categorized file overview from story blocks. */
function StoryTOC({ blocks, onOpenFile }: { blocks: StoryBlock[]; onOpenFile?: OpenFileHandler }) {
  const refs = blocks.filter(
    (b): b is StoryBlock & { file: string } => b.type === "reference" && !!b.file,
  );
  if (refs.length === 0) return null;

  // Deduplicate: keep first occurrence of each file
  const seen = new Set<string>();
  const unique: Array<{
    file: string;
    action: "created" | "modified" | "read";
    anchor?: StoryAnchor;
    missing: boolean;
  }> = [];
  for (const r of refs) {
    if (!seen.has(r.file)) {
      seen.add(r.file);
      unique.push({ file: r.file, action: r.action ?? "modified", anchor: revealAnchor(r.anchors), missing: notInDiff(r.anchors) });
    }
  }

  const created = unique.filter((u) => u.action === "created");
  const modified = unique.filter((u) => u.action === "modified");
  const read = unique.filter((u) => u.action === "read");

  const FileList = ({ items, label, color, linkable }: { items: typeof unique; label: string; color: string; linkable: boolean }) => {
    if (items.length === 0) return null;
    const chipClass = "font-mono text-[0.75rem] text-primary/70 bg-muted/30 px-1.5 py-0.5 rounded break-all";
    return (
      <div className="flex items-start gap-2 min-w-0">
        <span className={`text-[0.6875rem] font-semibold uppercase tracking-wider shrink-0 mt-px ${color}`}>
          {label}
        </span>
        <div className="flex flex-wrap gap-x-2 gap-y-1 min-w-0">
          {items.map((u) =>
            linkable && onOpenFile && !u.missing ? (
              <button
                key={u.file}
                type="button"
                onClick={() => onOpenFile(u.file, u.anchor)}
                className={cn(chipClass, FILE_LINK_CLASS, "hover:bg-muted/50")}
                title={openTitle(u.file, u.anchor)}
              >
                {u.file}
              </button>
            ) : (
              <span key={u.file} className={chipClass}>
                {u.file}
              </span>
            ),
          )}
        </div>
      </div>
    );
  };

  return (
    <div className="border border-border/30 rounded-md bg-muted/10 p-3 mb-2 flex flex-col gap-2">
      <span className="text-[0.6875rem] font-semibold text-muted-foreground uppercase tracking-wider">
        Files &middot; {unique.length}
      </span>
      <FileList items={modified} label="Modified" color="text-yellow-500/80" linkable />
      <FileList items={created} label="Created" color="text-green-500/80" linkable />
      <FileList items={read} label="Read" color="text-blue-500/80" linkable={false} />
    </div>
  );
}

/** Option label for a stored story version, e.g. "v3 (latest) · 5/2/2026, 10:14 AM · gpt-5". */
function formatVersionLabel(v: StoryVersionSummary, latest: number | null): string {
  const parts = [v.version === latest ? `v${v.version} (latest)` : `v${v.version}`];
  if (v.createdAt) parts.push(new Date(v.createdAt).toLocaleString());
  if (v.model) parts.push(v.model);
  return parts.join(" \u00b7 ");
}

/** Trail-based narrative of the job. */
function TrailStory({ jobId, onOpenFile }: { jobId: string; onOpenFile?: OpenFileHandler }) {
  const setStory = useStore((s) => s.setStory);

  const [regenerating, setRegenerating] = useState(false);
  const [fetching, setFetching] = useState(false);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const pollTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const mounted = useRef(true);
  const scrollRef = useRef<HTMLDivElement | null>(null);

  const story = useStore(selectJobStory(jobId));
  // An older version being viewed; null shows the latest story from the store.
  const [viewed, setViewed] = useState<StoryResponse | null>(null);
  const [versions, setVersions] = useState<StoryVersionSummary[] | null>(null);
  const [versionLoading, setVersionLoading] = useState(false);
  const [versionError, setVersionError] = useState<string | null>(null);
  const latestVersion = story?.version ?? null;
  const versionCount = story?.versionCount ?? 0;

  const fetchStory = useCallback(
    async (regen = false) => {
      setFetching(true);
      setError(null);
      try {
        const res = await fetchJobStory(jobId, { regenerate: regen });
        if (!mounted.current) return;
        if (res.blocks && res.blocks.length > 0) {
          setStory(jobId, res);
          setPending(false);
        } else if (res.pending) {
          // Story is being generated — poll again shortly
          setPending(true);
          if (pollTimer.current) clearTimeout(pollTimer.current);
          pollTimer.current = setTimeout(() => fetchStory(), 4000);
        }
      } catch (err: unknown) {
        if (!mounted.current) return;
        const msg = err instanceof Error ? err.message : "Failed to load story";
        setError(msg);
      } finally {
        if (mounted.current) setFetching(false);
      }
    },
    [jobId, setStory],
  );

  // Stop polling and ignore in-flight responses after unmount.
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      if (pollTimer.current) clearTimeout(pollTimer.current);
    };
  }, []);

  // Fetch story on mount
  useEffect(() => {
    if (!story) {
      fetchStory();
    }
  }, [jobId]); // eslint-disable-line react-hooks/exhaustive-deps

  // Only the newest version request may update the view.
  const versionRequest = useRef(0);

  const showLatest = useCallback(() => {
    versionRequest.current++;
    setViewed(null);
    setVersionLoading(false);
    setVersionError(null);
  }, []);

  // A new latest version resets the picker to the latest.
  useEffect(() => {
    showLatest();
    setVersions(null);
  }, [latestVersion, showLatest]);

  useEffect(() => {
    if (versionCount < 2) return;
    let cancelled = false;
    fetchJobStoryVersions(jobId)
      .then((list) => {
        if (!cancelled) setVersions(list);
      })
      .catch(() => {
        // The picker falls back to the latest version alone.
      });
    return () => {
      cancelled = true;
    };
  }, [jobId, latestVersion, versionCount]);

  const handleSelectVersion = useCallback(
    async (version: number) => {
      if (version === latestVersion) {
        showLatest();
        return;
      }
      const request = ++versionRequest.current;
      setVersionLoading(true);
      setVersionError(null);
      try {
        const res = await fetchJobStory(jobId, { version });
        if (request === versionRequest.current) setViewed(res);
      } catch (err: unknown) {
        if (request === versionRequest.current) {
          setVersionError(err instanceof Error ? err.message : "Failed to load story version");
        }
      } finally {
        if (request === versionRequest.current) setVersionLoading(false);
      }
    },
    [jobId, latestVersion, showLatest],
  );

  const handleRegenerate = useCallback(() => {
    showLatest();
    setRegenerating(true);
    setError(null);
    fetchStory(true).finally(() => {
      if (mounted.current) setRegenerating(false);
    });
  }, [fetchStory, showLatest]);

  const shown = viewed ?? story;
  const loading = (fetching || pending) && !story;
  const hasStory = shown && shown.blocks.length > 0;

  const versionPicker =
    versionCount > 1 && shown?.version != null ? (
      <label className="flex items-center gap-1.5 text-[0.6875rem] text-muted-foreground/70">
        <span>Version</span>
        <select
          aria-label="Story version"
          value={shown.version}
          disabled={versionLoading}
          onChange={(e) => void handleSelectVersion(Number(e.target.value))}
          className="bg-transparent border border-border/40 rounded px-1 py-0.5 text-[0.6875rem] text-muted-foreground"
        >
          {(versions ?? [{ version: shown.version, createdAt: "", model: null }]).map((v) => (
            <option key={v.version} value={v.version}>
              {formatVersionLabel(v, latestVersion)}
            </option>
          ))}
        </select>
        <span>of {versionCount}</span>
        {versionLoading && <span>Loading…</span>}
        {versionError && (
          <span role="alert" className="flex items-center gap-1 text-yellow-400">
            <AlertTriangle size={10} />
            Couldn't load that version: {versionError}
          </span>
        )}
        {(viewed || versionError) && (
          <button
            type="button"
            onClick={showLatest}
            className="text-primary/80 hover:text-primary transition-colors"
          >
            Show latest
          </button>
        )}
      </label>
    ) : null;

  const controls = (
    <div className="flex items-center justify-between gap-2 mt-3 pt-2 border-t border-border/30">
      <div className="flex items-center gap-2">{versionPicker}</div>
      <div className="flex items-center gap-2">
        {pending && story && (
          <span className="text-[0.6875rem] text-muted-foreground/60">Generating a new version…</span>
        )}
        <button
          type="button"
          disabled={regenerating || pending}
          onClick={handleRegenerate}
          className="flex items-center gap-1 text-[0.6875rem] text-muted-foreground/60 hover:text-muted-foreground transition-colors"
        >
          <RefreshCw size={10} className={cn((regenerating || pending) && "animate-spin")} />
          {regenerating ? "Regenerating\u2026" : "Regenerate"}
        </button>
      </div>
    </div>
  );

  if (loading) {
    return (
      <div className="rounded-lg border border-border bg-card p-4 h-full flex flex-col justify-center">
        <div className="flex flex-col items-center justify-center gap-2">
          <Spinner size="md" />
          {pending && (
            <span className="text-xs text-muted-foreground">Generating story…</span>
          )}
        </div>
        {controls}
      </div>
    );
  }

  if (error) {
    return (
      <div className="rounded-lg border border-border bg-card p-4 h-full flex flex-col justify-center">
        <div className="flex items-center gap-2 justify-center text-sm text-muted-foreground">
          <AlertTriangle size={16} className="text-yellow-400" />
          <span>{error}</span>
        </div>
        {controls}
      </div>
    );
  }

  if (!hasStory) {
    return (
      <div className="rounded-lg border border-border bg-card p-4 h-full flex flex-col justify-center">
        <div className="flex flex-col items-center justify-center gap-3 text-sm text-muted-foreground">
          <p>No story available yet.</p>
          <button
            type="button"
            disabled={regenerating}
            onClick={handleRegenerate}
            className="flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium rounded-md bg-primary/10 text-primary hover:bg-primary/20 transition-colors"
          >
            <RefreshCw size={12} className={cn(regenerating && "animate-spin")} />
            {regenerating ? "Generating\u2026" : "Try generating"}
          </button>
        </div>
        {controls}
      </div>
    );
  }

  return (
    <div className="overflow-hidden min-w-0 h-full flex">
      {/* Sidebar — timeline-style navigation */}
      <StoryTimelineSidebar blocks={shown.blocks} scrollRef={scrollRef} />
      {/* Story content */}
      <div ref={scrollRef} className="flex-1 min-w-0 overflow-y-auto px-6 py-4">
        <StoryTOC blocks={shown.blocks} onOpenFile={onOpenFile} />
        <div className="text-sm text-foreground/80 leading-relaxed flex flex-col gap-3 min-w-0 break-words">
          {shown.blocks.map((block: StoryBlock, i: number) => {
            if (block.type === "heading" && block.text) {
              const level = block.level ?? 2;
              return (
                <div key={`h-${i}`} id={`story-heading-${i}`}>
                  {level <= 2 ? (
                    <h4
                      className={cn(
                        "text-sm font-semibold text-foreground/90 pt-4 pb-1",
                        i > 0 && "border-t border-border/20 mt-2",
                      )}
                    >
                      {block.text}
                    </h4>
                  ) : (
                    <h5 className="text-[0.8125rem] font-medium text-foreground/80 pt-2 pb-0.5">
                      {block.text}
                    </h5>
                  )}
                </div>
              );
            }
            if ((block.type === "narrative" || block.type === "beat") && block.text) {
              return (
                <React.Fragment key={`t-${i}`}>
                  {renderParagraphs(block.text, `t-${i}`)}
                </React.Fragment>
              );
            }
            if (block.type === "reference" && block.file && block.snippet) {
              return <DiffCard key={`r-${i}`} file={block.file} snippet={block.snippet} anchors={block.anchors} onOpenFile={block.action === "read" ? undefined : onOpenFile} />;
            }
            return null;
          })}
        </div>
        {controls}
      </div>
    </div>
  );
}

/** Timeline-style sidebar — mirrors the ActivityTimeline visual language. */
function StoryTimelineSidebar({
  blocks,
  scrollRef,
}: {
  blocks: StoryBlock[];
  scrollRef: React.RefObject<HTMLDivElement | null>;
}) {
  // Build hierarchy: ## sections with ### children. Memoized so the observer below
  // is not torn down and rebuilt on every activeIdx change.
  const sections = useMemo(() => {
    const out: Array<{
      idx: number;
      text: string;
      children: Array<{ idx: number; text: string }>;
    }> = [];
    for (const [i, b] of blocks.entries()) {
      if (b.type !== "heading" || !b.text) continue;
      const text = b.text;
      const level = b.level ?? 2;
      if (level <= 2) {
        out.push({ idx: i, text, children: [] });
      } else {
        const last = out[out.length - 1];
        if (last) last.children.push({ idx: i, text });
      }
    }
    return out;
  }, [blocks]);

  const [activeIdx, setActiveIdx] = useState<number | null>(null);

  useEffect(() => {
    const container = scrollRef.current;
    if (!container || sections.length === 0) return;

    const allHeadingIds = sections.flatMap((s) => [
      s.idx,
      ...s.children.map((c) => c.idx),
    ]);

    const observer = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          if (entry.isIntersecting) {
            const id = entry.target.getAttribute("id");
            if (id) {
              setActiveIdx(parseInt(id.replace("story-heading-", ""), 10));
            }
            break;
          }
        }
      },
      { root: container, rootMargin: "-10% 0px -80% 0px", threshold: 0 },
    );

    for (const idx of allHeadingIds) {
      const el = container.querySelector(`#story-heading-${idx}`);
      if (el) observer.observe(el);
    }

    return () => observer.disconnect();
  }, [sections, scrollRef]);

  if (sections.length < 2) return null;

  const scrollTo = (idx: number) => {
    const el = scrollRef.current?.querySelector(`#story-heading-${idx}`);
    el?.scrollIntoView({ behavior: "smooth", block: "start" });
  };

  // Determine which section is "active" (contains the active heading)
  const activeSectionIdx = sections.findIndex((s) =>
    s.idx === activeIdx || s.children.some((c) => c.idx === activeIdx),
  );

  return (
    <nav className="w-52 shrink-0 border-r border-border/30 overflow-y-auto py-3 px-3 hidden lg:block">
      <div className="flex items-center gap-1.5 mb-3 px-1">
        <BookOpen size={13} className="text-muted-foreground" />
        <span className="text-[0.75rem] font-semibold text-muted-foreground uppercase tracking-wider">Story</span>
      </div>
      <div className="space-y-0.5">
        {sections.map((section, si) => {
          const isSectionActive = si === activeSectionIdx;
          return (
            <div key={section.idx}>
              {/* Section header — like an ActivitySection */}
              <button
                type="button"
                onClick={() => scrollTo(section.idx)}
                className={cn(
                  "flex items-center gap-2 w-full text-left py-1.5 px-1 rounded-sm transition-colors",
                  isSectionActive
                    ? "text-foreground"
                    : "text-muted-foreground hover:text-foreground/80 hover:bg-accent/50",
                )}
              >
                <span
                  className={cn(
                    "w-2 h-2 rounded-full shrink-0",
                    isSectionActive ? "bg-blue-400" : "bg-muted-foreground/40",
                  )}
                />
                <span
                  className={cn(
                    "text-[0.75rem] leading-snug truncate",
                    isSectionActive ? "font-semibold" : "font-medium",
                  )}
                  title={section.text}
                >
                  {section.text}
                </span>
              </button>
              {/* Sub-headings — like steps within an activity */}
              {section.children.length > 0 && isSectionActive && (
                <div className="ml-[11px] pl-2 border-l-2 border-border space-y-0.5 pb-1">
                  {section.children.map((child) => {
                    const isChildActive = child.idx === activeIdx;
                    return (
                      <button
                        key={child.idx}
                        type="button"
                        onClick={() => scrollTo(child.idx)}
                        className={cn(
                          "flex items-start gap-1.5 w-full text-left py-1 px-1 rounded-sm transition-colors",
                          isChildActive
                            ? "text-foreground bg-primary/5"
                            : "text-muted-foreground/70 hover:text-foreground/70 hover:bg-accent/50",
                        )}
                      >
                        <span
                          className={cn(
                            "w-1.5 h-1.5 rounded-full shrink-0 mt-[5px]",
                            isChildActive ? "bg-blue-400" : "bg-muted-foreground/30",
                          )}
                        />
                        <span
                          className={cn(
                            "text-[0.75rem] leading-snug",
                            isChildActive && "font-medium text-foreground/80",
                          )}
                          title={child.text}
                        >
                          {child.text}
                        </span>
                      </button>
                    );
                  })}
                </div>
              )}
            </div>
          );
        })}
      </div>
    </nav>
  );
}

export function StorySubView({ jobId, onOpenFile }: StorySubViewProps) {
  return (
    <div className="h-full overflow-hidden">
      <TrailStory key={jobId} jobId={jobId} onOpenFile={onOpenFile} />
    </div>
  );
}
