import { parsePolicyAction } from "../lib/policyAction";

function display(value: unknown): string {
  return typeof value === "string" ? value : JSON.stringify(value);
}

/**
 * Renders an approval's proposed action. Policy actions show what the agent
 * wants to do and why it was stopped; the signed record stays one click away
 * for audit. Anything else is shown verbatim.
 */
export function ProposedAction({ text }: { text: string }) {
  const action = parsePolicyAction(text);
  if (!action) {
    return (
      <pre className="max-h-24 overflow-auto whitespace-pre-wrap break-words rounded bg-black/20 px-2 py-1 text-[0.75rem] text-muted-foreground/80">
        {text}
      </pre>
    );
  }
  const { description, ...rest } = action.arguments;
  const shown = action.command ? Object.entries(rest).filter(([key]) => key !== "command") : Object.entries(rest);
  return (
    <div className="space-y-2 text-xs">
      <p className="text-amber-300/90">{action.reasonText}</p>
      {(action.toolName || action.permissionKind) && (
        <p className="flex flex-wrap items-center gap-1.5 text-muted-foreground">
          {action.toolName && <code className="rounded bg-muted/60 px-1 py-0.5 text-foreground/90">{action.toolName}</code>}
          {action.permissionKind && <span className="rounded border border-border px-1 text-[0.6875rem]">{action.permissionKind}</span>}
        </p>
      )}
      {typeof description === "string" && description && <p className="text-foreground/80">{description}</p>}
      {action.command && (
        <pre className="max-h-32 overflow-auto whitespace-pre-wrap break-all rounded bg-black/30 px-2 py-1.5 font-mono text-[0.75rem] text-foreground/90">
          <span className="select-none text-muted-foreground/60">$ </span>{action.command}
        </pre>
      )}
      {shown.length > 0 && (
        <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1 rounded bg-black/20 px-2 py-1.5">
          {shown.map(([key, value]) => (
            <div key={key} className="contents">
              <dt className="text-muted-foreground">{key}</dt>
              <dd className="line-clamp-3 break-all font-mono text-foreground/85" title={display(value)}>{display(value)}</dd>
            </div>
          ))}
        </dl>
      )}
      <details className="group">
        <summary className="cursor-pointer select-none text-muted-foreground/70 hover:text-foreground">Technical details</summary>
        <pre className="mt-1 max-h-60 overflow-auto whitespace-pre-wrap break-all rounded bg-black/20 px-2 py-1.5 font-mono text-[0.6875rem] text-muted-foreground">
          {JSON.stringify(action.raw, null, 2)}
        </pre>
      </details>
    </div>
  );
}
