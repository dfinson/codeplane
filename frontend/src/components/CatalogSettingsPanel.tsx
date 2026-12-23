import { useId } from "react";
import { Link } from "react-router-dom";
import { toast } from "sonner";
import { ChevronRight } from "lucide-react";
import { catalogAttention, pendingHooks, useCatalogItems, useCatalogSettings, useUpdateCatalogSettings } from "../hooks/useCatalog";
import { CatalogHookApprovals } from "./CatalogHookApprovals";
import { Label } from "./ui/label";
import { Spinner } from "./ui/spinner";
import { Switch } from "./ui/switch";

/**
 * Catalog card in Settings: the allowlist switch and every plugin hook still
 * waiting for a decision, so hook approvals are never buried in one item.
 */
export function CatalogSettingsPanel() {
  const id = useId();
  const settings = useCatalogSettings();
  const update = useUpdateCatalogSettings();
  const items = useCatalogItems();
  const attention = catalogAttention(items.data);
  const needsReview = attention.filter((item) => item.trust === "unapproved" || item.trust === "changed").length;
  const withHooks = attention.filter((item) => pendingHooks(item).length > 0);

  return (
    <section className="rounded-lg border border-border bg-card p-5 space-y-4" aria-labelledby={`${id}-title`}>
      <div className="flex items-center justify-between gap-2">
        <h3 id={`${id}-title`} className="text-sm font-semibold">Catalog</h3>
        <Link to="/settings/catalog" className="inline-flex min-h-[44px] items-center gap-1 text-xs text-muted-foreground hover:text-foreground sm:min-h-0">
          Open catalog<ChevronRight size={14} aria-hidden="true" />
        </Link>
      </div>
      <p className="text-xs text-muted-foreground">
        Skills, agents, plugins and MCP servers from vendor marketplaces and libraries.
        {needsReview > 0 && <> <span className="text-yellow-400">{needsReview} item{needsReview === 1 ? "" : "s"} need{needsReview === 1 ? "s" : ""} review.</span></>}
      </p>

      <div className="flex min-h-[44px] items-start gap-3">
        <Switch
          id={`${id}-allowlist`}
          checked={settings.data?.enforceAllowlist ?? false}
          disabled={!settings.data || update.isPending}
          onCheckedChange={async (next) => {
            try {
              await update.mutateAsync(next);
            } catch (err) {
              toast.error(`Couldn't change the allowlist setting: ${err instanceof Error ? err.message : "Request failed"}`);
            }
          }}
        />
        <div className="space-y-0.5">
          <Label htmlFor={`${id}-allowlist`}>Only allow sources on the allowlist</Label>
          <p className="text-xs text-muted-foreground">Off by default. When on, items from sources not on the allowlist can't be approved or used.</p>
        </div>
      </div>

      <div className="space-y-3">
        <h4 className="text-sm font-medium">Plugin hooks waiting for your decision</h4>
        <p className="text-xs text-muted-foreground">
          A hook runs a command on this machine when the agent does something, such as before it uses a tool. Read what each one runs and decide.
          Hooks you deny or leave undecided are left out, and the rest of the plugin still works.
        </p>
        {items.isLoading && <Spinner />}
        {items.data && withHooks.length === 0 && <p className="text-xs text-muted-foreground">Nothing waiting.</p>}
        {withHooks.map((item) => (
          <div key={item.id} className="space-y-2 rounded-md border border-border/60 p-3">
            <p className="text-sm"><span className="font-medium">{item.name}</span> <span className="text-xs text-muted-foreground">from {item.sourceName}</span></p>
            <CatalogHookApprovals item={item} hooks={pendingHooks(item)} />
          </div>
        ))}
      </div>
    </section>
  );
}
