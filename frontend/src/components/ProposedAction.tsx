import { FileText, Folder, Pencil, FilePlus, Terminal, Globe, Bot, Search } from "lucide-react";
import { actionCommand, actionKind, isFolder, parsePolicyAction, toolWords, type ActionKind } from "../lib/policyAction";
import { hideAbsolutePaths, hideWorktreeRoot } from "../lib/pathDisplay";
import { detectLanguage } from "../lib/detectLanguage";
import { cn } from "../lib/utils";
import { useStore } from "../store";
import { KIND_ICON_COLORS, type ClusterKind } from "./CuratedFeedLogic";
import { DiffLines } from "./CuratedFeedPreviews";
import { SyntaxBlock } from "./SyntaxBlock";
import { ShellCommandLines, abbreviatePath, pathTooltip } from "./ToolRenderers";

/** Same icon and color family the job feed uses for the equivalent tool step. */
const KIND: Record<ActionKind, { cluster: ClusterKind; icon: typeof FileText; label: string }> = {
  execute: { cluster: "execute", icon: Terminal, label: "Run command" },
  read: { cluster: "read", icon: FileText, label: "Read file" },
  search: { cluster: "search", icon: Search, label: "Search" },
  edit: { cluster: "write", icon: Pencil, label: "Edit file" },
  create: { cluster: "create", icon: FilePlus, label: "Create file" },
  web: { cluster: "web", icon: Globe, label: "Web request" },
  other: { cluster: "other", icon: Bot, label: "Tool call" },
};

function str(value: unknown): string | undefined {
  return typeof value === "string" && value ? value : undefined;
}

/** Like {@link str} but keeps empty strings, which are meaningful edit operands (a deletion has an empty replacement). */
function operand(...values: unknown[]): string | undefined {
  return values.find((value): value is string => typeof value === "string");
}

function verbatim(value: unknown): string {
  return typeof value === "string" ? value : JSON.stringify(value, null, 2);
}

function display(value: unknown, root: string | null): string {
  return hideAbsolutePaths(verbatim(value), root);
}

function splitUrl(raw: string): { host: string; rest: string } | null {
  try {
    const url = new URL(raw);
    return { host: url.host, rest: `${url.pathname === "/" ? "" : url.pathname}${url.search}` };
  } catch {
    return null;
  }
}

function PathLine({ path, root, extra }: { path: string; root: string | null; extra?: string | null }) {
  return (
    <div className="px-3 py-1.5 flex items-center gap-2 min-w-0 font-mono">
      <span className="min-w-0 truncate text-foreground/85" title={pathTooltip(path, root)}>{abbreviatePath(path, root)}</span>
      {extra && <span className="shrink-0 text-muted-foreground">{extra}</span>}
    </div>
  );
}

function lineRange(args: Record<string, unknown>): string | null {
  const range = args.view_range;
  if (Array.isArray(range) && range.length >= 2) return `lines ${range[0]}-${range[1] === -1 ? "end" : range[1]}`;
  const start = args.startLine ?? args.start_line;
  const end = args.endLine ?? args.end_line;
  return typeof start === "number" && typeof end === "number" ? `lines ${start}-${end}` : null;
}

function ActionBody({ kind, args, command, root }: { kind: ActionKind; args: Record<string, unknown>; command: string | null; root: string | null }) {
  const path = str(args.path) ?? str(args.file_path) ?? str(args.filePath);
  switch (kind) {
    case "execute":
      return (
        <div className="max-h-48 overflow-auto bg-zinc-950/30 px-3 py-1.5 font-mono text-[0.8125rem] sm:text-xs" title={command ?? undefined}>
          <ShellCommandLines command={hideAbsolutePaths(command ?? "", root)} />
        </div>
      );
    case "read":
      return path ? <PathLine path={path} root={root} extra={lineRange(args)} /> : null;
    case "search": {
      const pattern = str(args.pattern) ?? str(args.query) ?? "";
      const within = str(args.glob) ?? (path ? abbreviatePath(path, root) : undefined);
      return (
        <div className="px-3 py-1.5 flex items-center gap-2 min-w-0 font-mono">
          <span className="min-w-0 break-words text-foreground/85" title={pattern}>{hideAbsolutePaths(pattern, root)}</span>
          {within && <span className="shrink-0 text-muted-foreground/60" title={path ? pathTooltip(path, root) : undefined}>in {within}</span>}
        </div>
      );
    }
    case "edit": {
      const oldStr = operand(args.old_str, args.old_string, args.oldString);
      const newStr = operand(args.new_str, args.new_string, args.newString);
      return (
        <>
          {path && <PathLine path={path} root={root} />}
          {oldStr != null && newStr != null && (
            <div className="max-h-60 overflow-auto border-t border-border/20 px-3 py-1.5">
              <DiffLines oldStr={hideWorktreeRoot(oldStr, root)} newStr={hideWorktreeRoot(newStr, root)} />
            </div>
          )}
        </>
      );
    }
    case "create": {
      const content = str(args.file_text) ?? str(args.content);
      return (
        <>
          {path && <PathLine path={path} root={root} extra={content ? `${content.split("\n").length} lines` : null} />}
          {content && (
            <div className="border-t border-border/20 border-l-2 border-l-green-500/30">
              <SyntaxBlock content={hideWorktreeRoot(content, root)} language={detectLanguage(path)} maxLength={600} />
            </div>
          )}
        </>
      );
    }
    case "web": {
      const rawUrl = str(args.url) ?? (Array.isArray(args.urls) ? str(args.urls[0]) : undefined) ?? "";
      const parts = splitUrl(rawUrl);
      return (
        <div className="px-3 py-1.5 flex items-center gap-2 min-w-0 font-mono">
          <span className="shrink-0 rounded bg-sky-500/10 px-1 text-[0.6875rem] font-semibold text-sky-300">{String(args.method ?? "GET").toUpperCase()}</span>
          <span className="min-w-0 break-all">
            {parts ? (
              <>
                <span className="font-semibold text-foreground/90">{parts.host}</span>
                <span className="text-muted-foreground">{parts.rest}</span>
              </>
            ) : (
              <span className="text-foreground/90">{rawUrl}</span>
            )}
          </span>
        </div>
      );
    }
    default: {
      const entries = Object.entries(args).filter(([key]) => key !== "description");
      if (entries.length === 0) return null;
      return (
        <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1 px-3 py-1.5">
          {entries.map(([key, value]) => (
            <div key={key} className="contents">
              <dt className="text-muted-foreground">{key}</dt>
              <dd className="min-w-0 font-mono text-foreground/85" title={verbatim(value)}>
                {value !== null && typeof value === "object" ? (
                  <pre className="max-h-32 overflow-auto whitespace-pre-wrap break-all">{display(value, root)}</pre>
                ) : (
                  <span className="line-clamp-3 break-all">{display(value, root)}</span>
                )}
              </dd>
            </div>
          ))}
        </dl>
      );
    }
  }
}

