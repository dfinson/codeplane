import { useState } from "react";
import { Link } from "react-router-dom";
import { ArrowLeft, Crown, Layers } from "lucide-react";
import { useExecutionProfiles } from "../hooks/useExecutionProfiles";
import type { ExecutionProfile } from "../api/types";
import { Badge } from "./ui/badge";
import { Button } from "./ui/button";
import { Spinner } from "./ui/spinner";
import { cn } from "../lib/utils";

/**
 * Execution profiles: what a session may use and must satisfy, never the order
 * it reasons in. Step sequences live in Workflows.
 */
export function ProfilesScreen() {
  const { data: profiles, isLoading, error, refetch } = useExecutionProfiles();
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const selected = profiles?.find((p) => p.id === selectedId) ?? profiles?.[0];

  return (
    <div className="max-w-5xl space-y-4">
      <div className="flex items-center gap-2">
        <Link to="/settings" className="text-muted-foreground hover:text-foreground" aria-label="Back to settings"><ArrowLeft size={16} /></Link>
        <h1 className="text-xl font-semibold">Execution profiles</h1>
      </div>
      <p className="text-sm text-muted-foreground">
        A profile sets the agent, model, workspace, permissions, review and verification a session runs with.
        It does not prescribe steps. For explicit step sequences, use <Link to="/workflows" className="underline underline-offset-2">Workflows</Link>.
      </p>
      {isLoading && <div className="flex justify-center py-8"><Spinner /></div>}
      {error && (
        <div role="alert" className="flex items-center gap-3 text-sm text-destructive">
          <span className="flex-1">Profiles read failed: {error instanceof Error ? error.message : String(error)}</span>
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
                  onClick={() => setSelectedId(profile.id)}
                  aria-current={selected?.id === profile.id ? "true" : undefined}
                  className={cn(
                    "flex w-full min-h-[44px] items-center gap-2 rounded-md px-3 py-2 text-left text-sm hover:bg-accent",
                    selected?.id === profile.id && "bg-accent",
                    !profile.available && "opacity-60",
                  )}
                >
                  {profile.role === "coordinator" ? <Crown size={14} className="text-amber-400" /> : <Layers size={14} className="text-sky-400" />}
                  <span className="flex-1 truncate">{profile.name}</span>
                  {profile.isDefault && <Badge variant="secondary">Default</Badge>}
                </button>
              </li>
            ))}
          </ul>
          {selected && <ProfileDetail profile={selected} />}
        </div>
      )}
    </div>
  );
}

function ProfileDetail({ profile }: { profile: ExecutionProfile }) {
  const rows: [string, string | null | undefined][] = [
    ["Role", profile.role === "coordinator" ? "Project coordinator (one per project)" : "Session"],
    ["Agent", profile.agent || "Default agent"],
    ["Provider", profile.sdk || "Default provider"],
    ["Model", profile.model || "Default model"],
    ["Workspace", profile.workspaceMode],
    ["Plan review", profile.planReview ? "Required before changes" : "Not required"],
    ["Permissions", profile.preset ?? "Configured default"],
    ["Expected outcome", profile.outcome],
    ["Recovery", profile.recovery],
  ];
  return (
    <section className="space-y-3 rounded-lg border border-border bg-card p-4" aria-label={`${profile.name} profile`}>
      <header className="flex flex-wrap items-center gap-2">
        <h2 className="text-base font-semibold">{profile.name}</h2>
        {profile.builtin && <Badge variant="outline">Built-in</Badge>}
        {!profile.available && <Badge variant="destructive">Unavailable</Badge>}
      </header>
      {profile.description && <p className="text-sm text-muted-foreground">{profile.description}</p>}
      {!profile.available && profile.unavailableReason && <p className="text-sm text-amber-400">{profile.unavailableReason}</p>}
      <dl className="grid grid-cols-[9rem_1fr] gap-x-4 gap-y-2 text-sm">
        {rows.filter(([, value]) => value).map(([label, value]) => (
          <div key={label} className="contents">
            <dt className="text-muted-foreground">{label}</dt>
            <dd className="break-words">{value}</dd>
          </div>
        ))}
      </dl>
    </section>
  );
}
