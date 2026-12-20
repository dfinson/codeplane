import { useMemo, useRef, useState } from "react";
import { useVirtualizer } from "@tanstack/react-virtual";
import { MessageSquarePlus } from "lucide-react";
import { cn } from "../lib/utils";
import type { DiffFileModel, ReviewComment, ReviewCommentSide } from "../api/types";
import { ReviewCommentComposer } from "./ReviewCommentComposer";
import { ReviewCommentThread } from "./ReviewCommentThread";
import type { ReviewCommentsApi } from "./useReviewComments";

interface LineRow {
  kind: "line";
  key: string;
  hunkKey: string;
  type: "context" | "addition" | "deletion";
  content: string;
  oldLine: number | null;
  newLine: number | null;
  side: ReviewCommentSide;
  line: number;
}

interface HunkHeaderRow {
  kind: "hunk";
  key: string;
  header: string;
}

type Row = LineRow | HunkHeaderRow;

function anchorKey(hunkKey: string, side: string, line: number): string {
  return `${hunkKey}|${side}|${line}`;
}

function buildReviewRows(file: DiffFileModel): Row[] {
  const rows: Row[] = [];
  file.hunks.forEach((hunk, hunkIdx) => {
    const hunkKey = hunk.hunkKey ?? "";
    rows.push({
      kind: "hunk",
      key: `h${hunkIdx}`,
      header: `@@ -${hunk.oldStart},${hunk.oldLines} +${hunk.newStart},${hunk.newLines} @@`,
    });
    let oldLine = hunk.oldStart;
    let newLine = hunk.newStart;
    hunk.lines.forEach((l, lineIdx) => {
      const key = `h${hunkIdx}l${lineIdx}`;
      if (l.type === "deletion") {
        rows.push({ kind: "line", key, hunkKey, type: l.type, content: l.content, oldLine, newLine: null, side: "old", line: oldLine });
        oldLine += 1;
      } else if (l.type === "addition") {
        rows.push({ kind: "line", key, hunkKey, type: l.type, content: l.content, oldLine: null, newLine, side: "new", line: newLine });
        newLine += 1;
      } else {
        rows.push({ kind: "line", key, hunkKey, type: l.type, content: l.content, oldLine, newLine, side: "new", line: newLine });
        oldLine += 1;
        newLine += 1;
      }
    });
  });
  return rows;
}

interface ReviewCommentsPanelProps {
  file: DiffFileModel;
  api: ReviewCommentsApi;
}

