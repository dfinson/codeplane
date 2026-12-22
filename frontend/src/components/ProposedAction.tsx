import { parsePolicyAction } from "../lib/policyAction";
import { hideAbsolutePaths, hideAbsolutePathsDeep } from "../lib/pathDisplay";
import { useStore, type TranscriptEntry } from "../store";
import { StructuredToolContent, hasStructuredRenderer } from "./ToolRenderers";

function display(value: unknown, root: string | null): string {
  return hideAbsolutePaths(typeof value === "string" ? value : JSON.stringify(value, null, 2), root);
}

/** The tool renderer to reuse for an approval, so it reads like the same call in the job transcript. */
function rendererToolName(toolName: string | null, permissionKind: string | null, args: Record<string, unknown>): string | null {
  if (toolName && hasStructuredRenderer(toolName)) return toolName;
  if (permissionKind === "url" && typeof args.url === "string") return "web_fetch";
  return null;
}

/**
 * Renders an approval's proposed action. Policy actions show what the agent
 * wants to do and why it was stopped; the signed record stays one click away
 * for audit. Anything else is shown verbatim. Absolute paths are shown relative
 * to the job's worktree, or by file name when outside it.
 */
export function ProposedAction({ text, jobId }: { text: string; jobId?: string | null }) {
  const root = useStore((s) => (jobId ? s.jobs[jobId]?.worktreePath ?? null : null));
  const action = parsePolicyAction(text);
  if (!action) {
    return (
      <pre className="max-h-24 overflow-auto whitespace-pre-wrap break-words rounded bg-black/20 px-2 py-1 text-[0.75rem] text-muted-foreground/80">
        {hideAbsolutePaths(text, root)}
      </pre>
    );
  }
  const { description, ...rest } = action.arguments;
  const renderAs = rendererToolName(action.toolName, action.permissionKind, action.arguments);
  const shown = action.command ? Object.entries(rest).filter(([key]) => key !== "command") : Object.entries(rest);
  const preview: TranscriptEntry | null = renderAs
    ? ({
        jobId: jobId ?? "",
        timestamp: "",
        kind: "tool.call.started",
        content: "",
        toolName: renderAs,
        arguments: JSON.stringify({ ...action.arguments, ...(action.command ? { command: action.command } : {}) }),
      } as TranscriptEntry)
    : null;
  return (
    <div className="space-y-2 text-xs">
      <p className="text-amber-300/90">{hideAbsolutePaths(action.reasonText, root)}</p>
      {(action.toolName || action.permissionKind) && (
        <p className="flex flex-wrap items-center gap-1.5 text-muted-foreground">
          {action.toolName && <code className="rounded bg-muted/60 px-1 py-0.5 text-foreground/90">{action.toolName}</code>}
          {action.permissionKind && <span className="rounded border border-border px-1 text-[0.6875rem]">{action.permissionKind}</span>}
        </p>
      )}
      {preview ? (
        <div className="max-h-72 overflow-auto rounded border border-border/40 bg-muted/20">
          <StructuredToolContent entry={preview} pending />
        </div>
      ) : (
        <>
          {typeof description === "string" && description && <p className="text-foreground/80">{hideAbsolutePaths(description, root)}</p>}
          {action.command && (
            <pre className="max-h-32 overflow-auto whitespace-pre-wrap break-all rounded bg-black/30 px-2 py-1.5 font-mono text-[0.75rem] text-foreground/90">
              <span className="select-none text-muted-foreground/60">$ </span>{hideAbsolutePaths(action.command, root)}
            </pre>
          )}
          {shown.length > 0 && (
            <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1 rounded bg-black/20 px-2 py-1.5">
              {shown.map(([key, value]) => (
                <div key={key} className="contents">
                  <dt className="text-muted-foreground">{key}</dt>
                  <dd className="min-w-0 font-mono text-foreground/85">
                    {value !== null && typeof value === "object" ? (
                      <pre className="max-h-32 overflow-auto whitespace-pre-wrap break-all">{display(value, root)}</pre>
                    ) : (
                      <span className="line-clamp-3 break-all">{display(value, root)}</span>
                    )}
                  </dd>
                </div>
              ))}
            </dl>
          )}
        </>
      )}
      <details className="group">
        <summary className="cursor-pointer select-none text-muted-foreground/70 hover:text-foreground">Technical details</summary>
        <pre className="mt-1 max-h-60 overflow-auto whitespace-pre-wrap break-all rounded bg-black/20 px-2 py-1.5 font-mono text-[0.6875rem] text-muted-foreground">
          {JSON.stringify(hideAbsolutePathsDeep(action.raw, root), null, 2)}
        </pre>
      </details>
    </div>
  );
}
