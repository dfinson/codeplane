import { useEffect, useId, useMemo, useState, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { toast } from "sonner";
import { ArrowLeft, ChevronRight, Copy, Crown, Info, Layers, Lock, Plus, Trash2 } from "lucide-react";
import {
  useCreateExecutionProfile,
  useDeleteExecutionProfile,
  useExecutionProfiles,
  useUpdateExecutionProfile,
} from "../hooks/useExecutionProfiles";
import { fetchModels, fetchSDKs } from "../api/client";
import type { CatalogItem, CatalogItemKind, CatalogRef, CreateExecutionProfileRequest, ExecutionProfile } from "../api/types";
import { useCatalogItems } from "../hooks/useCatalog";
import { Badge } from "./ui/badge";
import { Button } from "./ui/button";
import { ConfirmDialog } from "./ui/confirm-dialog";
import { Input } from "./ui/input";
import { Label } from "./ui/label";
import { selectClassName } from "./ui/select";
import { Spinner } from "./ui/spinner";
import { Switch } from "./ui/switch";
import { Textarea } from "./ui/textarea";
import { Tooltip } from "./ui/tooltip";
import { cn } from "../lib/utils";

type ProfileSpec = Omit<CreateExecutionProfileRequest, "name">;
type Capability = NonNullable<ProfileSpec["capabilities"]>[number];
type Preset = NonNullable<ProfileSpec["preset"]>;

interface Draft {
  name: string;
  description: string;
  role: ProfileSpec["role"];
  agent: string;
  sdk: string;
  model: string;
  workspaceMode: ProfileSpec["workspaceMode"];
  capabilities: Capability[] | null;
  preset: Preset | null;
  planReview: boolean;
  verify: boolean | null;
  selfReview: boolean | null;
  maxTurns: number | null;
  outcome: string;
  recovery: ProfileSpec["recovery"];
  skills: CatalogRef[];
  plugins: CatalogRef[];
  mcpServers: CatalogRef[];
  agents: CatalogRef[];
}

const AGENT_PATTERN = /^[A-Za-z0-9][A-Za-z0-9._-]*$/;
const TEXT_LIMIT = 2000;
const NAME_LIMIT = 80;
const DEFAULT_MAX_TURNS = 2;

const CAPABILITIES: { value: Capability; label: string; help: string }[] = [
  { value: "read", label: "Read files", help: "Open and search files in the workspace." },
  { value: "write", label: "Edit files", help: "Create, change and delete files in the workspace." },
  { value: "shell", label: "Run commands", help: "Run terminal commands such as builds and tests." },
  { value: "delegate", label: "Start other agents", help: "Hand work to sub-agents or other sessions." },
  { value: "external_access", label: "Reach outside the workspace", help: "Use files outside the workspace or the network." },
];

const PRESETS: { value: Preset; label: string; help: string }[] = [
  { value: "autonomous", label: "Autonomous", help: "Network actions need approval. Everything else runs." },
  { value: "supervised", label: "Supervised", help: "Network and irreversible actions need approval. Reversible local-only actions run." },
  { value: "locked", label: "Locked", help: "Reversible local-only actions run with a rollback snapshot. Everything else needs approval." },
];

const ROLE_LABEL: Record<Draft["role"], string> = {
  worker: "Session",
  coordinator: "Project coordinator (one per project)",
};

const WORKSPACE_LABEL: Record<Draft["workspaceMode"], string> = {
  worktree: "Own git worktree",
  none: "No workspace",
};

const RECOVERY_LABEL: Record<Draft["recovery"], string> = {
  resume: "Resume automatically",
  manual: "Resume by hand",
};

function toDraft(profile: ExecutionProfile): Draft {
  return {
    name: profile.name ?? "",
    description: profile.description ?? "",
    role: profile.role ?? "worker",
    agent: profile.agent ?? "",
    sdk: profile.sdk ?? "",
    model: profile.model ?? "",
    workspaceMode: profile.workspaceMode ?? "worktree",
    capabilities: profile.capabilities ?? null,
    preset: profile.preset ?? null,
    planReview: profile.planReview ?? false,
    verify: profile.verify ?? null,
    selfReview: profile.selfReview ?? null,
    maxTurns: profile.maxTurns ?? null,
    outcome: profile.outcome ?? "",
    recovery: profile.recovery ?? "resume",
    skills: profile.skills ?? [],
    plugins: profile.plugins ?? [],
    mcpServers: profile.mcpServers ?? [],
    agents: profile.agents ?? [],
  };
}

function toSpec(draft: Draft): ProfileSpec {
  return {
    description: draft.description.trim(),
    role: draft.role,
    agent: draft.agent.trim() || null,
    sdk: draft.sdk || null,
    model: draft.model.trim() || null,
    workspaceMode: draft.workspaceMode,
    capabilities: draft.capabilities,
    preset: draft.preset,
    planReview: draft.planReview,
    verify: draft.verify,
    selfReview: draft.selfReview,
    maxTurns: draft.maxTurns,
    outcome: draft.outcome.trim(),
    recovery: draft.recovery,
    skills: draft.skills,
    plugins: draft.plugins,
    mcpServers: draft.mcpServers,
    agents: draft.agents,
  };
}

function uniqueName(base: string, profiles: ExecutionProfile[]): string {
  const taken = new Set(profiles.map((p) => p.name.toLowerCase()));
  if (!taken.has(base.toLowerCase())) return base;
  for (let n = 2; ; n++) {
    const candidate = `${base} ${n}`;
    if (!taken.has(candidate.toLowerCase())) return candidate;
  }
}

function errorMessage(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

function triState(value: boolean | null): string {
  return value === null ? "Default" : value ? "On" : "Off";
}

/**
 * Execution profiles: what a session may use and must satisfy, never the order
 * it reasons in. Step sequences live in Workflows.
 */
export function ProfilesScreen() {
  const { data: profiles, isLoading, error, refetch } = useExecutionProfiles();
  const createProfile = useCreateExecutionProfile();
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [dirty, setDirty] = useState(false);
  const [pendingId, setPendingId] = useState<string | null>(null);
  const selected = profiles?.find((p) => p.id === selectedId) ?? profiles?.[0];

  const select = (id: string) => {
    if (id === selected?.id) return;
    if (dirty) setPendingId(id);
    else setSelectedId(id);
  };

  const create = async (name: string, spec: Partial<ProfileSpec>, successMessage: string) => {
    try {
      const created = await createProfile.mutateAsync({ ...spec, name } as CreateExecutionProfileRequest);
      setDirty(false);
      setSelectedId(created.id);
      toast.success(successMessage);
    } catch (err) {
      toast.error(`Couldn't create the profile: ${errorMessage(err)}`);
    }
  };

  const createNew = () => {
    if (!profiles) return;
    const name = uniqueName("New profile", profiles);
    void create(name, { role: "worker", workspaceMode: "worktree", planReview: false, recovery: "resume" }, `Created "${name}"`);
  };

  const duplicate = (profile: ExecutionProfile) => {
    if (!profiles) return;
    const name = uniqueName(`${profile.name} copy`, profiles);
    void create(name, toSpec(toDraft(profile)), `Created "${name}" from ${profile.name}`);
  };

  return (
    <div className="max-w-5xl space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        <Link to="/settings" className="inline-flex min-h-[44px] min-w-[44px] items-center justify-center text-muted-foreground hover:text-foreground sm:min-h-0 sm:min-w-0" aria-label="Back to settings"><ArrowLeft size={16} /></Link>
        <h1 className="flex-1 text-xl font-semibold">Execution profiles</h1>
        {profiles && (
          <Button size="sm" onClick={createNew} loading={createProfile.isPending} disabled={createProfile.isPending}>
            <Plus size={14} />New profile
          </Button>
        )}
      </div>
      <p className="text-sm text-muted-foreground">
        A profile sets the agent, model, workspace, permissions, review and verification a session runs with.
        It does not prescribe steps. For explicit step sequences, use <Link to="/workflows" className="underline underline-offset-2">Workflows</Link>.
      </p>
      {isLoading && <div className="flex justify-center py-8"><Spinner /></div>}
      {error && (
        <div role="alert" className="flex items-center gap-3 text-sm text-destructive">
          <span className="flex-1">Profiles read failed: {errorMessage(error)}</span>
          <Button size="sm" variant="outline" onClick={() => void refetch()}>Retry</Button>
        </div>
      )}
      {profiles && (
        <div className="grid gap-4 md:grid-cols-[16rem_1fr]">
          <ul className="space-y-1" aria-label="Profiles">
            {profiles.map((profile) => (
              <li key={profile.id}>
                <button
                  type="button"
                  onClick={() => select(profile.id)}
                  aria-current={selected?.id === profile.id ? "true" : undefined}
                  className={cn(
                    "flex w-full min-h-[44px] items-center gap-2 rounded-md px-3 py-2 text-left text-sm hover:bg-accent",
                    selected?.id === profile.id && "bg-accent",
                    !profile.available && "opacity-60",
                  )}
                >
                  {profile.role === "coordinator" ? <Crown size={14} className="text-amber-400" /> : <Layers size={14} className="text-sky-400" />}
                  <span className="flex-1 truncate">{profile.name}</span>
                  {profile.builtin && <Lock size={12} className="text-muted-foreground" aria-label="Built-in" />}
                  {profile.isDefault && <Badge variant="secondary">Default</Badge>}
                </button>
              </li>
            ))}
          </ul>
          {selected && (
            <ProfileDetail
              key={selected.id}
              profile={selected}
              profiles={profiles}
              onDirtyChange={setDirty}
              onDuplicate={() => duplicate(selected)}
              duplicating={createProfile.isPending}
              onDeleted={() => {
                setDirty(false);
                setSelectedId(null);
              }}
            />
          )}
        </div>
      )}
      <ConfirmDialog
        open={pendingId !== null}
        onClose={() => setPendingId(null)}
        onConfirm={async () => {
          setDirty(false);
          setSelectedId(pendingId);
          setPendingId(null);
        }}
        title="Discard unsaved changes?"
        description="You have edits to this profile that haven't been saved. Switching profiles discards them."
        confirmLabel="Discard changes"
      />
    </div>
  );
}

interface ProfileDetailProps {
  profile: ExecutionProfile;
  profiles: ExecutionProfile[];
  onDirtyChange: (dirty: boolean) => void;
  onDuplicate: () => void;
  duplicating: boolean;
  onDeleted: () => void;
}

function ProfileDetail({ profile, profiles, onDirtyChange, onDuplicate, duplicating, onDeleted }: ProfileDetailProps) {
  const baseline = useMemo(() => toDraft(profile), [profile]);
  const baselineKey = JSON.stringify(baseline);
  const [draft, setDraft] = useState<Draft>(baseline);
  const [syncedKey, setSyncedKey] = useState(baselineKey);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const updateProfile = useUpdateExecutionProfile();
  const deleteProfile = useDeleteExecutionProfile();
  const locked = profile.builtin;

  // Fresh server data (after a save or a refetch) becomes the new starting point.
  if (syncedKey !== baselineKey) {
    setSyncedKey(baselineKey);
    setDraft(baseline);
  }

  const dirty = !locked && JSON.stringify(draft) !== baselineKey;
  useEffect(() => onDirtyChange(dirty), [dirty, onDirtyChange]);

  const set = <K extends keyof Draft>(key: K, value: Draft[K]) => {
    setSaveError(null);
    setDraft((d) => ({ ...d, [key]: value }));
  };

  const trimmedName = draft.name.trim();
  const nameError = !trimmedName
    ? "Enter a name."
    : trimmedName.length > NAME_LIMIT
      ? `Use ${NAME_LIMIT} characters or fewer.`
      : profiles.some((p) => p.id !== profile.id && p.name.toLowerCase() === trimmedName.toLowerCase())
        ? "Another profile already uses this name."
        : undefined;
  const agentError = draft.agent.trim() && !AGENT_PATTERN.test(draft.agent.trim())
    ? "Start with a letter or digit; use only letters, digits, dots, dashes and underscores."
    : undefined;
  const descriptionError = draft.description.length > TEXT_LIMIT ? `Use ${TEXT_LIMIT} characters or fewer.` : undefined;
  const outcomeError = draft.outcome.length > TEXT_LIMIT ? `Use ${TEXT_LIMIT} characters or fewer.` : undefined;
  const invalid = Boolean(nameError || agentError || descriptionError || outcomeError);

  const save = async () => {
    setSaveError(null);
    try {
      await updateProfile.mutateAsync({ id: profile.id, body: { ...toSpec(draft), name: trimmedName } });
      toast.success(`Saved "${trimmedName}"`);
    } catch (err) {
      const message = errorMessage(err);
      setSaveError(message);
      toast.error(`Couldn't save the profile: ${message}`);
    }
  };

  const remove = async () => {
    try {
      await deleteProfile.mutateAsync(profile.id);
    } catch (err) {
      toast.error(`Couldn't delete the profile: ${errorMessage(err)}`);
      throw err;
    }
    toast.success(`Deleted "${profile.name}"`);
    onDeleted();
  };

  const presetLabel = PRESETS.find((p) => p.value === draft.preset)?.label ?? "Configured policy";
  const capabilitySummary = draft.capabilities === null
    ? "No restriction"
    : draft.capabilities.length === 0
      ? "No tools allowed"
      : CAPABILITIES.filter((c) => draft.capabilities?.includes(c.value)).map((c) => c.label).join(", ");

  return (
    <section className="min-w-0 space-y-3 rounded-lg border border-border bg-card p-3 sm:p-4" aria-label={`${profile.name} profile`}>
      <header className="flex flex-wrap items-center gap-2">
        <h2 className="min-w-0 break-words text-base font-semibold">{profile.name}</h2>
        {profile.builtin && <Badge variant="outline">Built-in</Badge>}
        {profile.isDefault && <Badge variant="secondary">Default</Badge>}
        {!profile.available && <Badge variant="destructive">Unavailable</Badge>}
        {dirty && <Badge variant="outline">Unsaved changes</Badge>}
      </header>
      {!profile.available && profile.unavailableReason && <p className="text-sm text-amber-400">{profile.unavailableReason}</p>}
      {locked ? (
        <div className="flex flex-col gap-3 rounded-md border border-border bg-muted/40 p-3 text-sm sm:flex-row sm:items-center">
          <p className="flex min-w-0 flex-1 items-start gap-2">
            <Lock size={14} className="mt-0.5 shrink-0 text-muted-foreground" aria-hidden="true" />
            <span>Built-in profiles can't be changed. Duplicate this one to make an editable copy.</span>
          </p>
          <Button size="sm" variant="outline" onClick={onDuplicate} loading={duplicating} disabled={duplicating} className="self-start sm:self-auto">
            <Copy size={14} />Duplicate to customize
          </Button>
        </div>
      ) : (
        <p className="text-xs text-muted-foreground">Changes apply to sessions started after you save. Running and past sessions keep the settings they started with.</p>
      )}

      <div className="space-y-2">
        <ProfileSection title="Basics" summary={[ROLE_LABEL[draft.role], draft.description.trim() || "No description"]} defaultOpen>
          <Field label="Name" error={nameError}>
            {(id, describedBy) => (
              <Input id={id} aria-describedby={describedBy} value={draft.name} disabled={locked} maxLength={NAME_LIMIT + 20}
                onChange={(e) => set("name", e.target.value)} className="min-h-[44px] sm:min-h-0" />
            )}
          </Field>
          <Field label="Description" help="Shown when people choose a profile, so say when to use it." error={descriptionError}>
            {(id, describedBy) => (
              <Textarea id={id} aria-describedby={describedBy} value={draft.description} disabled={locked} rows={2} autoResize
                placeholder="When to use this profile" onChange={(e) => set("description", e.target.value)} />
            )}
          </Field>
          <Field label="Role" help={draft.role === "coordinator"
            ? "Runs the project coordinator, which plans and hands work to sessions. Start it from the project; each project has one."
            : "An ordinary session that works on a task you give it."}>
            {(id, describedBy) => (
              <select id={id} aria-describedby={describedBy} className={selectClassName} value={draft.role} disabled={locked}
                onChange={(e) => set("role", e.target.value as Draft["role"])}>
                <option value="worker">{ROLE_LABEL.worker}</option>
                <option value="coordinator">{ROLE_LABEL.coordinator}</option>
              </select>
            )}
          </Field>
        </ProfileSection>

        <ProfileSection title="Agent and model" summary={[draft.agent.trim() || "Default agent", draft.sdk || "Default provider", draft.model.trim() || "Default model"]}>
          <Field label="Agent" help="A named agent that brings its own working method, such as sparring-partner. Leave empty for the provider's standard agent. If the agent isn't installed, the profile can't start sessions." error={agentError}>
            {(id, describedBy) => (
              <Input id={id} aria-describedby={describedBy} value={draft.agent} disabled={locked} placeholder="Default agent"
                maxLength={200} autoCapitalize="off" autoCorrect="off" spellCheck={false}
                onChange={(e) => set("agent", e.target.value)} className="min-h-[44px] sm:min-h-0" />
            )}
          </Field>
          <ProviderAndModel draft={draft} locked={locked} onSdk={(v) => set("sdk", v)} onModel={(v) => set("model", v)} />
        </ProfileSection>

        <ProfileSection title="Workspace and permissions" summary={[WORKSPACE_LABEL[draft.workspaceMode], presetLabel, capabilitySummary]}>
          <Field label="Workspace" help={draft.workspaceMode === "worktree"
            ? "The session works in its own git worktree, so its changes stay separate until you merge them."
            : "No workspace is set up. Suits coordinators that plan and delegate but don't edit code."}>
            {(id, describedBy) => (
              <select id={id} aria-describedby={describedBy} className={selectClassName} value={draft.workspaceMode} disabled={locked}
                onChange={(e) => set("workspaceMode", e.target.value as Draft["workspaceMode"])}>
                <option value="worktree">{WORKSPACE_LABEL.worktree}</option>
                <option value="none">{WORKSPACE_LABEL.none} (doesn't edit code)</option>
              </select>
            )}
          </Field>
          <Field label="Permission mode" help={PRESETS.find((p) => p.value === draft.preset)?.help
            ?? "Uses the permission policy configured in Settings. Choosing a mode here sets the starting mode; a mode picked when starting a session wins."}>
            {(id, describedBy) => (
              <select id={id} aria-describedby={describedBy} className={selectClassName} value={draft.preset ?? ""} disabled={locked}
                onChange={(e) => set("preset", (e.target.value || null) as Preset | null)}>
                <option value="">Configured policy</option>
                {PRESETS.map((p) => <option key={p.value} value={p.value}>{p.label}</option>)}
              </select>
            )}
          </Field>
          <CapabilityPicker value={draft.capabilities} locked={locked} onChange={(v) => set("capabilities", v)} />
        </ProfileSection>

        <ProfileSection title="Review and verification" summary={[
          `Plan review: ${draft.planReview ? "Required before changes" : "Not required"}`,
          `Verification: ${triState(draft.verify)}`,
          `Self-review: ${triState(draft.selfReview)}`,
        ]}>
          <SwitchField label="Plan review" checked={draft.planReview} disabled={locked} onChange={(v) => set("planReview", v)}
            stateLabel={draft.planReview ? "Required before changes" : "Not required"}
            help="When on, the session starts in plan mode: the agent proposes a plan and waits for your approval before changing anything." />
          <TriStateField label="Verification" value={draft.verify} disabled={locked} onChange={(v) => set("verify", v)}
            help="After the task, extra turns run the project's tests, linter and type checker and fix what fails. Default follows the Verification setting (off unless changed)." />
          <TriStateField label="Self-review" value={draft.selfReview} disabled={locked} onChange={(v) => set("selfReview", v)}
            help="After the task, one extra turn where the agent reviews its own diff and fixes problems it finds. Default is off unless changed in Settings." />
          <Field label="Verification turns" help={`The most fix-up turns verification may take before it stops. Default is ${DEFAULT_MAX_TURNS}. Only matters when verification runs.`}>
            {(id, describedBy) => (
              <select id={id} aria-describedby={describedBy} className={selectClassName} value={draft.maxTurns ?? ""} disabled={locked}
                onChange={(e) => set("maxTurns", e.target.value ? Number(e.target.value) : null)}>
                <option value="">Default ({DEFAULT_MAX_TURNS})</option>
                {Array.from({ length: 10 }, (_, i) => i + 1).map((n) => <option key={n} value={n}>{n}</option>)}
              </select>
            )}
          </Field>
        </ProfileSection>

        <ProfileSection title="Catalog content" summary={CATALOG_FIELDS.map((f) => `${f.label}: ${draft[f.key].length}`)}>
          <p className="text-xs text-muted-foreground">
            Skills, plugins, MCP servers and agents from the <Link to="/settings/catalog" className="underline">catalog</Link> that
            sessions started with this profile get. A session won't start if something listed here isn't approved, is turned off for
            its project, or doesn't work with its provider.
          </p>
          {CATALOG_FIELDS.map((f) => (
            <CatalogRefsField key={f.key} label={f.label} kind={f.kind} value={draft[f.key]} locked={locked} onChange={(v) => set(f.key, v)} />
          ))}
        </ProfileSection>

        <ProfileSection title="Outcome and recovery" summary={[RECOVERY_LABEL[draft.recovery], draft.outcome.trim() ? "Expected outcome set" : "No expected outcome"]}>
          <Field label="Expected outcome" help="What a finished session should deliver, for example 'a reviewed pull request'. It is a note for people choosing the profile; the agent isn't checked against it." error={outcomeError}>
            {(id, describedBy) => (
              <Textarea id={id} aria-describedby={describedBy} value={draft.outcome} disabled={locked} rows={2} autoResize
                placeholder="What done looks like" onChange={(e) => set("outcome", e.target.value)} />
            )}
          </Field>
          <Field label="After a restart" help={draft.recovery === "resume"
            ? "If CodePlane restarts while a session runs, the session picks up where it left off."
            : "If CodePlane restarts while a session runs, the session is marked failed and you resume it when ready."}>
            {(id, describedBy) => (
              <select id={id} aria-describedby={describedBy} className={selectClassName} value={draft.recovery} disabled={locked}
                onChange={(e) => set("recovery", e.target.value as Draft["recovery"])}>
                <option value="resume">{RECOVERY_LABEL.resume}</option>
                <option value="manual">{RECOVERY_LABEL.manual}</option>
              </select>
            )}
          </Field>
        </ProfileSection>
      </div>

      {saveError && <p role="alert" className="text-sm text-destructive">Couldn't save: {saveError}</p>}

      {!locked && (
        <div className="flex flex-wrap items-center gap-2 border-t border-border pt-3">
          <Button size="sm" onClick={() => void save()} disabled={!dirty || invalid} loading={updateProfile.isPending}>Save</Button>
          <Button size="sm" variant="outline" disabled={!dirty || updateProfile.isPending}
            onClick={() => { setDraft(baseline); setSaveError(null); }}>Discard changes</Button>
          <span className="flex-1" />
          <Button size="sm" variant="ghost" className="text-destructive" onClick={() => setConfirmDelete(true)}>
            <Trash2 size={14} />Delete
          </Button>
        </div>
      )}

      <ConfirmDialog
        open={confirmDelete}
        onClose={() => setConfirmDelete(false)}
        onConfirm={remove}
        title={`Delete "${profile.name}"?`}
        description="The profile disappears from pickers. A profile that has already started sessions can't be deleted, so their history stays intact."
        confirmLabel="Delete profile"
      />
    </section>
  );
}

function ProfileSection({ title, summary, defaultOpen = false, children }: { title: string; summary: string[]; defaultOpen?: boolean; children: ReactNode }) {
  const [open, setOpen] = useState(defaultOpen);
  return (
    <details open={open} onToggle={(e) => setOpen(e.currentTarget.open)} className="group rounded-md border border-border">
      <summary className="flex min-h-[44px] cursor-pointer list-none items-start gap-2 rounded-md px-3 py-2 hover:bg-accent/50 [&::-webkit-details-marker]:hidden">
        <ChevronRight size={14} className="mt-1 shrink-0 text-muted-foreground transition-transform group-open:rotate-90" aria-hidden />
        <span className="min-w-0 flex-1">
          <span className="block text-sm font-medium">{title}</span>
          <span className="block truncate text-xs text-muted-foreground" data-testid={`summary-${title}`}>{summary.join(" · ")}</span>
        </span>
      </summary>
      <div className="space-y-4 border-t border-border px-3 py-3">{children}</div>
    </details>
  );
}

type CatalogField = "skills" | "plugins" | "mcpServers" | "agents";

const CATALOG_FIELDS: { key: CatalogField; kind: CatalogItemKind; label: string }[] = [
  { key: "skills", kind: "skill", label: "Skills" },
  { key: "plugins", kind: "plugin", label: "Plugins" },
  { key: "mcpServers", kind: "mcp_server", label: "MCP servers" },
  { key: "agents", kind: "agent", label: "Agents" },
];

const refKey = (ref: CatalogRef): string => `${ref.source}/${ref.item}`;

function CatalogRefsField({ label, kind, value, locked, onChange }: { label: string; kind: CatalogItemKind; value: CatalogRef[]; locked: boolean; onChange: (v: CatalogRef[]) => void }) {
  const items = useCatalogItems();
  const chosen = new Set(value.map(refKey));
  const ofKind = (items.data ?? []).filter((item: CatalogItem) => item.kind === kind);
  const byKey = new Map<string, CatalogItem>(ofKind.map((item) => [`${item.sourceName}/${item.name}`, item]));
  const options = ofKind.filter((item) => !chosen.has(`${item.sourceName}/${item.name}`));
  return (
    <Field label={label}>
      {(id, describedBy) => (
        <div className="space-y-2">
          {value.length > 0 && (
            <ul className="flex flex-wrap gap-1.5" aria-label={`${label} in this profile`}>
              {value.map((ref) => {
                const item = byKey.get(refKey(ref));
                const ready = item?.trust === "approved";
                return (
                  <li key={refKey(ref)} className="flex items-center gap-1 rounded-md border border-border px-2 py-1 text-xs">
                    <span className="break-all">{ref.item}</span>
                    <span className="text-muted-foreground">from {ref.source}</span>
                    {!item && items.data && <Badge variant="red">Not in catalog</Badge>}
                    {item && !ready && <Badge variant="yellow">Needs approval</Badge>}
                    {!locked && (
                      <Button size="icon-sm" variant="ghost" aria-label={`Remove ${ref.item}`}
                        onClick={() => onChange(value.filter((r) => refKey(r) !== refKey(ref)))}>
                        <Trash2 size={12} />
                      </Button>
                    )}
                  </li>
                );
              })}
            </ul>
          )}
          {!locked && (
            <select id={id} aria-describedby={describedBy} className={selectClassName} value="" disabled={items.isLoading || options.length === 0}
              onChange={(e) => {
                const item = options.find((o) => o.id === e.target.value);
                if (item) onChange([...value, { source: item.sourceName, item: item.name }]);
              }}>
              <option value="">{items.isLoading ? "Loading catalog" : options.length === 0 ? `No more ${label.toLowerCase()} in the catalog` : `Add ${label.toLowerCase().replace(/s$/, "")}`}</option>
              {options.map((item) => <option key={item.id} value={item.id}>{item.name} ({item.sourceName})</option>)}
            </select>
          )}
          {locked && value.length === 0 && <p className="text-xs text-muted-foreground">None</p>}
        </div>
      )}
    </Field>
  );
}

function Field({ label, help, error, children }: { label: string; help?: string; error?: string; children: (id: string, describedBy?: string) => ReactNode }) {
  const id = useId();
  const helpId = `${id}-help`;
  return (
    <div className="space-y-1.5">
      <Label htmlFor={id}>{label}</Label>
      {children(id, help ? helpId : undefined)}
      {error && <p className="text-xs text-red-500">{error}</p>}
      {help && <p id={helpId} className="text-xs text-muted-foreground">{help}</p>}
    </div>
  );
}

function SwitchField({ label, help, checked, disabled, onChange, stateLabel }: { label: string; help: string; checked: boolean; disabled: boolean; onChange: (v: boolean) => void; stateLabel: string }) {
  const id = useId();
  return (
    <div className="space-y-1.5">
      <div className="flex min-h-[44px] items-center gap-3 sm:min-h-0">
        <Switch id={id} checked={checked} disabled={disabled} onCheckedChange={onChange} aria-describedby={`${id}-help`} />
        <Label htmlFor={id}>{label}</Label>
        <span className="text-xs text-muted-foreground">{stateLabel}</span>
      </div>
      <p id={`${id}-help`} className="text-xs text-muted-foreground">{help}</p>
    </div>
  );
}

function TriStateField({ label, help, value, disabled, onChange }: { label: string; help: string; value: boolean | null; disabled: boolean; onChange: (v: boolean | null) => void }) {
  return (
    <Field label={label} help={help}>
      {(id, describedBy) => (
        <select id={id} aria-describedby={describedBy} className={selectClassName} disabled={disabled}
          value={value === null ? "" : value ? "on" : "off"}
          onChange={(e) => onChange(e.target.value === "" ? null : e.target.value === "on")}>
          <option value="">Default</option>
          <option value="on">On</option>
          <option value="off">Off</option>
        </select>
      )}
    </Field>
  );
}

function CapabilityPicker({ value, locked, onChange }: { value: Capability[] | null; locked: boolean; onChange: (v: Capability[] | null) => void }) {
  const unrestricted = value === null;
  return (
    <fieldset className="space-y-1.5">
      <legend className="flex items-center gap-1 text-sm font-medium">
        Allowed tools
        <Tooltip content="Limits what the agent may do, on top of the permission mode. Unchecked tools are blocked even if the permission mode would allow them.">
          <button type="button" className="inline-flex min-h-[44px] min-w-[44px] items-center justify-center text-muted-foreground sm:min-h-0 sm:min-w-0" aria-label="About allowed tools">
            <Info size={12} />
          </button>
        </Tooltip>
      </legend>
      <label className="flex min-h-[44px] items-center gap-2 text-sm sm:min-h-0">
        <input type="checkbox" className="h-4 w-4" checked={unrestricted} disabled={locked}
          onChange={(e) => onChange(e.target.checked ? null : CAPABILITIES.map((c) => c.value))} />
        No restriction
        <span className="text-xs text-muted-foreground">(the session's usual tools apply)</span>
      </label>
      {!unrestricted && (
        <div className="grid gap-1 pl-6 sm:grid-cols-2">
          {CAPABILITIES.map((c) => (
            <label key={c.value} className="flex min-h-[44px] items-start gap-2 text-sm sm:min-h-0" title={c.help}>
              <input type="checkbox" className="mt-0.5 h-4 w-4" disabled={locked} checked={value.includes(c.value)}
                onChange={(e) => onChange(e.target.checked ? [...value, c.value] : value.filter((v) => v !== c.value))} />
              <span>
                {c.label}
                <span className="block text-xs text-muted-foreground">{c.help}</span>
              </span>
            </label>
          ))}
        </div>
      )}
    </fieldset>
  );
}

function ProviderAndModel({ draft, locked, onSdk, onModel }: { draft: Draft; locked: boolean; onSdk: (v: string) => void; onModel: (v: string) => void }) {
  const listId = useId();
  const { data: sdkList } = useQuery({ queryKey: ["sdks"], queryFn: fetchSDKs, staleTime: 60_000, enabled: !locked });
  const modelSdk = draft.sdk || sdkList?.default;
  const { data: models } = useQuery({
    queryKey: ["models", modelSdk],
    queryFn: () => fetchModels(modelSdk),
    enabled: !locked && Boolean(modelSdk),
    staleTime: 60_000,
  });
  const sdks = sdkList?.sdks ?? [];
  const knownSdk = !draft.sdk || sdks.some((s) => s.id === draft.sdk);
  const defaultName = sdks.find((s) => s.id === sdkList?.default)?.name;

  return (
    <>
      <Field label="Provider" help="The agent SDK that runs the session. Default uses the provider set in Settings. A provider chosen when starting a session wins.">
        {(id, describedBy) => (
          <select id={id} aria-describedby={describedBy} className={selectClassName} value={draft.sdk} disabled={locked}
            onChange={(e) => onSdk(e.target.value)}>
            <option value="">{defaultName ? `Default provider (${defaultName})` : "Default provider"}</option>
            {sdks.map((s) => (
              <option key={s.id} value={s.id} disabled={!s.enabled && s.id !== draft.sdk}>{s.name}{s.enabled ? "" : " (not set up)"}</option>
            ))}
            {!knownSdk && <option value={draft.sdk}>{draft.sdk}</option>}
          </select>
        )}
      </Field>
      <Field label="Model" help="Leave empty for the provider's default model. A model chosen when starting a session wins.">
        {(id, describedBy) => (
          <>
            <Input id={id} aria-describedby={describedBy} list={listId} value={draft.model} disabled={locked} placeholder="Default model"
              autoCapitalize="off" autoCorrect="off" spellCheck={false}
              onChange={(e) => onModel(e.target.value)} className="min-h-[44px] sm:min-h-0" />
            <datalist id={listId}>
              {(models ?? []).filter((m) => m.id).map((m) => <option key={m.id} value={m.id}>{m.name ?? m.id}</option>)}
            </datalist>
          </>
        )}
      </Field>
    </>
  );
}