/**
 * Renders the action a decision is about the way the job feed renders the same
 * tool step: kind icon and label, then the command, file, diff or request itself.
 * Why the policy stopped it follows as a plain line; the signed record stays one
 * click away for audit. Paths are worktree-relative, never absolute.
 */
const STATUS: Record<string, { label: string; className: string }> = {
  pending: { label: "awaiting approval", className: "text-amber-400/90" },
  approved: { label: "approved", className: "text-emerald-400/90" },
  rejected: { label: "rejected", className: "text-red-400/90" },
  withdrawn: { label: "withdrawn", className: "text-muted-foreground/70" },
};

export function ProposedAction({ text, jobId, resolution }: { text: string; jobId?: string | null; resolution?: string | null }) {
  const root = useStore((s) => (jobId ? s.jobs[jobId]?.worktreePath ?? null : null));
  const action = parsePolicyAction(text);
  if (!action) {
    // The preview shortens paths; the exact request stays one click away so the operator can check the real target.
    const shown = hideAbsolutePaths(text, root);
    return (
      <div className="space-y-1 text-xs">
        <pre className="max-h-24 overflow-auto whitespace-pre-wrap break-words rounded bg-black/20 px-2 py-1 text-[0.75rem] text-muted-foreground/80" title={text}>
          {shown}
        </pre>
        {shown !== text && (
          <details className="group">
            <summary className="cursor-pointer select-none py-1 text-muted-foreground/70 hover:text-foreground">Technical details</summary>
            <pre className="mt-1 max-h-60 overflow-auto whitespace-pre-wrap break-all rounded bg-black/20 px-2 py-1.5 font-mono text-[0.6875rem] text-muted-foreground">
              {text}
            </pre>
          </details>
        )}
      </div>
    );
  }
  const kind = actionKind(action);
  const { cluster, label } = KIND[kind];
  let Icon = KIND[kind].icon;
  let heading = label;
  const readPath = str(action.arguments.path) ?? str(action.arguments.file_path) ?? str(action.arguments.filePath);
  if (kind === "read" && readPath && isFolder(action.toolName, readPath)) {
    Icon = Folder;
    heading = "List folder";
  } else if (kind === "other" && action.toolName) {
    heading = /tool_?search/i.test(action.toolName) ? "Tool lookup" : toolWords(action.toolName);
  }
  const description = str(action.arguments.description);
  const status = STATUS[resolution ?? "pending"] ?? { label: resolution ?? "", className: "text-muted-foreground" };
  return (
    <div className="space-y-1.5 text-xs">
      <div className="overflow-hidden rounded-md border border-border/50 bg-muted/10">
        <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 px-3 py-1.5 text-muted-foreground">
          <Icon size={12} className={cn("shrink-0", KIND_ICON_COLORS[cluster])} />
          <span className="shrink-0 font-medium text-foreground/80">{heading}</span>
          {description && (
            <span className="order-last basis-full italic text-muted-foreground/70" title={description}>
              {hideAbsolutePaths(description, root)}
            </span>
          )}
          <span className={cn("ml-auto shrink-0 text-[0.6875rem]", status.className)}>{status.label}</span>
        </div>
        <div className="border-t border-border/20">
          <ActionBody kind={kind} args={action.arguments} command={actionCommand(action)} root={root} />
        </div>
      </div>
      <p className="text-muted-foreground">
        <span className="text-muted-foreground/60">{resolution ? "Why it asked: " : "Why it stopped: "}</span>
        <span>{hideAbsolutePaths(action.reasonText, root)}</span>
      </p>
      <details className="group">
        <summary className="cursor-pointer select-none py-1 text-muted-foreground/70 hover:text-foreground">Technical details</summary>
        <pre className="mt-1 max-h-60 overflow-auto whitespace-pre-wrap break-all rounded bg-black/20 px-2 py-1.5 font-mono text-[0.6875rem] text-muted-foreground">
          {JSON.stringify(action.raw, null, 2)}
        </pre>
      </details>
    </div>
  );
}