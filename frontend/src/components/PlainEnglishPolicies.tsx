import { useCallback, useEffect, useRef, useState } from "react";
import { ChevronDown, ChevronRight, Pencil, ShieldCheck, Sparkles, Trash2 } from "lucide-react";
import { toast } from "sonner";
import {
  createUserPolicy,
  deleteUserPolicy,
  generateUserPolicy,
  listInheritedUserPolicies,
  listUserPolicies,
  updateUserPolicy,
} from "../api/client";
import type { UserPolicy, UserPolicyDraft, UserPolicyRule, UserPolicyScope } from "../api/types";
import { MicButton } from "./VoiceButton";
import { Badge } from "./ui/badge";
import { Button } from "./ui/button";
import { Spinner } from "./ui/spinner";
import { Switch } from "./ui/switch";
import { Textarea } from "./ui/textarea";

const ACTION_LABEL: Record<UserPolicyRule["action"], { label: string; variant: "green" | "blue" | "yellow" | "red" }> = {
  allow: { label: "Allow", variant: "green" },
  warn: { label: "Allow and note", variant: "blue" },
  require_approval: { label: "Ask me first", variant: "yellow" },
  deny: { label: "Block", variant: "red" },
};

const SCOPE_COPY: Record<UserPolicyScope, { heading: string; blurb: string; placeholder: string }> = {
  global: {
    heading: "Your safety rules",
    blurb: "Describe rules in plain English. They apply to every job. Project and job rules can add to them but never loosen them.",
    placeholder: "e.g. Always ask me before any agent pushes to a remote or deletes files outside the worktree",
  },
  project: {
    heading: "Project safety rules",
    blurb: "Rules here add to your global rules for every job in this project. The strictest matching rule always wins.",
    placeholder: "e.g. In this project, let agents run the test suite and git commit without asking",
  },
  job: {
    heading: "Rules for this job",
    blurb: "Rules here add to your global and project rules for this job only, and end with it. The strictest matching rule always wins.",
    placeholder: "e.g. Block any network access for this job",
  },
};

const INHERITED_SOURCE: Record<UserPolicyScope, string> = {
  global: "Global",
  project: "Project",
  job: "Job",
};

const INHERITED_EDIT_HINT: Record<UserPolicyScope, string> = {
  global: "Edit in Settings",
  project: "Edit in project settings",
  job: "",
};

