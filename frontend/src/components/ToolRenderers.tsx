/* eslint-disable react-refresh/only-export-components -- intentionally exports helpers alongside components */
import { useState } from "react";
import { ChevronDown, Network, Brain, FilePlus, Globe } from "lucide-react";
import { cn } from "../lib/utils";
import { Codicon } from "./ui/codicon";
import { resolveToolIcon, type ToolIconDef } from "../lib/toolIcons";
import { detectLanguage } from "../lib/detectLanguage";
import { SyntaxBlock } from "./SyntaxBlock";
import { stripAnsi } from "../lib/ansi";
import { RunningToolIndicator } from "./RunningToolIndicator";
import type { TranscriptEntry } from "../store";
import { isFailedTool, isRunningTool, isToolOutcome, transcriptReactKey } from "../lib/transcriptIdentity";
import { displayPath, hideAbsolutePaths, hideWorktreeRoot, repositoryRelativePath } from "../lib/pathDisplay";
import { splitShellStatements } from "../lib/shellCommand";
import { useStore } from "../store";

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

export function prettifyJson(raw: string | undefined): string {
  if (!raw) return "";
  try {
    return JSON.stringify(JSON.parse(raw), null, 2);
  } catch {
    return raw;
  }
}

export function formatDuration(ms: number): string {
  if (ms < 1000) return `${ms}ms`;
  return `${(ms / 1000).toFixed(1)}s`;
}

export function stripMcpPrefix(name: string): string {
  return name.includes("/") ? name.split("/").pop()! : name;
}

export function parseArgs(toolArgs?: string): Record<string, unknown> {
  if (!toolArgs) return {};
  try {
    const parsed = JSON.parse(toolArgs);
    return typeof parsed === "object" && parsed !== null ? parsed : {};
  } catch {
    return {};
  }
}

export function countLines(text?: string): number | undefined {
  if (!text) return undefined;
  return text.split("\n").filter((l) => l.trim()).length;
}

/** Repository-relative path when inside the workspace, otherwise only the file name. */
export function abbreviatePath(path: string, worktreeRoot?: string | null): string {
  return repositoryRelativePath(path, worktreeRoot) ?? displayPath(path);
}

/**
 * Tooltip for an abbreviated path: the relative path, or the file name noting it is
 * outside the workspace. Without a known workspace, the location is not claimed.
 */
export function pathTooltip(path: string | undefined, worktreeRoot?: string | null): string | undefined {
  if (!path) return undefined;
  const relative = repositoryRelativePath(path, worktreeRoot);
  if (relative != null) return relative;
  return worktreeRoot ? `${displayPath(path)}, outside the workspace` : displayPath(path);
}

// ---------------------------------------------------------------------------
// TruncatedPayload
// ---------------------------------------------------------------------------

export function TruncatedPayload({ content, maxLength = 500 }: { content: string; maxLength?: number }) {
  const [expanded, setExpanded] = useState(false);
  if (!content || content.length <= maxLength) return <pre className="text-[0.8125rem] sm:text-xs whitespace-pre-wrap break-all">{content}</pre>;
  return (
    <div>
      <pre className="text-[0.8125rem] sm:text-xs whitespace-pre-wrap break-all">
        {expanded ? content : content.slice(0, maxLength) + "…"}
      </pre>
      <button
        onClick={() => setExpanded(!expanded)}
        className="text-xs text-primary hover:underline mt-1"
      >
        {expanded ? "Show less" : `Show all (${content.length.toLocaleString()} chars)`}
      </button>
    </div>
  );
}

// ---------------------------------------------------------------------------
// ReasoningBlock
// ---------------------------------------------------------------------------

