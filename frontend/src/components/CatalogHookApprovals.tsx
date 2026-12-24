import { toast } from "sonner";
import { Check, Terminal, X } from "lucide-react";
import type { CatalogHook, CatalogItem } from "../api/types";
import { useDecideCatalogHook } from "../hooks/useCatalog";
import { Badge } from "./ui/badge";
import { Button } from "./ui/button";

const DECISION_LABEL: Record<CatalogHook["decision"], string> = {
  pending: "Needs your decision",
  approved: "Allowed",
  denied: "Denied",
};

const DECISION_VARIANT = { pending: "yellow", approved: "green", denied: "red" } as const;

function whenText(hook: CatalogHook): string {
  return hook.matcher ? `On ${hook.event}, for tools matching ${hook.matcher}` : `On ${hook.event}, every time`;
}

/**
 * One decision per hook. Each row says, in plain words, when the hook runs,
 * the exact command it runs and what that lets it do, so allowing a hook is a
 * decision about that command and nothing else. Approving the plugin does not
 * approve its hooks: a hook only reaches sessions once it is allowed here.
 */
export function CatalogHookApprovals({ item, hooks = item.hooks }: { item: CatalogItem; hooks?: CatalogHook[] }) {
  const decide = useDecideCatalogHook();
  const ready = Boolean(item.contentSha);

  if (hooks.length === 0) return <p className="text-sm text-muted-foreground">This item has no hooks.</p>;

  const submit = async (hook: CatalogHook, allow: boolean) => {
    if (!item.contentSha) return;
    try {
      // Send the content the user is looking at, so a decision never applies to content they did not review.
      await decide.mutateAsync({ itemId: item.id, hookKey: hook.key, allow, contentSha: item.contentSha });
      toast.success(`${allow ? "Allowed" : "Denied"} the ${hook.event} hook in ${item.name}`);
    } catch (err) {
      toast.error(`Couldn't save the decision: ${err instanceof Error ? err.message : String(err)}`);
    }
  };

  return (
    <ul className="space-y-3" aria-label={`Hooks in ${item.name}`}>
      {hooks.map((hook) => {
        const busy = decide.isPending && decide.variables?.hookKey === hook.key && decide.variables?.itemId === item.id;
        const changed = hook.decision === "pending" && hook.previousDecision && hook.previousDecision !== "pending";
        return (
          <li key={hook.key} className="space-y-2 rounded-md border border-border p-3" data-testid={`hook-${hook.key}`}>
            <div className="flex flex-wrap items-start gap-2">
              <p className="min-w-0 flex-1 text-sm font-medium">{hook.impact}</p>
              <Badge variant={DECISION_VARIANT[hook.decision]}>{DECISION_LABEL[hook.decision]}</Badge>
            </div>
            <p className="text-xs text-muted-foreground">{whenText(hook)}</p>
            <div className="space-y-1">
              <p className="flex items-center gap-1 text-xs text-muted-foreground"><Terminal size={12} aria-hidden="true" />Command it runs on this machine, with your user account's access</p>
              <pre className="max-h-40 overflow-auto whitespace-pre-wrap break-all rounded bg-muted px-2 py-1.5 font-mono text-xs">{hook.command || "(no command)"}</pre>
            </div>
            {changed && (
              <p className="text-xs text-amber-400">
                You {hook.previousDecision === "approved" ? "allowed" : "denied"} an earlier version of this plugin's content. It changed since, so this hook needs a new decision.
              </p>
            )}
            {!ready && <p className="text-xs text-muted-foreground">Install the item to decide on its hooks.</p>}
            <div className="flex flex-wrap gap-2">
              <Button size="sm" variant={hook.decision === "approved" ? "default" : "outline"} className="min-h-[44px] sm:min-h-0"
                aria-pressed={hook.decision === "approved"} disabled={!ready || busy} loading={busy && decide.variables?.allow}
                onClick={() => void submit(hook, true)}>
                <Check size={14} />Allow this hook
              </Button>
              <Button size="sm" variant={hook.decision === "denied" ? "destructive" : "outline"} className="min-h-[44px] sm:min-h-0"
                aria-pressed={hook.decision === "denied"} disabled={!ready || busy} loading={busy && !decide.variables?.allow}
                onClick={() => void submit(hook, false)}>
                <X size={14} />Deny
              </Button>
            </div>
          </li>
        );
      })}
    </ul>
  );
}
