import { useId, useMemo, useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { toast } from "sonner";
import { ArrowLeft, Package, Plus, RefreshCw, ShieldAlert, ShieldCheck, Trash2 } from "lucide-react";
import type { CatalogItem, CatalogItemKind, CatalogSource, CatalogSourceKind } from "../api/types";
import {
  pendingHooks,
  useApproveCatalogItem,
  useAvailableMarketplaces,
  useCatalogItem,
  useCatalogItems,
  useCatalogSettings,
  useCatalogSources,
  useCreateCatalogSource,
  useDeleteCatalogSource,
  useInstallCatalogItem,
  useProjectCatalog,
  useSetProjectCatalogItem,
  useSyncCatalogSource,
  useUpdateCatalogSource,
} from "../hooks/useCatalog";
import { useProjects } from "../hooks/useProjects";
import { CatalogHookApprovals } from "./CatalogHookApprovals";
import { Badge } from "./ui/badge";
import { Button } from "./ui/button";
import { ConfirmDialog } from "./ui/confirm-dialog";
import { Input } from "./ui/input";
import { Label } from "./ui/label";
import { selectClassName } from "./ui/select";
import { Spinner } from "./ui/spinner";
import { Switch } from "./ui/switch";
import { cn } from "../lib/utils";

function errorMessage(err: unknown): string {
  return err instanceof Error && err.message ? err.message : "Request failed";
}

const SOURCE_KIND_LABEL: Record<CatalogSourceKind, string> = {
  copilot_marketplace: "Copilot marketplace",
  claude_marketplace: "Claude marketplace",
  git_library: "Git library",
  local: "Local folder",
};

const ITEM_KIND_LABEL: Record<CatalogItemKind, string> = {
  plugin: "Plugin",
  skill: "Skill",
  agent: "Agent",
  mcp_server: "MCP server",
};

const TRUST = {
  approved: { label: "Approved", variant: "green" },
  unapproved: { label: "Needs review", variant: "yellow" },
  changed: { label: "Changed since approval", variant: "red" },
  unavailable: { label: "Not installed", variant: "gray" },
} as const;

export function CatalogTrustBadge({ item }: { item: CatalogItem }) {
  const trust = TRUST[item.trust];
  return <Badge variant={trust.variant}>{trust.label}</Badge>;
}

/**
 * Sources of agent content (vendor marketplaces, git libraries, local folders),
 * the items they offer, and the review that lets sessions use them. Install
 * runs through the vendor CLI. Approval is tied to the exact content reviewed,
 * and each plugin hook gets its own decision.
 */
export function CatalogScreen() {
  const sources = useCatalogSources();
  const items = useCatalogItems();
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [sourceFilter, setSourceFilter] = useState("");
  const [kindFilter, setKindFilter] = useState<CatalogItemKind | "">("");

  const visible = useMemo(
    () => (items.data ?? []).filter((item) => (!sourceFilter || item.sourceId === sourceFilter) && (!kindFilter || item.kind === kindFilter)),
    [items.data, sourceFilter, kindFilter],
  );
  const selected = items.data?.find((item) => item.id === selectedId) ?? null;

  return (
    <div className="max-w-5xl space-y-6">
      <div className="flex flex-wrap items-center gap-2">
        <Link to="/settings" className="inline-flex min-h-[44px] min-w-[44px] items-center justify-center text-muted-foreground hover:text-foreground sm:min-h-0 sm:min-w-0" aria-label="Back to settings"><ArrowLeft size={16} /></Link>
        <h1 className="flex-1 text-xl font-semibold">Catalog</h1>
      </div>
      <p className="text-sm text-muted-foreground">
        Skills, agents, plugins and MCP servers from vendor marketplaces and libraries. Sessions only get items you approved,
        that a <Link to="/settings/profiles" className="underline underline-offset-2">profile</Link> names, and that the project has not turned off.
      </p>

      <SourcesSection sources={sources.data} loading={sources.isLoading} error={sources.error} />

      <section className="space-y-3" aria-labelledby="catalog-items-heading">
        <div className="flex flex-wrap items-center gap-2">
          <h2 id="catalog-items-heading" className="flex-1 text-sm font-semibold">Items</h2>
          <select aria-label="Filter by source" className={cn(selectClassName, "min-h-[44px] sm:min-h-0")} value={sourceFilter} onChange={(e) => setSourceFilter(e.target.value)}>
            <option value="">All sources</option>
            {(sources.data ?? []).map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
          </select>
          <select aria-label="Filter by kind" className={cn(selectClassName, "min-h-[44px] sm:min-h-0")} value={kindFilter} onChange={(e) => setKindFilter(e.target.value as CatalogItemKind | "")}>
            <option value="">All kinds</option>
            {(Object.keys(ITEM_KIND_LABEL) as CatalogItemKind[]).map((k) => <option key={k} value={k}>{ITEM_KIND_LABEL[k]}</option>)}
          </select>
        </div>
        {items.isLoading && <div className="flex justify-center py-6"><Spinner /></div>}
        {items.error && <p role="alert" className="text-sm text-destructive">Items read failed: {errorMessage(items.error)}</p>}
        {items.data && visible.length === 0 && (
          <p className="text-sm text-muted-foreground">{items.data.length === 0 ? "Add a source to see what it offers." : "No items match these filters."}</p>
        )}
        {visible.length > 0 && (
          <div className="grid gap-4 md:grid-cols-[18rem_1fr]">
            <ul className="space-y-1" aria-label="Catalog items">
              {visible.map((item) => {
                const pending = pendingHooks(item).length;
                return (
                  <li key={item.id}>
                    <button
                      type="button"
                      onClick={() => setSelectedId(item.id)}
                      aria-current={selected?.id === item.id ? "true" : undefined}
                      className={cn("flex w-full min-h-[44px] flex-col items-start gap-1 rounded-md px-3 py-2 text-left text-sm hover:bg-accent", selected?.id === item.id && "bg-accent")}
                    >
                      <span className="flex w-full items-center gap-2">
                        <Package size={14} className="shrink-0 text-sky-400" aria-hidden="true" />
                        <span className="flex-1 truncate font-medium">{item.name}</span>
                        <span className="text-xs text-muted-foreground">{ITEM_KIND_LABEL[item.kind]}</span>
                      </span>
                      <span className="flex flex-wrap gap-1">
                        <CatalogTrustBadge item={item} />
                        {pending > 0 && <Badge variant="yellow">{pending} hook{pending === 1 ? "" : "s"} to decide</Badge>}
                      </span>
                    </button>
                  </li>
                );
              })}
            </ul>
            {selected ? <ItemDetail key={selected.id} item={selected} /> : <p className="text-sm text-muted-foreground">Select an item to review it.</p>}
          </div>
        )}
      </section>
    </div>
  );
}

function SourcesSection({ sources, loading, error }: { sources: CatalogSource[] | undefined; loading: boolean; error: unknown }) {
  const [adding, setAdding] = useState(false);
  return (
    <section className="space-y-3 rounded-lg border border-border bg-card p-5" aria-labelledby="catalog-sources-heading">
      <div className="flex flex-wrap items-center gap-2">
        <h2 id="catalog-sources-heading" className="flex-1 text-sm font-semibold">Sources</h2>
        {!adding && <Button size="sm" onClick={() => setAdding(true)}><Plus size={14} />Add source</Button>}
      </div>
      {adding && <AddSourceForm onDone={() => setAdding(false)} />}
      {loading && <div className="flex justify-center py-4"><Spinner /></div>}
      {Boolean(error) && <p role="alert" className="text-sm text-destructive">Sources read failed: {errorMessage(error)}</p>}
      {sources && sources.length === 0 && !adding && <p className="text-sm text-muted-foreground">No sources yet.</p>}
      {sources && sources.length > 0 && (
        <ul className="divide-y divide-border">
          {sources.map((source) => <SourceRow key={source.id} source={source} />)}
        </ul>
      )}
    </section>
  );
}

function AddSourceForm({ onDone }: { onDone: () => void }) {
  const id = useId();
  const [kind, setKind] = useState<CatalogSourceKind>("copilot_marketplace");
  const [name, setName] = useState("");
  const [url, setUrl] = useState("");
  const [ref, setRef] = useState("");
  const [localPath, setLocalPath] = useState("");
  const [allowlisted, setAllowlisted] = useState(false);
  const create = useCreateCatalogSource();
  const isMarketplace = kind === "copilot_marketplace" || kind === "claude_marketplace";
  const known = useAvailableMarketplaces(isMarketplace ? kind : null);
  const untracked = (known.data ?? []).filter((m) => !m.tracked);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    try {
      const created = await create.mutateAsync({
        kind,
        name: name.trim() || null,
        url: kind === "local" ? null : url.trim() || null,
        ref: kind === "git_library" ? ref.trim() || null : null,
        localPath: kind === "local" ? localPath.trim() || null : null,
        allowlisted,
      });
      toast.success(`Added ${created.name}`);
      onDone();
    } catch (err) {
      toast.error(`Couldn't add the source: ${errorMessage(err)}`);
    }
  };

  return (
    <form onSubmit={(e) => void submit(e)} className="space-y-3 rounded-md border border-border p-3" aria-label="Add source">
      <div className="space-y-1">
        <Label htmlFor={`${id}-kind`}>Kind</Label>
        <select id={`${id}-kind`} className={cn(selectClassName, "w-full min-h-[44px] sm:min-h-0")} value={kind}
          onChange={(e) => { setKind(e.target.value as CatalogSourceKind); setName(""); setUrl(""); }}>
          {(Object.keys(SOURCE_KIND_LABEL) as CatalogSourceKind[]).map((k) => <option key={k} value={k}>{SOURCE_KIND_LABEL[k]}</option>)}
        </select>
      </div>
      {isMarketplace && (
        <>
          <div className="space-y-1">
            <Label htmlFor={`${id}-known`}>Marketplace the {kind === "copilot_marketplace" ? "Copilot" : "Claude"} CLI already knows</Label>
            <select id={`${id}-known`} className={cn(selectClassName, "w-full min-h-[44px] sm:min-h-0")} value={name}
              onChange={(e) => { setName(e.target.value); if (e.target.value) setUrl(""); }} disabled={known.isLoading}>
              <option value="">{known.isLoading ? "Loading..." : untracked.length ? "Choose one, or add a new one below" : "None to add"}</option>
              {untracked.map((m) => <option key={m.name} value={m.name}>{m.name}{m.source ? ` (${m.source})` : ""}</option>)}
            </select>
            {known.error && <p className="text-xs text-destructive">{errorMessage(known.error)}</p>}
          </div>
          <div className="space-y-1">
            <Label htmlFor={`${id}-url`}>Or add a marketplace by repository or URL</Label>
            <Input id={`${id}-url`} placeholder="owner/repo or https://..." value={url} onChange={(e) => { setUrl(e.target.value); if (e.target.value) setName(""); }} />
          </div>
        </>
      )}
      {kind === "git_library" && (
        <>
          <div className="space-y-1">
            <Label htmlFor={`${id}-url`}>Repository URL</Label>
            <Input id={`${id}-url`} placeholder="https://github.com/owner/repo" value={url} onChange={(e) => setUrl(e.target.value)} required />
          </div>
          <div className="space-y-1">
            <Label htmlFor={`${id}-ref`}>Branch, tag or commit (optional)</Label>
            <Input id={`${id}-ref`} placeholder="main" value={ref} onChange={(e) => setRef(e.target.value)} />
          </div>
        </>
      )}
      {kind === "local" && (
        <div className="space-y-1">
          <Label htmlFor={`${id}-path`}>Folder path on this machine</Label>
          <Input id={`${id}-path`} value={localPath} onChange={(e) => setLocalPath(e.target.value)} required />
        </div>
      )}
      {!isMarketplace && (
        <div className="space-y-1">
          <Label htmlFor={`${id}-name`}>Name (optional)</Label>
          <Input id={`${id}-name`} value={name} onChange={(e) => setName(e.target.value)} />
        </div>
      )}
      <div className="flex min-h-[44px] items-center gap-2 sm:min-h-0">
        <Switch id={`${id}-allow`} checked={allowlisted} onCheckedChange={setAllowlisted} />
        <Label htmlFor={`${id}-allow`}>On the allowlist</Label>
      </div>
      <div className="flex flex-wrap gap-2">
        <Button type="submit" size="sm" loading={create.isPending} disabled={create.isPending || (isMarketplace && !name && !url.trim())}>Add</Button>
        <Button type="button" size="sm" variant="outline" onClick={onDone}>Cancel</Button>
      </div>
    </form>
  );
}

function SourceRow({ source }: { source: CatalogSource }) {
  const id = useId();
  const sync = useSyncCatalogSource();
  const update = useUpdateCatalogSource();
  const remove = useDeleteCatalogSource();
  const [confirming, setConfirming] = useState(false);
  const settings = useCatalogSettings();
  const blocked = settings.data?.enforceAllowlist && !source.allowlisted;

  const run = async (action: Promise<unknown>, failure: string) => {
    try {
      await action;
    } catch (err) {
      toast.error(`${failure}: ${errorMessage(err)}`);
    }
  };

  return (
    <li className="space-y-2 py-3">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-medium">{source.name}</span>
        <Badge variant="secondary">{SOURCE_KIND_LABEL[source.kind]}</Badge>
        {source.status === "error" ? <Badge variant="red">Sync failed</Badge> : source.status === "ready" ? <Badge variant="gray">Synced</Badge> : <Badge variant="gray">Not synced yet</Badge>}
        {blocked && <Badge variant="yellow">Not on the allowlist</Badge>}
      </div>
      <p className="break-all text-xs text-muted-foreground">
        {source.url ?? source.localPath}
        {source.resolvedRef && <> at <code>{source.resolvedRef.slice(0, 12)}</code></>}
        {source.pinnedRef && <> (pinned to {source.pinnedRef})</>}
      </p>
      {source.lastError && <p className="whitespace-pre-wrap text-xs text-destructive">{source.lastError}</p>}
      <div className="flex flex-wrap items-center gap-2">
        <Button size="sm" variant="outline" loading={sync.isPending} onClick={() => void run(sync.mutateAsync(source.id), "Sync failed")}>
          <RefreshCw size={14} />Sync
        </Button>
        <Button size="sm" variant="outline" onClick={() => setConfirming(true)}><Trash2 size={14} />Remove</Button>
        <span className="flex min-h-[44px] items-center gap-2 sm:min-h-0">
          <Switch id={`${id}-allow`} checked={source.allowlisted} disabled={update.isPending}
            onCheckedChange={(allowlisted) => void run(update.mutateAsync({ id: source.id, body: { allowlisted } }), "Couldn't update the allowlist")} />
          <Label htmlFor={`${id}-allow`}>On the allowlist</Label>
        </span>
      </div>
      <ConfirmDialog
        open={confirming}
        onClose={() => setConfirming(false)}
        onConfirm={async () => {
          await remove.mutateAsync(source.id);
          setConfirming(false);
          toast.success(`Removed ${source.name}`);
        }}
        title={`Remove ${source.name}?`}
        description="Its items, approvals and hook decisions are removed. Profiles that name its items stop starting until you change them."
        confirmLabel="Remove source"
      />
    </li>
  );
}

function ItemDetail({ item }: { item: CatalogItem }) {
  const install = useInstallCatalogItem();
  const approve = useApproveCatalogItem();
  const marketplace = item.sourceKind === "copilot_marketplace" || item.sourceKind === "claude_marketplace";
  const { skills = [], agents = [], mcpServers = {} } = item.capabilities;
  const mcpNames = Object.keys(mcpServers);
  const detail = useCatalogItem(item.id, item.trust === "changed");
  const diff = detail.data?.diff ?? item.diff;
  // A changed item is approved only against the content its loaded diff describes.
  const reviewedSha = item.trust === "changed" ? detail.data?.contentSha ?? null : item.contentSha ?? null;
  const reviewReady = item.trust !== "changed" || (detail.isSuccess && reviewedSha === item.contentSha);

  const run = async (action: Promise<unknown>, success: string, failure: string) => {
    try {
      await action;
      toast.success(success);
    } catch (err) {
      toast.error(`${failure}: ${errorMessage(err)}`);
    }
  };

  return (
    <article className="space-y-4 rounded-lg border border-border bg-card p-4" aria-label={item.name}>
      <header className="space-y-1">
        <div className="flex flex-wrap items-center gap-2">
          <h3 className="flex-1 text-base font-semibold">{item.name}</h3>
          <CatalogTrustBadge item={item} />
        </div>
        <p className="text-xs text-muted-foreground">
          {ITEM_KIND_LABEL[item.kind]} from {item.sourceName}
          {item.version && <> . version {item.version}</>}
          {item.sdks.length > 0 && <> . runs on {item.sdks.join(", ")}</>}
        </p>
        {item.description && <p className="text-sm">{item.description}</p>}
      </header>

      {(skills.length > 0 || agents.length > 0 || mcpNames.length > 0) && (
        <dl className="grid gap-2 text-sm sm:grid-cols-3">
          {skills.length > 0 && <div><dt className="text-xs text-muted-foreground">Skills</dt><dd>{skills.join(", ")}</dd></div>}
          {agents.length > 0 && <div><dt className="text-xs text-muted-foreground">Agents</dt><dd>{agents.join(", ")}</dd></div>}
          {mcpNames.length > 0 && (
            <div><dt className="text-xs text-muted-foreground">MCP servers</dt>
              <dd>{mcpNames.map((n) => <span key={n} className="block break-all" title={mcpServers[n]}>{n}</span>)}</dd>
            </div>
          )}
        </dl>
      )}

      <div className="flex flex-wrap gap-2">
        {marketplace && (
          <Button size="sm" variant={item.installed ? "outline" : "default"} loading={install.isPending}
            onClick={() => void run(install.mutateAsync({ id: item.id, install: !item.installed }),
              item.installed ? `Uninstalled ${item.name}` : `Installed ${item.name}`,
              item.installed ? "Uninstall failed" : "Install failed")}>
            {item.installed ? "Uninstall" : "Install"}
          </Button>
        )}
        {item.contentSha && item.trust !== "approved" && (
          <Button size="sm" loading={approve.isPending} disabled={!reviewReady || !reviewedSha}
            onClick={() => void run(approve.mutateAsync({ id: item.id, contentSha: reviewedSha }), `Approved ${item.name}`, "Approval failed")}>
            <ShieldCheck size={14} />Approve this version
          </Button>
        )}
        {item.approvedSha && (
          <Button size="sm" variant="outline" loading={approve.isPending}
            onClick={() => void run(approve.mutateAsync({ id: item.id, contentSha: null }), `Revoked ${item.name}`, "Revoke failed")}>
            Revoke approval
          </Button>
        )}
      </div>

      {item.contentSha && (
        <p className="text-xs text-muted-foreground">
          Approving covers exactly this content (<code>{item.contentSha.slice(0, 12)}</code>). If an update changes any file, sessions stop using it until you review it again.
        </p>
      )}

      {item.trust === "changed" && diff && (
        <section className="space-y-1 rounded-md border border-red-500/40 p-3" aria-label="Changes since approval">
          <p className="flex items-center gap-1 text-sm font-medium"><ShieldAlert size={14} className="text-red-400" aria-hidden="true" />Changed since you approved it</p>
          {([["added", "Added"], ["changed", "Changed"], ["removed", "Removed"]] as const).map(([k, label]) => (diff[k] ?? []).length > 0 && (
            <p key={k} className="break-all text-xs"><span className="text-muted-foreground">{label}:</span> {(diff[k] ?? []).join(", ")}</p>
          ))}
        </section>
      )}

      {item.hooks.length > 0 && (
        <section className="space-y-2" aria-label="Hooks">
          <h4 className="text-sm font-semibold">Hooks</h4>
          <p className="text-xs text-muted-foreground">
            Hooks run commands on this machine when the agent does certain things. Each one needs its own decision. Hooks you have not allowed are left out when the plugin runs.
          </p>
          <CatalogHookApprovals item={item} />
        </section>
      )}

      <ProjectEnablement item={item} />

      {item.files.length > 0 && (
        <details className="text-xs">
          <summary className="min-h-[44px] cursor-pointer py-2 sm:min-h-0">Files ({item.files.length})</summary>
          <ul className="max-h-48 overflow-auto font-mono">{item.files.map((f) => <li key={f} className="break-all">{f}</li>)}</ul>
        </details>
      )}
      {item.installLog && (
        <details className="text-xs">
          <summary className="min-h-[44px] cursor-pointer py-2 sm:min-h-0">Install log</summary>
          <pre className="max-h-48 overflow-auto whitespace-pre-wrap break-all rounded bg-muted p-2 font-mono">{item.installLog}</pre>
        </details>
      )}
    </article>
  );
}

function ProjectEnablement({ item }: { item: CatalogItem }) {
  const id = useId();
  const projects = useProjects();
  const [projectId, setProjectId] = useState("");
  const enablement = useProjectCatalog(projectId || null);
  const setEnabled = useSetProjectCatalogItem();
  const enabled = enablement.data?.find((row) => row.itemId === item.id)?.enabled ?? true;

  if (!projects.data?.length) return null;
  return (
    <section className="space-y-2" aria-label="Projects">
      <h4 className="text-sm font-semibold">Projects</h4>
      <p className="text-xs text-muted-foreground">Items are on for every project by default. Turn one off where it should not run.</p>
      <div className="flex flex-wrap items-center gap-3">
        <select aria-label="Project" className={cn(selectClassName, "min-h-[44px] sm:min-h-0")} value={projectId} onChange={(e) => setProjectId(e.target.value)}>
          <option value="">Choose a project</option>
          {projects.data.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
        </select>
        {projectId && (
          <span className="flex min-h-[44px] items-center gap-2 sm:min-h-0">
            <Switch id={`${id}-enabled`} checked={enabled} disabled={enablement.isLoading || setEnabled.isPending}
              onCheckedChange={async (next) => {
                try {
                  await setEnabled.mutateAsync({ projectId, itemId: item.id, enabled: next });
                } catch (err) {
                  toast.error(`Couldn't update the project: ${errorMessage(err)}`);
                }
              }} />
            <Label htmlFor={`${id}-enabled`}>{enabled ? "On in this project" : "Off in this project"}</Label>
          </span>
        )}
      </div>
    </section>
  );
}