export function ReasoningBlock({ entry }: { entry: TranscriptEntry }) {
  const [open, setOpen] = useState(false);
  const worktreeRoot = useStore((state) => state.jobs[entry.jobId]?.worktreePath);
  return (
    <div className="rounded-lg border border-border/50 bg-muted/30 overflow-hidden mb-1">
      <button
        onClick={() => setOpen((o) => !o)}
        className="w-full flex items-center gap-2 px-3 py-1.5 text-left text-xs text-muted-foreground hover:text-foreground hover:bg-muted/50 transition-colors"
      >
        <Brain size={11} className="shrink-0 text-violet-400/80" />
        <span className="font-medium">Reasoning</span>
        <ChevronDown
          size={11}
          className={cn("ml-auto shrink-0", open && "rotate-180")}
        />
      </button>
      {open && (
        <div className="px-3 pb-2 text-xs text-muted-foreground whitespace-pre-wrap leading-relaxed border-t border-border/50 pt-2 font-mono">
          {hideAbsolutePaths(entry.content, worktreeRoot)}
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// StructuredToolContent — per-tool-type renderers
// ---------------------------------------------------------------------------

/** One top-level shell statement per line, with the joining operator dimmed in front. */
export function ShellCommandLines({ command }: { command: string }) {
  const statements = splitShellStatements(command);
  return (
    <div className="space-y-0.5">
      {statements.map((statement, index) => (
        <div key={index} className="flex gap-1.5">
          <span className="shrink-0 select-none text-muted-foreground">
            {index === 0 ? "$" : statement.operator}
          </span>
          <span className="min-w-0 text-foreground/90 whitespace-pre-wrap break-words">{statement.text}</span>
        </div>
      ))}
    </div>
  );
}

function splitUrl(raw: string): { host: string; rest: string } | null {
  try {
    const url = new URL(raw);
    return { host: url.host, rest: `${url.pathname === "/" ? "" : url.pathname}${url.search}` };
  } catch {
    return null;
  }
}

export interface StructuredToolContentProps {
  entry: TranscriptEntry;
  /** The call has not run yet because it is waiting for a human decision. */
  pending?: boolean;
}

export function StructuredToolContent({ entry, pending = false }: StructuredToolContentProps) {
  const toolName = stripMcpPrefix(entry.toolName ?? "");
  const args = parseArgs(entry.arguments);
  const worktreeRoot = useStore((state) => state.jobs[entry.jobId]?.worktreePath);
  // Tool output is machine text, so every absolute path in it is rewritten. File
  // content keeps paths outside the worktree verbatim because they are part of the file.
  const output = entry.result ? hideAbsolutePaths(entry.result, worktreeRoot) : entry.result;
  const fileContent = (text: string) => hideWorktreeRoot(text, worktreeRoot);
  const outcome = (doneLabel: string) => pending
    ? "awaiting approval"
    : isFailedTool(entry) ? "→ failed" : isToolOutcome(entry.kind) ? doneLabel : "Outcome unrecorded";

  switch (toolName) {
    case "Bash":
    case "bash":
    case "powershell":
    case "pwsh":
    case "run_in_terminal": {
      const rawCommand = (args.command as string) ?? "";
      const command = hideAbsolutePaths(rawCommand, worktreeRoot);
      const description = hideAbsolutePaths((args.description as string) ?? "", worktreeRoot);
      const lang = toolName === "powershell" || toolName === "pwsh" ? "powershell" : "bash";
      return (
        <div className="font-mono text-xs">
          {description && (
            <div className="px-3 py-1 text-muted-foreground border-b border-border/30 text-[0.75rem]">
              {description}
            </div>
          )}
          <div className={cn(
            "px-3 py-1.5",
            entry.result && "border-b border-border/30",
            isFailedTool(entry) ? "bg-red-950/30" : "bg-zinc-950/50",
          )} title={rawCommand || undefined}>
            <ShellCommandLines command={command} />
          </div>
          {entry.result && (
            <SyntaxBlock content={stripAnsi(output!)} language={lang} maxLength={600} />
          )}
        </div>
      );
    }
    case "Read":
    case "read_file": {
      const filePath = (args.filePath ?? args.file_path ?? args.path ?? "") as string;
      const startLine = (args.startLine ?? args.start_line) as number | undefined;
      const endLine = (args.endLine ?? args.end_line) as number | undefined;
      const lines = countLines(entry.result);
      const shortPath = abbreviatePath(filePath, worktreeRoot);
      const range = startLine && endLine ? `lines ${startLine}–${endLine}` : null;
      return (
        <div className="font-mono text-xs">
          <div className={cn("px-3 py-1.5 flex items-center gap-2", entry.result && "border-b border-border/30")}>
            <Codicon name="file-code" size={11} className="text-blue-400 shrink-0" />
            <span className="text-foreground/80" title={pathTooltip(filePath, worktreeRoot)}>{shortPath}</span>
            {range && <span className="text-muted-foreground">{range}</span>}
            {lines != null && <span className="text-muted-foreground/60">({lines} lines)</span>}
          </div>
          {entry.result && (
            <div className="px-3 py-1.5">
              <TruncatedPayload content={fileContent(entry.result)} maxLength={800} />
            </div>
          )}
        </div>
      );
    }
    case "replace_string_in_file":
    case "str_replace_based_edit_tool":
    case "str_replace_editor":
    case "edit":
    case "Edit":
    case "insert_edit_into_file": {
      const filePath = (args.filePath ?? args.file_path ?? args.path ?? "") as string;
      const shortPath = abbreviatePath(filePath, worktreeRoot);
      const oldStr = (args.old_str ?? args.old_string ?? args.oldString) as string | undefined;
      const newStr = (args.new_str ?? args.new_string ?? args.newString) as string | undefined;
      return (
        <div className="px-3 py-1.5 text-xs">
          <div className="flex items-center gap-2">
            <Codicon name="edit" size={11} className="text-amber-400 shrink-0" />
            <span className="font-mono text-foreground/80" title={pathTooltip(filePath, worktreeRoot)}>{shortPath}</span>
            <span className="text-muted-foreground">
              {outcome("→ applied")}
            </span>
          </div>
          {typeof oldStr === "string" && typeof newStr === "string" && (
            <div className="mt-1.5 font-mono text-[0.75rem] leading-relaxed pl-5">
              <div className="text-red-400/80">- {fileContent(oldStr).slice(0, 80)}{oldStr.length > 80 ? "…" : ""}</div>
              <div className="text-green-400/80">+ {fileContent(newStr).slice(0, 80)}{newStr.length > 80 ? "…" : ""}</div>
            </div>
          )}
        </div>
      );
    }
    case "multi_replace_string_in_file":
    case "MultiEdit": {
      const edits = (args.replacements ?? args.edits ?? []) as Array<Record<string, unknown>>;
      const paths: string[] = [...new Set(
        edits
          .map((e) => (e.filePath ?? e.file_path ?? e.path ?? "") as string)
          .filter(Boolean)
          .map((p) => abbreviatePath(p, worktreeRoot)),
      )];
      const label = paths.length
        ? paths.slice(0, 3).join(", ") + (paths.length > 3 ? "…" : "")
        : `${edits.length} location${edits.length !== 1 ? "s" : ""}`;
      return (
        <div className="px-3 py-1.5 text-xs">
          <div className="flex items-center gap-2">
            <Codicon name="edit" size={11} className="text-amber-400 shrink-0" />
            <span className="font-mono text-foreground/80">{label}</span>
            <span className="text-muted-foreground">
              {outcome("→ applied")}
            </span>
          </div>
          {edits.slice(0, 3).map((e, i) => {
            const rawPath = (e.filePath ?? e.file_path ?? e.path ?? "") as string;
            const p = abbreviatePath(rawPath, worktreeRoot);
            const oldStr = (e.old_string ?? e.old_str ?? e.oldString) as string | undefined;
            const newStr = (e.new_string ?? e.new_str ?? e.newString) as string | undefined;
            return (
              <div key={i} className="mt-1.5 pl-5">
                {paths.length > 1 && <div className="text-muted-foreground/60 font-mono text-[0.6875rem]" title={pathTooltip(rawPath, worktreeRoot)}>{p}</div>}
                {typeof oldStr === "string" && typeof newStr === "string" && (
                  <div className="font-mono text-[0.75rem] leading-relaxed">
                    <div className="text-red-400/80">- {fileContent(oldStr).slice(0, 80)}{oldStr.length > 80 ? "…" : ""}</div>
                    <div className="text-green-400/80">+ {fileContent(newStr).slice(0, 80)}{newStr.length > 80 ? "…" : ""}</div>
                  </div>
                )}
              </div>
            );
          })}
          {edits.length > 3 && (
            <div className="mt-1 pl-5 text-muted-foreground/60 text-[0.6875rem]">
              +{edits.length - 3} more edit{edits.length - 3 !== 1 ? "s" : ""}
            </div>
          )}
        </div>
      );
    }
    case "grep_search":
    case "semantic_search":
    case "file_search": {
      const query = (args.query ?? args.pattern ?? "") as string;
      const lines = countLines(entry.result);
      return (
        <div className="font-mono text-xs">
          <div className={cn("px-3 py-1.5 flex items-center gap-2", entry.result && "border-b border-border/30")}>
            <Codicon name="search" size={11} className="text-blue-400 shrink-0" />
            <span className="text-foreground/80">&ldquo;{hideAbsolutePaths(query, worktreeRoot)}&rdquo;</span>
            {lines != null && <span className="text-muted-foreground">→ {lines} matches</span>}
          </div>
          {entry.result && (
            <SyntaxBlock content={output!} maxLength={800} />
          )}
        </div>
      );
    }
    case "Write":
    case "create_file":
    case "create":
    case "write": {
      const filePath = (args.filePath ?? args.file_path ?? args.path ?? "") as string;
      const fileText = (args.file_text ?? args.content) as string | undefined;
      const verb = toolName === "write" || toolName === "Write" ? "written" : "created";
      return (
        <div className="text-xs">
          <div className={cn("px-3 py-1.5 flex items-center gap-2", typeof fileText === "string" && "border-b border-border/30")}>
            <FilePlus size={11} className="text-green-400 shrink-0" />
            <span className="font-mono text-foreground/80" title={pathTooltip(filePath, worktreeRoot)}>{abbreviatePath(filePath, worktreeRoot)}</span>
            <span className="text-muted-foreground">{pending ? `to be ${verb}, awaiting approval` : `→ ${verb}`}</span>
          </div>
          {typeof fileText === "string" && (
            <SyntaxBlock content={fileContent(fileText)} language={detectLanguage(filePath)} maxLength={600} />
          )}
        </div>
      );
    }
    case "web_fetch":
    case "fetch_webpage":
    case "fetch":
    case "WebFetch": {
      const rawUrl = String(args.url ?? (Array.isArray(args.urls) ? args.urls[0] : "") ?? "");
      const method = String(args.method ?? "GET").toUpperCase();
      const query = (args.prompt ?? args.query) as string | undefined;
      const parts = splitUrl(rawUrl);
      return (
        <div className="font-mono text-xs">
          <div className={cn("px-3 py-1.5 flex items-center gap-2 min-w-0", (query || entry.result) && "border-b border-border/30")}>
            <Globe size={11} className="text-sky-400 shrink-0" />
            <span className="shrink-0 rounded bg-sky-500/10 px-1 text-[0.6875rem] font-semibold text-sky-300">{method}</span>
            <span className="min-w-0 truncate" title={rawUrl}>
              {parts ? (
                <>
                  <span className="font-semibold text-foreground/90">{parts.host}</span>
                  <span className="text-muted-foreground">{parts.rest}</span>
                </>
              ) : (
                <span className="text-foreground/90">{rawUrl}</span>
              )}
            </span>
            {pending && <span className="shrink-0 text-muted-foreground">awaiting approval</span>}
          </div>
          {query && (
            <div className={cn("px-3 py-1 font-sans text-muted-foreground", entry.result && "border-b border-border/30")}>
              {hideAbsolutePaths(query, worktreeRoot)}
            </div>
          )}
          {entry.result && (
            <SyntaxBlock content={output!} maxLength={600} />
          )}
        </div>
      );
    }
    case "view": {
      const path = (args.path as string) ?? "";
      const viewRange = args.view_range as [number, number] | undefined;
      const lines = countLines(entry.result);
      const range = Array.isArray(viewRange) && viewRange.length >= 2
        ? `lines ${viewRange[0]}–${viewRange[1] === -1 ? "end" : viewRange[1]}`
        : null;
      const lang = detectLanguage(path);
      return (
        <div className="font-mono text-xs">
          <div className={cn("px-3 py-1.5 flex items-center gap-2", entry.result && "border-b border-border/30")}>
            <Codicon name="file-code" size={11} className="text-blue-400 shrink-0" />
            <span className="text-foreground/80" title={pathTooltip(path, worktreeRoot)}>{abbreviatePath(path, worktreeRoot)}</span>
            {range && <span className="text-muted-foreground">{range}</span>}
            {lines != null && <span className="text-muted-foreground/60">({lines} lines)</span>}
          </div>
          {entry.result && (
            <SyntaxBlock
              content={fileContent(entry.result)}
              language={lang}
              maxLength={800}
              showLineNumbers={!!viewRange}
              startLine={Array.isArray(viewRange) ? viewRange[0] : 1}
            />
          )}
        </div>
      );
    }
    case "Glob":
    case "glob": {
      const pattern = (args.pattern as string) ?? "";
      const searchPath = (args.path as string) ?? "";
      const lines = countLines(entry.result);
      return (
        <div className="font-mono text-xs">
          <div className={cn("px-3 py-1.5 flex items-center gap-2", entry.result && "border-b border-border/30")}>
            <Codicon name="search" size={11} className="text-blue-400 shrink-0" />
            <span className="text-foreground/80">{hideAbsolutePaths(pattern, worktreeRoot)}</span>
            {searchPath && <span className="text-muted-foreground/60" title={pathTooltip(searchPath, worktreeRoot)}>in {abbreviatePath(searchPath, worktreeRoot)}</span>}
            {lines != null && <span className="text-muted-foreground">→ {lines} files</span>}
          </div>
          {entry.result && (
            <SyntaxBlock content={output!} maxLength={800} />
          )}
        </div>
      );
    }
    case "Grep":
    case "grep": {
      const pattern = (args.pattern ?? args.query ?? "") as string;
      const searchPath = (args.path as string) ?? "";
      const globFilter = (args.glob as string) ?? "";
      const lines = countLines(entry.result);
      return (
        <div className="font-mono text-xs">
          <div className={cn("px-3 py-1.5 flex items-center gap-2", entry.result && "border-b border-border/30")}>
            <Codicon name="search" size={11} className="text-blue-400 shrink-0" />
            <span className="text-foreground/80">&ldquo;{hideAbsolutePaths(pattern, worktreeRoot)}&rdquo;</span>
            {(globFilter || searchPath) && (
              <span className="text-muted-foreground/60" title={globFilter ? undefined : pathTooltip(searchPath, worktreeRoot)}>in {globFilter || abbreviatePath(searchPath, worktreeRoot)}</span>
            )}
            {lines != null && <span className="text-muted-foreground">→ {lines} matches</span>}
          </div>
          {entry.result && (
            <SyntaxBlock content={output!} maxLength={800} />
          )}
        </div>
      );
    }
    case "LS":
    case "list_dir": {
      const path = (args.path as string) ?? "";
      const lines = countLines(entry.result);
      return (
        <div className="font-mono text-xs">
          <div className={cn("px-3 py-1.5 flex items-center gap-2", entry.result && "border-b border-border/30")}>
            <Codicon name="file-code" size={11} className="text-blue-400 shrink-0" />
            <span className="text-foreground/80" title={pathTooltip(path, worktreeRoot)}>{abbreviatePath(path, worktreeRoot) || "."}</span>
            {lines != null && <span className="text-muted-foreground/60">({lines} entries)</span>}
          </div>
          {entry.result && (
            <SyntaxBlock content={output!} maxLength={600} />
          )}
        </div>
      );
    }
    case "skill": {
      const skillName = (args.skill as string) ?? "";
      const displayName = skillName
        ? skillName.replace(/-/g, " ").replace(/\b\w/g, (c) => c.toUpperCase())
        : (entry.toolTitle ?? entry.toolDisplay ?? entry.toolName ?? "Skill");
      return (
        <div className="font-mono text-xs">
          <div className={cn(
            "px-3 py-1.5 flex items-center gap-2",
            entry.result && "border-b border-border/30",
          )}>
            <Codicon name="robot" size={11} className="text-purple-400 shrink-0" />
            <span className="text-foreground/80">{displayName}</span>
            {(entry.result || pending) && (
              <span className="text-muted-foreground">
                {outcome("→ done")}
              </span>
            )}
          </div>
          {entry.result && (
            <SyntaxBlock content={output!} maxLength={400} />
          )}
        </div>
      );
    }
    default:
      return null;
  }
}

export function hasStructuredRenderer(toolName?: string): boolean {
  if (!toolName) return false;
  const name = stripMcpPrefix(toolName);
  return [
    "bash", "run_in_terminal", "Bash", "powershell", "pwsh",
    "read_file", "Read",
    "replace_string_in_file", "multi_replace_string_in_file", "str_replace_based_edit_tool",
    "str_replace_editor", "edit", "Edit", "insert_edit_into_file", "MultiEdit",
    "create_file", "create", "write", "Write",
    "web_fetch", "fetch_webpage", "fetch", "WebFetch",
    "view",
    "glob", "Glob",
    "grep", "Grep",
    "grep_search", "semantic_search", "file_search",
    "list_dir", "LS",
    "skill",
  ].includes(name);
}

// ---------------------------------------------------------------------------
// ToolDetail — full tool call detail (issue banner + structured + fallback)
// ---------------------------------------------------------------------------

export function ToolDetail({ entry }: { entry: TranscriptEntry }) {
  const worktreeRoot = useStore((state) => state.jobs[entry.jobId]?.worktreePath);
  return (
    <div className="ml-0 mt-1 mb-2 rounded border border-border/40 bg-muted/20 text-[0.8125rem] sm:text-xs overflow-hidden">
      {isFailedTool(entry) && entry.toolIssue && (
        <div className="px-3 py-1.5 bg-red-500/5 border-b border-border/30">
          <span className="text-red-400 font-medium">{hideAbsolutePaths(entry.toolIssue, worktreeRoot)}</span>
        </div>
      )}
      <StructuredToolContent entry={entry} />
      {!hasStructuredRenderer(entry.toolName) && (
        <>
          {entry.arguments && (
            <div className="px-3 py-1.5 border-b border-border/30">
              <span className="text-muted-foreground font-medium text-[0.6875rem] uppercase">Input</span>
              <pre className="mt-0.5 whitespace-pre-wrap break-all text-xs">{hideAbsolutePaths(prettifyJson(entry.arguments), worktreeRoot)}</pre>
            </div>
          )}
          {entry.result && (
            <div className="px-3 py-1.5">
              <span className="text-muted-foreground font-medium text-[0.6875rem] uppercase">Output</span>
              <SyntaxBlock content={hideAbsolutePaths(entry.result, worktreeRoot)} maxLength={500} />
            </div>
          )}
        </>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// ToolIconGlyph
// ---------------------------------------------------------------------------

export function ToolIconGlyph({ icon, className }: { icon: ToolIconDef; className?: string }) {
  if (icon.kind === "codicon") {
    return <Codicon name={icon.name} size={13} className={className} />;
  }
  const Icon = icon.icon;
  return <Icon size={13} className={className} />;
}

// ---------------------------------------------------------------------------
// Sub-agent support
// ---------------------------------------------------------------------------

const SUB_AGENT_TOOLS = new Set(["Task", "task", "runSubagent", "search_subagent", "skill"]);

function isSubagentTool(toolName?: string): boolean {
  if (!toolName) return false;
  return SUB_AGENT_TOOLS.has(stripMcpPrefix(toolName));
}

interface ToolSegment {
  type: "standalone" | "subagent-group";
  entry: TranscriptEntry;
  children: TranscriptEntry[];
}

export function groupToolCalls(calls: TranscriptEntry[]): ToolSegment[] {
  const segments: ToolSegment[] = [];
  let i = 0;

  while (i < calls.length) {
    const call = calls[i]!;

    if (isSubagentTool(call.toolName)) {
      const children: TranscriptEntry[] = [];

      if (isRunningTool(call)) {
        i++;
        while (i < calls.length) {
          children.push(calls[i]!);
          i++;
        }
      } else {
        i++;
        if (call.toolDurationMs != null && call.toolDurationMs > 0) {
          const startMs = new Date(call.timestamp).getTime();
          const endMs = startMs + call.toolDurationMs;
          while (i < calls.length) {
            const next = calls[i]!;
            if (isSubagentTool(next.toolName)) break;
            const ts = new Date(next.timestamp).getTime();
            if (ts >= startMs && ts <= endMs + 1000) {
              children.push(next);
              i++;
            } else {
              break;
            }
          }
        }
      }

      segments.push({ type: "subagent-group", entry: call, children });
    } else {
      segments.push({ type: "standalone", entry: call, children: [] });
      i++;
    }
  }

  return segments;
}

function SubAgentResult({ result, jobId }: { result: string; jobId: string }) {
  const [open, setOpen] = useState(false);
  const worktreeRoot = useStore((state) => state.jobs[jobId]?.worktreePath);
  return (
    <div className="rounded border border-border/30 bg-muted/10 overflow-hidden mt-1">
      <button
        onClick={() => setOpen(!open)}
        className="w-full flex items-center gap-1.5 px-2.5 py-1 text-left text-[0.6875rem] text-muted-foreground hover:text-foreground hover:bg-muted/30 transition-colors"
      >
        <Network size={10} className="shrink-0 text-violet-400/60" />
        <span className="font-medium uppercase tracking-wide">Sub-agent Result</span>
        <ChevronDown
          size={9}
          className={cn("ml-auto shrink-0", open && "rotate-180")}
        />
      </button>
      {open && (
        <div className="px-2.5 pb-2 pt-1 border-t border-border/20 text-xs">
          <SyntaxBlock content={hideAbsolutePaths(result, worktreeRoot)} maxLength={600} />
        </div>
      )}
    </div>
  );
}

export function SubAgentSection({
  entry,
  childCalls,
  isActive,
}: {
  entry: TranscriptEntry;
  childCalls: TranscriptEntry[];
  isActive: boolean;
}) {
  const [collapsed, setCollapsed] = useState(false);
  const isRunning = isRunningTool(entry);
  const failed = isFailedTool(entry);

  const args = parseArgs(entry.arguments);
  const rawLabel = entry.toolDisplayFull
    ?? entry.toolDisplay
    ?? (typeof args.description === "string" ? args.description : null)
    ?? (typeof args.prompt === "string" ? args.prompt : null)
    ?? (typeof args.query === "string" ? args.query : null)
    ?? (typeof args.skill === "string" ? args.skill : null)
    ?? "";
  const worktreeRoot = useStore((state) => state.jobs[entry.jobId]?.worktreePath);
  const description = hideAbsolutePaths(rawLabel, worktreeRoot).replace(/^(?:Task|Subagent|Search agent|Skill):\s*/i, "").trim()
    || "Launching Subagent";
  const label = `Task: ${description}`;

  const iconColor = failed ? "text-red-400"
    : isRunning || isActive ? "text-violet-400"
    : "text-violet-400/70";
  const hasContent = childCalls.length > 0 || (!isRunning && entry.result);

  return (
    <div className="relative pl-4 sm:pl-5">
      <div className="absolute left-0 top-[3px] w-[15px] h-[15px] flex items-center justify-center">
        <Network size={13} className={iconColor} />
        {!failed && entry.pairingStatus !== "unresolved" && (isActive || isRunning) && (
          <span className="absolute -right-0.5 -top-0.5 w-1.5 h-1.5 rounded-full bg-violet-400" />
        )}
      </div>

      <button
        onClick={() => hasContent && setCollapsed(!collapsed)}
        className={cn("w-full text-left group", !hasContent && "cursor-default")}
      >
        <div className="flex items-baseline gap-2 py-0.5 min-w-0">
          <span className={cn(
            "text-xs font-mono truncate min-w-0 flex-1",
            failed ? "text-red-400"
              : isRunning || isActive ? "text-violet-400"
              : "text-foreground/80",
          )}>
            {label}{isRunning ? "\u2026" : ""}
          </span>
          {entry.toolDurationMs != null && (
            <span className="text-[0.6875rem] text-muted-foreground/60 shrink-0">
              {formatDuration(entry.toolDurationMs)}
            </span>
          )}
          {failed && entry.toolIssue && (
            <span className="text-[0.6875rem] text-red-400 truncate max-w-[200px] shrink-0">
              {hideAbsolutePaths(entry.toolIssue, worktreeRoot)}
            </span>
          )}
          {hasContent && (
            <ChevronDown
              size={10}
              className={cn(
                "shrink-0 text-muted-foreground/50",
                !collapsed && "rotate-180",
              )}
            />
          )}
        </div>
      </button>

      {!collapsed && hasContent && (
        <div className="pl-1 sm:pl-1.5 border-l border-violet-500/20 mt-0.5 space-y-0.5">
          {childCalls.map((child, i) =>
            isSubagentTool(child.toolName) ? (
              <SubAgentSection
                key={transcriptReactKey(child, i)}
                entry={child}
                childCalls={[]}
                isActive={isActive && i === childCalls.length - 1}
              />
            ) : (
              <ToolStep
                key={transcriptReactKey(child, i)}
                entry={child}
                isActive={isActive && i === childCalls.length - 1}
              />
            ),
          )}

          {isRunning && childCalls.length === 0 && (
            <div className="text-xs text-violet-400/60 py-0.5 pl-4 sm:pl-5">
              Running\u2026
            </div>
          )}

          {!isRunning && entry.result && (
            <SubAgentResult result={entry.result} jobId={entry.jobId} />
          )}
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// ToolStep — single tool call with expand-to-detail
// ---------------------------------------------------------------------------

export function ToolStep({ entry, isActive }: {
  entry: TranscriptEntry;
  isActive: boolean;
}) {
  const [expanded, setExpanded] = useState(false);
  const failed = isFailedTool(entry);
  const isRunning = isRunningTool(entry);
  const worktreeRoot = useStore((state) => state.jobs[entry.jobId]?.worktreePath);
  const label = hideAbsolutePaths(entry.toolIntent || entry.toolTitle || entry.toolDisplayFull || entry.toolDisplay
    || entry.toolName || entry.content || (failed ? "Tool failed" : "Tool call"), worktreeRoot);
  const icon = resolveToolIcon(entry.toolName);

  return (
    <div className="relative pl-4 sm:pl-5">
      <div className="absolute left-0 top-[3px] w-[15px] h-[15px] flex items-center justify-center">
        <ToolIconGlyph icon={icon} className={cn(
          failed ? "text-red-400"
            : (isActive || isRunning) ? "text-blue-400"
            : "text-muted-foreground/80",
        )} />
        {!failed && entry.pairingStatus !== "unresolved" && (isActive || isRunning) && (
          <span className="absolute -right-0.5 -top-0.5 w-1.5 h-1.5 rounded-full bg-blue-400" />
        )}
      </div>
      <button
        onClick={() => !isRunning && setExpanded(!expanded)}
        className={cn("w-full text-left group", isRunning && "cursor-default")}
      >
        <div className="flex items-baseline gap-2 py-0.5 min-w-0">
          <span className={cn(
            "text-xs font-mono truncate min-w-0 flex-1",
            failed ? "text-red-400"
              : (isActive || isRunning) ? "text-blue-400"
              : "text-foreground/80",
          )}>
            {label}{isRunning ? "…" : ""}
          </span>
          {entry.toolDurationMs != null && (
            <span className="text-[0.6875rem] text-muted-foreground/60 shrink-0">
              {formatDuration(entry.toolDurationMs)}
            </span>
          )}
          {entry.pairingStatus === "unresolved" && (
            <span className="text-[0.6875rem] text-amber-400 shrink-0">
              {entry.kind === "tool.call.started" ? "Outcome unrecorded" : "Start unrecorded"}
            </span>
          )}
          {failed && entry.toolIssue && (
            <span className="text-[0.6875rem] text-red-400 truncate max-w-[200px] shrink-0">
              {hideAbsolutePaths(entry.toolIssue, worktreeRoot)}
            </span>
          )}
        </div>
      </button>
      {expanded && !isRunning && <ToolDetail entry={entry} />}
      {isRunning && (
        <RunningToolIndicator jobId={entry.jobId} startedAt={entry.timestamp} />
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// ToolStepList — vertical list grouped by subagent boundaries
// ---------------------------------------------------------------------------

export function ToolStepList({ calls, isActive }: { calls: TranscriptEntry[]; isActive: boolean }) {
  const visibleCalls = calls.filter((c) => c.toolName !== "report_intent" || isFailedTool(c));
  const segments = groupToolCalls(visibleCalls);
  return (
    <div className="relative sm:ml-1">
      <div className="absolute left-[7px] top-2 bottom-2 w-px border-l border-dotted border-border/60" />
      <div className="space-y-0.5">
        {segments.map((seg, i) => {
          const isLastSeg = i === segments.length - 1;
          if (seg.type === "subagent-group") {
            return (
              <SubAgentSection
                key={transcriptReactKey(seg.entry, i)}
                entry={seg.entry}
                childCalls={seg.children}
                isActive={isActive && isLastSeg}
              />
            );
          }
          return (
            <ToolStep
              key={transcriptReactKey(seg.entry, i)}
              entry={seg.entry}
              isActive={isActive && isLastSeg}
            />
          );
        })}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// extractReportIntent
// ---------------------------------------------------------------------------

export function extractReportIntent(calls: TranscriptEntry[]): string | null {
  const intentCall = calls.find((c) => c.toolName === "report_intent");
  if (!intentCall?.arguments) return null;
  try {
    const args = JSON.parse(intentCall.arguments) as Record<string, unknown>;
    return typeof args.intent === "string" ? args.intent : null;
  } catch {
    return null;
  }
}