/** Read-only list of broader-scope rules that also govern this scope. */
function InheritedPolicies({ policies }: { policies: UserPolicy[] }) {
  const [open, setOpen] = useState(false);
  if (policies.length === 0) return null;
  return (
    <div className="mt-3 rounded-md border border-dashed border-border">
      <button
        type="button"
        className="flex w-full items-center gap-2 px-3 py-2 text-left text-xs text-muted-foreground hover:text-foreground"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
      >
        {open ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
        Also in effect here ({policies.length})
      </button>
      {open && (
        <ul className="space-y-2 border-t border-dashed border-border px-3 py-2">
          {policies.map((p) => (
            <li key={p.id} className="flex items-start gap-2">
              <Badge variant="outline" className="mt-0.5 shrink-0">{INHERITED_SOURCE[p.scope]}</Badge>
              <div className="min-w-0 flex-1">
                <p className="text-sm text-foreground">{p.title}</p>
                <p className="text-xs text-muted-foreground">{p.readback}</p>
              </div>
              <span className="shrink-0 text-[0.7rem] text-muted-foreground">{INHERITED_EDIT_HINT[p.scope]}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

type VoiceState = "idle" | "recording" | "transcribing";

/** A rendered rule table: plain description and outcome first, each rule's Cedar policy only on request. */
export function PolicyRuleTable({ rules }: { rules: UserPolicyRule[] }) {
  const [showCedar, setShowCedar] = useState(false);
  if (rules.length === 0) return null;
  return (
    <div className="space-y-1">
      <div className="overflow-x-auto rounded-md border border-border">
        <table className="w-full text-sm">
          <thead>
            <tr className="border-b border-border bg-muted/30 text-left text-xs text-muted-foreground">
              <th className="px-3 py-1.5 font-medium">When</th>
              <th className="px-3 py-1.5 font-medium w-36">Then</th>
            </tr>
          </thead>
          <tbody>
            {rules.map((rule) => {
              const action = ACTION_LABEL[rule.action];
              return (
                <tr key={rule.name} className="border-b border-border last:border-0 align-top">
                  <td className="px-3 py-2">
                    <div className="text-foreground">{rule.description || rule.name}</div>
                    {showCedar && (
                      <pre
                        aria-label={`Cedar policy for ${rule.description || rule.name}`}
                        className="mt-1.5 overflow-x-auto whitespace-pre rounded bg-muted/50 px-2 py-1.5 font-mono text-[0.7rem] leading-relaxed text-muted-foreground"
                      >
                        {rule.condition}
                      </pre>
                    )}
                  </td>
                  <td className="px-3 py-2">
                    <Badge variant={action.variant}>{action.label}</Badge>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <button
        type="button"
        className="text-[0.7rem] text-muted-foreground hover:text-foreground"
        onClick={() => setShowCedar((v) => !v)}
      >
        {showCedar ? "Hide Cedar policy" : "Show Cedar policy"}
      </button>
    </div>
  );
}

function DescribeBox({
  value,
  onChange,
  onSubmit,
  placeholder,
  busy,
  submitLabel,
  busyLabel,
}: {
  value: string;
  onChange: (v: string) => void;
  onSubmit: () => void;
  placeholder: string;
  busy: boolean;
  submitLabel: string;
  busyLabel: string;
}) {
  const [voiceState, setVoiceState] = useState<VoiceState>("idle");
  const waveformRef = useRef<HTMLDivElement>(null);
  return (
    <div className="flex flex-col gap-2">
      <div className="relative">
        <Textarea
          value={value}
          onChange={(e) => onChange(e.target.value)}
          placeholder={placeholder}
          autoResize
          className="min-h-[52px] pr-11"
          disabled={voiceState === "transcribing" || busy}
          onKeyDown={(e) => {
            if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
              e.preventDefault();
              onSubmit();
            }
          }}
        />
        <div className="absolute bottom-2 right-2">
          {voiceState === "transcribing" ? (
            <Spinner size="sm" />
          ) : (
            <MicButton
              onTranscript={(text) => onChange((value ? value + " " : "") + text)}
              waveformContainerRef={waveformRef}
              onStateChange={setVoiceState}
            />
          )}
        </div>
      </div>
      <div ref={waveformRef} />
      <div className="flex items-center justify-between gap-2">
        <p className="text-[0.75rem] text-muted-foreground">
          {voiceState === "transcribing" ? "Transcribing…" : busy ? busyLabel : "Ctrl+Enter to generate"}
        </p>
        <Button onClick={onSubmit} disabled={!value.trim() || busy || voiceState !== "idle"} loading={busy} size="sm">
          <Sparkles size={14} />
          {submitLabel}
        </Button>
      </div>
    </div>
  );
}

function DraftPreview({
  draft,
  onSave,
  onDiscard,
  saving,
  saveLabel,
}: {
  draft: UserPolicyDraft;
  onSave: () => void;
  onDiscard: () => void;
  saving: boolean;
  saveLabel: string;
}) {
  return (
    <div className="space-y-3 rounded-md border border-primary/40 bg-primary/5 p-3">
      <div>
        <p className="text-sm font-medium text-foreground">{draft.title}</p>
        <p className="mt-1 text-sm text-muted-foreground">{draft.readback}</p>
      </div>
      <PolicyRuleTable rules={draft.rules ?? []} />
      <div className="flex justify-end gap-2">
        <Button variant="ghost" size="sm" onClick={onDiscard} disabled={saving}>
          Discard
        </Button>
        <Button size="sm" onClick={onSave} loading={saving}>
          {saveLabel}
        </Button>
      </div>
    </div>
  );
}

function PolicyCard({
  policy,
  onChanged,
  onDeleted,
}: {
  policy: UserPolicy;
  onChanged: (p: UserPolicy) => void;
  onDeleted: (id: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const [editing, setEditing] = useState(false);
  const [change, setChange] = useState("");
  const [draft, setDraft] = useState<UserPolicyDraft | null>(null);
  const [busy, setBusy] = useState(false);
  const needsRegenerating = !policy.cedar.trim();

  const toggle = async (enabled: boolean) => {
    try {
      onChanged(await updateUserPolicy(policy.id, { enabled }));
    } catch (e) {
      toast.error(`Could not update rule: ${e}`);
    }
  };

  const regenerate = async () => {
    if (!change.trim()) return;
    setBusy(true);
    try {
      setDraft(
        await generateUserPolicy(change.trim(), {
          title: policy.title,
          readback: policy.readback,
          cedar: policy.cedar,
        }),
      );
    } catch (e) {
      toast.error(`Could not revise rule: ${e}`);
    } finally {
      setBusy(false);
    }
  };

  const saveDraft = async () => {
    if (!draft) return;
    setBusy(true);
    try {
      const description = `${policy.description}\n${change.trim()}`.trim();
      onChanged(
        await updateUserPolicy(policy.id, {
          title: draft.title,
          readback: draft.readback,
          cedar: draft.cedar,
          description,
        }),
      );
      setDraft(null);
      setChange("");
      setEditing(false);
      toast.success("Rule updated");
    } catch (e) {
      toast.error(`Could not save rule: ${e}`);
    } finally {
      setBusy(false);
    }
  };

  const remove = async () => {
    if (!window.confirm(`Delete "${policy.title}"?`)) return;
    try {
      await deleteUserPolicy(policy.id);
      onDeleted(policy.id);
    } catch (e) {
      toast.error(`Could not delete rule: ${e}`);
    }
  };

  return (
    <div className="rounded-md border border-border bg-background/40">
      <div className="flex items-start gap-2 px-3 py-2">
        <button
          type="button"
          className="mt-0.5 text-muted-foreground hover:text-foreground"
          onClick={() => setOpen((v) => !v)}
          aria-expanded={open}
          aria-label={open ? `Collapse ${policy.title}` : `Expand ${policy.title}`}
        >
          {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
        </button>
        <div className="min-w-0 flex-1">
          <p className={`text-sm font-medium ${policy.enabled ? "text-foreground" : "text-muted-foreground line-through"}`}>
            {policy.title}
          </p>
          <p className="text-xs text-muted-foreground">{policy.readback}</p>
          {needsRegenerating && (
            <p className="mt-1 text-xs text-yellow-500">
              Not enforced: this rule was saved before rules were compiled to Cedar. Use Change to regenerate it.
            </p>
          )}
        </div>
        <Switch checked={policy.enabled} onCheckedChange={toggle} aria-label={`Enforce ${policy.title}`} />
      </div>
      {open && (
        <div className="space-y-3 border-t border-border px-3 py-3">
          <PolicyRuleTable rules={policy.rules} />
          {editing ? (
            draft ? (
              <DraftPreview draft={draft} onSave={saveDraft} onDiscard={() => setDraft(null)} saving={busy} saveLabel="Save changes" />
            ) : (
              <DescribeBox
                value={change}
                onChange={setChange}
                onSubmit={regenerate}
                placeholder="Describe the change, e.g. also allow git commit but keep asking before push"
                busy={busy}
                submitLabel="Revise"
                busyLabel="Revising rules…"
              />
            )
          ) : (
            <div className="flex gap-2">
              <Button variant="outline" size="sm" onClick={() => setEditing(true)}>
                <Pencil size={13} />
                Change
              </Button>
              <Button variant="ghost" size="sm" onClick={remove} className="text-red-400 hover:text-red-300">
                <Trash2 size={13} />
                Delete
              </Button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

/**
 * Chat-first policy editor. The user describes rules in plain English, a sidecar session
 * running the Cedar policy skill writes a validated Cedar policy set, and the user confirms
 * the readback before it is enforced.
 */
export function PlainEnglishPolicies({ scope, scopeId, className }: { scope: UserPolicyScope; scopeId?: string | null; className?: string }) {
  const [policies, setPolicies] = useState<UserPolicy[] | null>(null);
  const [inherited, setInherited] = useState<UserPolicy[]>([]);
  const [input, setInput] = useState("");
  const [draft, setDraft] = useState<UserPolicyDraft | null>(null);
  const [busy, setBusy] = useState(false);
  const [generateError, setGenerateError] = useState<string | null>(null);
  const copy = SCOPE_COPY[scope];

  const load = useCallback(async () => {
    try {
      setPolicies((await listUserPolicies(scope, scopeId)).items);
    } catch (e) {
      setPolicies([]);
      toast.error(`Could not load rules: ${e}`);
    }
    if (scope === "global") return;
    try {
      setInherited((await listInheritedUserPolicies(scope, scopeId)).items);
    } catch {
      setInherited([]);
    }
  }, [scope, scopeId]);

  useEffect(() => {
    void load();
  }, [load]);

  const generate = async () => {
    if (!input.trim()) return;
    setBusy(true);
    setGenerateError(null);
    try {
      setDraft(await generateUserPolicy(input.trim()));
    } catch (e) {
      setGenerateError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const save = async () => {
    if (!draft) return;
    setBusy(true);
    try {
      const created = await createUserPolicy({
        scope,
        scopeId: scope === "global" ? null : scopeId ?? null,
        title: draft.title,
        description: input.trim(),
        readback: draft.readback,
        cedar: draft.cedar,
        enabled: true,
      });
      setPolicies((prev) => [...(prev ?? []), created]);
      setDraft(null);
      setInput("");
      toast.success("Rule saved");
    } catch (e) {
      toast.error(`Could not save rule: ${e}`);
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className={className} aria-label={copy.heading}>
      <div className="mb-3 flex items-start gap-2">
        <ShieldCheck size={16} className="mt-0.5 shrink-0 text-primary" />
        <div>
          <h3 className="text-sm font-semibold text-foreground">{copy.heading}</h3>
          <p className="text-xs text-muted-foreground">{copy.blurb}</p>
          <p className="mt-0.5 text-[0.7rem] text-muted-foreground">Changes apply to running jobs at their next action.</p>
        </div>
      </div>
      <div className="space-y-2">
        {policies === null ? (
          <div className="flex justify-center py-3"><Spinner size="sm" /></div>
        ) : (
          policies.map((p) => (
            <PolicyCard
              key={p.id}
              policy={p}
              onChanged={(u) => setPolicies((prev) => (prev ?? []).map((x) => (x.id === u.id ? u : x)))}
              onDeleted={(id) => setPolicies((prev) => (prev ?? []).filter((x) => x.id !== id))}
            />
          ))
        )}
      </div>
      <InheritedPolicies policies={inherited} />
      <div className="mt-3">
        {draft ? (
          <DraftPreview draft={draft} onSave={save} onDiscard={() => setDraft(null)} saving={busy} saveLabel="Save rule" />
        ) : (
          <>
            <DescribeBox
              value={input}
              onChange={(v) => {
                setInput(v);
                setGenerateError(null);
              }}
              onSubmit={generate}
              placeholder={copy.placeholder}
              busy={busy}
              submitLabel="Generate"
              busyLabel="Turning that into rules…"
            />
            {generateError && (
              <p role="alert" className="mt-2 rounded-md border border-destructive/40 bg-destructive/10 px-3 py-2 text-xs text-destructive">
                Could not turn that into rules. {generateError}
              </p>
            )}
          </>
        )}
      </div>
    </section>
  );
}