export function ReviewCommentsPanel({ file, api }: ReviewCommentsPanelProps) {
  const rows = useMemo(() => buildReviewRows(file), [file]);
  const [composerFor, setComposerFor] = useState<string | null>(null);
  const triggerRefs = useRef(new Map<string, HTMLButtonElement>());
  const scrollRef = useRef<HTMLDivElement>(null);

  const { inline, outdated, repliesByRoot } = useMemo(() => {
    const fileComments = api.comments.filter((c) => c.filePath === file.path);
    const rendered = new Set<string>();
    for (const row of rows) {
      if (row.kind === "line" && row.hunkKey) rendered.add(anchorKey(row.hunkKey, row.side, row.line));
    }
    const byRoot = new Map<string, ReviewComment[]>();
    const inlineMap = new Map<string, ReviewComment[]>();
    const outdatedRoots: ReviewComment[] = [];
    for (const c of fileComments) {
      if (c.parentCommentId) {
        const list = byRoot.get(c.parentCommentId) ?? [];
        list.push(c);
        byRoot.set(c.parentCommentId, list);
      }
    }
    for (const c of fileComments) {
      if (c.parentCommentId) continue;
      const key = c.hunkKey && c.line != null ? anchorKey(c.hunkKey, c.side, c.line) : null;
      if (!c.outdated && key && rendered.has(key)) {
        const list = inlineMap.get(key) ?? [];
        list.push(c);
        inlineMap.set(key, list);
      } else {
        outdatedRoots.push(c);
      }
    }
    const byCreated = (a: ReviewComment, b: ReviewComment) => Date.parse(a.createdAt) - Date.parse(b.createdAt);
    byRoot.forEach((list) => list.sort(byCreated));
    inlineMap.forEach((list) => list.sort(byCreated));
    outdatedRoots.sort(byCreated);
    return { inline: inlineMap, outdated: outdatedRoots, repliesByRoot: byRoot };
  }, [api.comments, file.path, rows]);

  const virtualizer = useVirtualizer({
    count: rows.length,
    getScrollElement: () => scrollRef.current,
    estimateSize: () => 20,
    overscan: 30,
    getItemKey: (index) => rows[index]?.key ?? index,
  });

  const closeComposer = (key: string) => {
    setComposerFor(null);
    requestAnimationFrame(() => triggerRefs.current.get(key)?.focus());
  };

  const reply = (parentCommentId: string, body: string) => api.create({ parentCommentId, body });

  const renderThread = (root: ReviewComment, isOutdated = false) => (
    <ReviewCommentThread
      key={root.id}
      root={root}
      replies={repliesByRoot.get(root.id) ?? []}
      outdated={isOutdated}
      onReply={reply}
      onUpdate={api.update}
      onDelete={api.remove}
    />
  );

  return (
    <div ref={scrollRef} className="h-full overflow-y-auto bg-[#1e1e1e] font-mono text-xs" data-testid="review-comments-panel">
      {api.loading && <p className="px-3 py-2 font-sans text-[0.75rem] text-muted-foreground">Loading comments…</p>}
      {api.error && (
        <p role="alert" className="px-3 py-2 font-sans text-[0.75rem] text-red-400">
          Could not load review comments: {api.error}
        </p>
      )}
      {outdated.length > 0 && (
        <section aria-label="Outdated comments" className="border-b border-border px-3 py-2 font-sans">
          <h3 className="mb-1 text-[0.75rem] font-semibold uppercase tracking-wide text-muted-foreground">
            Outdated comments ({outdated.length})
          </h3>
          {outdated.map((root) => renderThread(root, true))}
        </section>
      )}
      <div role="list" aria-label={`Review lines for ${file.path}`} style={{ height: `${virtualizer.getTotalSize()}px`, width: "100%", position: "relative" }}>
        {virtualizer.getVirtualItems().map((item) => {
          const row = rows[item.index];
          if (!row) return null;
          const style = { position: "absolute" as const, top: 0, left: 0, width: "100%", transform: `translateY(${item.start}px)` };
          if (row.kind === "hunk") {
            return (
              <div key={item.key} data-index={item.index} ref={virtualizer.measureElement} style={style} role="listitem">
                <div className="bg-[#264f78]/30 px-3 py-0.5 text-[#9cdcfe]/80">{row.header}</div>
              </div>
            );
          }
          const key = anchorKey(row.hunkKey, row.side, row.line);
          const threads = row.hunkKey ? inline.get(key) ?? [] : [];
          const sideLabel = row.side === "old" ? "old line" : "line";
          return (
            <div key={item.key} data-index={item.index} ref={virtualizer.measureElement} style={style} role="listitem">
              <div
                className={cn(
                  "group flex items-stretch",
                  row.type === "addition" && "bg-green-500/10",
                  row.type === "deletion" && "bg-red-500/10",
                )}
              >
                <span className="w-10 shrink-0 select-none px-1 text-right text-[#6e7681]">{row.oldLine ?? ""}</span>
                <span className="w-10 shrink-0 select-none px-1 text-right text-[#6e7681]">{row.newLine ?? ""}</span>
                <span className="flex w-6 shrink-0 items-center justify-center">
                  {row.hunkKey && (
                    <button
                      type="button"
                      ref={(el) => {
                        if (el) triggerRefs.current.set(key, el);
                        else triggerRefs.current.delete(key);
                      }}
                      aria-label={`Comment on ${sideLabel} ${row.line}`}
                      aria-expanded={composerFor === key}
                      onClick={() => setComposerFor(composerFor === key ? null : key)}
                      className="rounded text-primary opacity-0 hover:bg-primary/20 focus:opacity-100 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-primary group-hover:opacity-100 group-focus-within:opacity-100 aria-expanded:opacity-100 [@media(pointer:coarse)]:opacity-100"
                    >
                      <MessageSquarePlus size={12} />
                    </button>
                  )}
                </span>
                <span
                  className={cn(
                    "w-4 shrink-0 select-none text-center",
                    row.type === "addition" ? "text-green-400" : row.type === "deletion" ? "text-red-400" : "text-[#6e7681]",
                  )}
                  aria-hidden="true"
                >
                  {row.type === "addition" ? "+" : row.type === "deletion" ? "-" : " "}
                </span>
                <span className="min-w-0 flex-1 whitespace-pre-wrap break-all pr-3 text-[#d4d4d4]">{row.content}</span>
              </div>
              {(threads.length > 0 || composerFor === key) && (
                <div className="py-1 pl-[6.5rem] pr-3">
                  {threads.map((root) => renderThread(root))}
                  {composerFor === key && (
                    <ReviewCommentComposer
                      label={`Comment on ${sideLabel} ${row.line}`}
                      onSubmit={async (body) => {
                        await api.create({ filePath: file.path, hunkKey: row.hunkKey, side: row.side, line: row.line, body });
                        closeComposer(key);
                      }}
                      onCancel={() => closeComposer(key)}
                    />
                  )}
                </div>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}
