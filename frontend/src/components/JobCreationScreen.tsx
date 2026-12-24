import { useEffect, useLayoutEffect, useRef, useState, useCallback } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { useExecutionProfiles } from "../hooks/useExecutionProfiles";
import { ChevronDown, ChevronRight, PlaneTakeoff } from "lucide-react";
import { toast } from "sonner";
import { createJob, fetchProjects, fetchRepoDetail, suggestNames, fetchModelComparison, warmUtilitySession, releaseUtilitySession, fetchPolicySettings, fetchCredentials, fetchModels } from "../api/client";
import type { CredentialResponse, ExecutionProfile, ProjectResponse, SDKInfo, RecipeSelection } from "../api/types";
import { useStore } from "../store";
import { PromptWithVoice } from "./VoiceButton";
import { SidecarPicker } from "./SidecarPicker";
import { Button } from "./ui/button";
import { Input } from "./ui/input";
import { Label } from "./ui/label";
import { Combobox } from "./ui/combobox";
import { Tooltip } from "./ui/tooltip";
import { pathBasename } from "../lib/paths";
import { RecipeLaunchPicker } from "./RecipeLaunchPicker";

function sdkStatusDescription(sdk: SDKInfo): string | undefined {
  if (!sdk.enabled) return sdk.hint || "Not installed";
  if (sdk.status === "not_configured") return sdk.hint || "Not authenticated";
  return undefined;
}

export function JobCreationScreen() {
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const requestedProjectId = searchParams.get("projectId");
  const requestedRepo = searchParams.get("repo");

  // SDK + model data from the central store
  const sdks = useStore((s) => s.sdks);
  const defaultSdk = useStore((s) => s.defaultSdk);
  const sdksLoading = useStore((s) => s.sdksLoading);
  const modelsBySdk = useStore((s) => s.modelsBySdk);
  const defaultModelBySdk = useStore((s) => s.defaultModelBySdk);
  const modelsLoadingBySdk = useStore((s) => s.modelsLoadingBySdk);
  const loadModelsForSdk = useStore((s) => s.loadModelsForSdk);

  const [projects, setProjects] = useState<ProjectResponse[]>([]);
  const [projectsLoaded, setProjectsLoaded] = useState(false);
  const [projectId, setProjectId] = useState<string | null>(null);
  const [repo, setRepo] = useState<string | null>(null);
  const [prompt, setPrompt] = useState("");
  const [baseRef, setBaseRef] = useState("");
  const [baseRefEdited, setBaseRefEdited] = useState(false);
  const [branch, setBranch] = useState("");
  const [branchEdited, setBranchEdited] = useState(false);
  const [model, setModel] = useState<string | null>(null);
  const [showAdvanced, setShowAdvanced] = useState(false);
  const [customRecipe, setCustomRecipe] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [preset, setPreset] = useState<"autonomous" | "supervised" | "locked">("supervised");
  // null means the selected profile's plan review decides the mode; only an explicit choice is sent.
  const [modeOverride, setModeOverride] = useState<"standard" | "plan" | null>(null);
  const [recipeSelection, setRecipeSelection] = useState<RecipeSelection | null>(null);
  const [profileId, setProfileId] = useState<string | null>(null);
  const { data: profiles = [] } = useExecutionProfiles();
  // Coordinator profiles (Foreman) start from the Agents screen, one per project.
  const launchProfiles = profiles.filter((p) => p.role !== "coordinator");
  const activeProfile = launchProfiles.find((p) => p.id === profileId)
    ?? launchProfiles.find((p) => p.isDefault && p.available)
    ?? launchProfiles.find((p) => p.available)
    ?? launchProfiles[0];
  const mode = modeOverride ?? (activeProfile?.planReview ? "plan" : "standard");
  const selectProfile = (profile: ExecutionProfile) => {
    setProfileId(profile.id);
    if (profile.preset) setPreset(profile.preset);
    setModeOverride(null);
  };
  const [settingsLoaded, setSettingsLoaded] = useState(false);
  const [sdk, setSdk] = useState<string | null>(null);
  const [copilotCredentialId, setCopilotCredentialId] = useState<string | null>(null);
  const [copilotCredentials, setCopilotCredentials] = useState<CredentialResponse[]>([]);
  const [accountModels, setAccountModels] = useState<{ value: string; label: string }[]>([]);
  const [accountModelsLoading, setAccountModelsLoading] = useState(false);
  const [accountModelsError, setAccountModelsError] = useState(false);
  const [branchSuggesting, setBranchSuggesting] = useState(false);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [voiceState, setVoiceState] = useState<"idle" | "recording" | "transcribing">("idle");
  const [selectedSidecars, setSelectedSidecars] = useState<string[]>([]);
  const [inlineSidecars, setInlineSidecars] = useState<string[]>([]);
  const branchDebounceRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const suggestedNamesRef = useRef<{ prompt: string; title: string; description: string; worktreeName: string } | null>(null);
  const sessionTokenRef = useRef<string | null>(null);
  const jobCreatedRef = useRef(false);
  const submittingRef = useRef(false);
  const generation = useRef(0);

  // Pre-warm a sidecar session when the panel mounts; release on unmount if unused
  useEffect(() => {
    let canceled = false;
    warmUtilitySession()
      .then((token) => {
        if (canceled) {
          releaseUtilitySession(token).catch(() => {});
        } else {
          sessionTokenRef.current = token;
        }
      })
      .catch(() => {}); // non-fatal — job creation works without a pre-warmed session
    return () => {
      canceled = true;
      const token = sessionTokenRef.current;
      if (token && !jobCreatedRef.current) {
        releaseUtilitySession(token).catch(() => {});
      }
    };
  }, []);

  // Resolve the active SDK — default to what the store says once it's loaded
  const activeSdk = sdk ?? defaultSdk ?? "copilot";
  const effectiveCredentialId = activeSdk === "copilot" ? copilotCredentialId : null;
  const models = effectiveCredentialId ? accountModels : modelsBySdk[activeSdk] ?? [];
  // Show loading only while SDKs are fetching OR while this SDK's model list is actively fetching.
  // Avoids "stuck loading" if the SDK fetch fails (defaultSdk stays null) or if models were never
  // requested for this SDK (modelsLoadingBySdk entry is undefined → falsy → not loading).
  const modelsLoading = effectiveCredentialId ? accountModelsLoading : sdksLoading || modelsLoadingBySdk[activeSdk] === true;

  useEffect(() => {
    fetchCredentials().then((result) => {
      setCopilotCredentials(result.credentials.filter((credential) => credential.provider === "copilot"));
    }).catch(() => toast.error("Could not load Copilot credentials"));
  }, []);

  useEffect(() => {
    suggestedNamesRef.current = null;
    setModel(null);
    setAccountModels([]);
    setAccountModelsError(false);
    if (!effectiveCredentialId) return;
    let cancelled = false;
    setAccountModelsLoading(true);
    fetchModels("copilot", effectiveCredentialId).then((items) => {
      if (cancelled) return;
      setAccountModels(items.filter((item) => item.id).map((item) => ({
        value: String(item.id), label: String(item.name ?? item.id),
      })));
    }).catch(() => {
      if (!cancelled) {
        setAccountModelsError(true);
        toast.error("Model discovery failed for the selected Copilot credential. No ambient fallback.");
      }
    }).finally(() => { if (!cancelled) setAccountModelsLoading(false); });
    return () => { cancelled = true; };
  }, [effectiveCredentialId]);

  // Sync the selected model whenever the active SDK's model list becomes available
  useEffect(() => {
    if (effectiveCredentialId) return;
    const sdkModels = modelsBySdk[activeSdk];
    if (sdkModels === undefined) return;
    setModel((prev) => {
      if (prev && sdkModels.some((m) => m.value === prev)) return prev;
      return defaultModelBySdk[activeSdk] ?? null;
    });
  }, [activeSdk, modelsBySdk, defaultModelBySdk, effectiveCredentialId]);

  useEffect(() => {
    let cancelled = false;
    fetchPolicySettings()
      .then((policy) => {
        if (cancelled) return;
        const p = policy.config.preset;
        if (p === "autonomous" || p === "supervised" || p === "locked") {
          setPreset(p);
        }
        setSettingsLoaded(true);
      })
      .catch(() => {
        if (cancelled) return;
        toast.error("Failed to load policy settings");
        setSettingsLoaded(true); // fall back to hardcoded defaults so the form is usable
      });
    fetchProjects()
      .then((r) => {
        if (cancelled) return;
        const usable = r.items.filter((project) => project.repoPaths.length > 0);
        // A deep link may name the Project directly, or only a repository that belongs to one.
        const initial =
          usable.find((project) => project.id === requestedProjectId) ??
          (requestedRepo ? usable.find((project) => project.repoPaths.includes(requestedRepo)) : undefined);
        setProjects(usable);
        if (initial) {
          setProjectId(initial.id);
          setRepo(
            initial.repoPaths.length === 1
              ? initial.repoPaths[0]!
              : requestedRepo && initial.repoPaths.includes(requestedRepo) ? requestedRepo : null,
          );
        }
      })
      .catch(() => {
        if (!cancelled) toast.error("Failed to load Projects");
      })
      .finally(() => {
        if (!cancelled) setProjectsLoaded(true);
      });
    return () => { cancelled = true; };
  }, [requestedProjectId, requestedRepo]);

  useEffect(() => {
    if (branchEdited) return;
    if (branchDebounceRef.current) clearTimeout(branchDebounceRef.current);
    if (!prompt.trim()) {
      setBranch("");
      suggestedNamesRef.current = null;
      return;
    }
    let cancelled = false;
    branchDebounceRef.current = setTimeout(() => {
      setBranchSuggesting(true);
      suggestNames(prompt, effectiveCredentialId ?? undefined)
        .then((names) => {
          if (!cancelled) {
            setBranch(names.branchName);
            suggestedNamesRef.current = { prompt, title: names.title, description: names.description, worktreeName: names.worktreeName };
          }
        })
        .catch(() => {
          // silently ignore — user can type a branch name manually
          if (!cancelled) suggestedNamesRef.current = null;
        })
        .finally(() => { if (!cancelled) setBranchSuggesting(false); });
    }, 800);
    return () => {
      cancelled = true;
      if (branchDebounceRef.current) clearTimeout(branchDebounceRef.current);
    };
  }, [prompt, branchEdited, effectiveCredentialId]);

  useEffect(() => {
    if (!repo || baseRefEdited) return;
    let cancelled = false;
    fetchRepoDetail(repo)
      .then((detail) => {
        if (!cancelled) setBaseRef((detail.currentBranch !== "HEAD" ? detail.currentBranch : null) ?? detail.baseBranch ?? "");
      })
      .catch(() => {
        toast.warning("Could not fetch repo details — set Base Reference manually if needed.");
      });
    return () => { cancelled = true; };
  }, [repo, baseRefEdited]);

  const handleSdkChange = useCallback((newSdk: string | null) => {
    const resolved = newSdk ?? defaultSdk ?? activeSdk;
    setSdk(resolved);
    setModel(null);
    loadModelsForSdk(resolved);
  }, [defaultSdk, activeSdk, loadModelsForSdk]);

  // Pre-launch model hint — show avg cost/duration for selected model + repo
  const [modelHint, setModelHint] = useState<string | null>(null);
  useEffect(() => {
    if (!model || !repo) { setModelHint(null); return; }
    let cancelled = false;
    fetchModelComparison(30, repo)
      .then((data) => {
        if (cancelled) return;
        const row = data.models.find((m) => m.model === model);
        if (row && row.jobCount >= 3 && row.avgCost != null && row.avgCost >= 0.01) {
          const cost = row.avgCost < 1 ? `$${row.avgCost.toFixed(3)}` : `$${row.avgCost.toFixed(2)}`;
          const mins = Math.round(row.avgDurationMs / 60_000);
          const time = mins < 1 ? `${Math.round(row.avgDurationMs / 1000)}s` : `${mins}m`;
          setModelHint(`Avg ${cost}/job, ${time} — based on ${row.jobCount} recent jobs in this repo`);
        } else {
          setModelHint(null);
        }
      })
      .catch(() => { if (!cancelled) setModelHint(null); });
    return () => { cancelled = true; };
  }, [model, repo]);

  const selectedProject = projects.find((project) => project.id === projectId) ?? null;
  const selectedProjectId = selectedProject?.id ?? null;
  const projectItems = projects.map((project) => ({
    value: project.id,
    label: project.name,
    description: project.repoPaths.length === 1
      ? pathBasename(project.repoPaths[0]!) || project.repoPaths[0]
      : `${project.repoPaths.length} repositories`,
  }));
  const repoItems = (selectedProject?.repoPaths ?? []).map((path) => ({
    value: path,
    label: pathBasename(path) || path,
    description: path,
  }));
  const multiRepoProject = (selectedProject?.repoPaths.length ?? 0) > 1;
  const formIdentity = JSON.stringify([repo, prompt, selectedProjectId, preset, modeOverride, activeSdk, effectiveCredentialId, model, customRecipe, recipeSelection, activeProfile?.id]);
  useLayoutEffect(() => {
    generation.current += 1;
    return () => { generation.current += 1; };
  }, [formIdentity]);

  const validateField = useCallback((field: string, value: string) => {
    setErrors(prev => {
      const next = { ...prev };
      if (field === "prompt" && !value.trim()) {
        next.prompt = "A prompt is required";
      } else {
        delete next[field];
      }
      return next;
    });
  }, []);

  const handleSubmit = useCallback(async () => {
    if (!selectedProjectId || !repo || !prompt.trim() || (customRecipe && !recipeSelection) || voiceState !== "idle" || submittingRef.current || (effectiveCredentialId && (accountModelsLoading || accountModelsError))) return;
    submittingRef.current = true;
    const operationGeneration = generation.current;
    const isCurrent = () => generation.current === operationGeneration;
    setSubmitting(true);
    try {
      // Ensure LLM naming is available before submitting.
      // If suggest-names hasn't returned yet, call it now and wait.
      let cached = suggestedNamesRef.current?.prompt === prompt ? suggestedNamesRef.current : null;
      if (!cached) {
        try {
          const names = await suggestNames(prompt, effectiveCredentialId ?? undefined);
          if (!isCurrent()) return;
          cached = { prompt, title: names.title, description: names.description, worktreeName: names.worktreeName };
          suggestedNamesRef.current = cached;
          if (!branchEdited) setBranch(names.branchName);
        } catch {
          toast.error("Failed to generate job name — please try again");
          return;
        }
      }
      if (!isCurrent()) return;
      const result = await createJob({
        repo,
        prompt: prompt.trim(),
        baseRef: baseRef || undefined,
        branch: branch || undefined,
        title: cached.title,
        description: cached.description,
        worktreeName: cached.worktreeName,
        preset: preset,
        model: model || undefined,
        sdk: activeSdk !== defaultSdk ? activeSdk : undefined,
        copilotCredentialId: effectiveCredentialId ?? undefined,
        sessionToken: sessionTokenRef.current ?? undefined,
        projectId: selectedProjectId,
        // A workflow carries its own per-step agent policy, so it excludes the profile and mode.
        ...(customRecipe && recipeSelection
          ? { workflow: recipeSelection }
          : { profileId: activeProfile?.id, ...(modeOverride && { mode: modeOverride }) }),
      });
      jobCreatedRef.current = true;
      toast.success(`Job ${result.id} created`);
      if (isCurrent()) navigate(`/jobs/${result.id}`);
    } catch (e) {
      if (isCurrent()) toast.error(String(e));
    } finally {
      submittingRef.current = false;
      setSubmitting(false);
    }
  }, [repo, prompt, voiceState, baseRef, branch, branchEdited, model, navigate, preset, modeOverride, activeSdk, defaultSdk, selectedProjectId, effectiveCredentialId, accountModelsLoading, accountModelsError, customRecipe, recipeSelection, activeProfile]);

  const enabledSdks = sdks.filter((s) => s.enabled);
  const showSdkSelector = enabledSdks.length > 1;
  const currentSdkInfo = sdks.find((s) => s.id === activeSdk);
  const sdkNotReady = currentSdkInfo && currentSdkInfo.status !== "ready"
    && !(effectiveCredentialId && currentSdkInfo.status === "not_configured");
  const createRequirements = [
    !selectedProjectId && "choose a project",
    !!selectedProjectId && !repo && "choose which repository in the project to change",
    !prompt.trim() && "enter a prompt",
    customRecipe && !recipeSelection && (showAdvanced ? "finish choosing the workflow" : "finish choosing the workflow in Advanced options"),
    voiceState === "recording" && "stop voice recording",
    voiceState === "transcribing" && "wait for voice transcription",
    !!effectiveCredentialId && accountModelsLoading && "wait for account models to load",
    !!effectiveCredentialId && accountModelsError && "choose an available account",
    !!sdkNotReady && "set up the selected agent",
  ].filter((r): r is string => typeof r === "string");

  return (
    <div className="max-w-3xl mx-auto">
      <h3 className="text-lg font-semibold text-foreground mb-4">New Job</h3>

      <div className="rounded-lg border border-border bg-card p-5">
        <fieldset disabled={submitting} className="flex min-w-0 flex-col gap-4">
          <div className="flex flex-col gap-2 sm:flex-row sm:items-end sm:gap-2">
            <Combobox
              label="Project"
              placeholder="Choose a project…"
              items={projectItems}
              value={projectId}
              onChange={(nextId) => {
                if (nextId === projectId) return;
                const next = projects.find((project) => project.id === nextId);
                setProjectId(nextId);
                setRepo(next?.repoPaths.length === 1 ? next.repoPaths[0]! : null);
                setBaseRef("");
                setBaseRefEdited(false);
              }}
              className="flex-1"
            />
            {multiRepoProject && (
              <Combobox
                label="Repository"
                placeholder="Choose a repository…"
                items={repoItems}
                value={repo}
                onChange={(newRepo) => {
                  setRepo(newRepo);
                  setBaseRef("");
                  setBaseRefEdited(false);
                }}
                className="flex-1"
              />
            )}
          </div>
          {projectsLoaded && projects.length === 0 && (
            <p className="text-xs text-muted-foreground">
              No projects yet. <Link to="/projects" className="underline">Create a project</Link> to start a job.
            </p>
          )}

          <PromptWithVoice
            value={prompt}
            onChange={setPrompt}
            error={errors.prompt}
            onStateChange={setVoiceState}
            onBlur={(e) => validateField("prompt", e.target.value)}
            onKeyDown={(e) => {
              if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
                e.preventDefault();
                handleSubmit();
              }
            }}
          />

          <div className="flex flex-col gap-1.5">
            <Label>Preset</Label>
            <div className={`flex gap-2 transition-opacity ${!settingsLoaded ? "opacity-50 pointer-events-none" : ""}`}>
              {(
                [
                  { value: "autonomous" as const, label: "Autonomous", tip: "Network actions need approval. Everything else runs." },
                  { value: "supervised" as const, label: "Supervised", tip: "Network and irreversible actions need approval. Reversible local-only actions run." },
                  { value: "locked" as const, label: "Locked", tip: "Reversible local-only actions run with a rollback snapshot. Everything else needs approval." },
                ]
              ).map(({ value, label, tip }) => (
                <Tooltip key={value} content={tip}>
                  <button
                    type="button"
                    onClick={() => setPreset(value)}
                    className={`flex-1 rounded-md border px-3 py-1.5 sm:py-1.5 min-h-[44px] sm:min-h-0 text-xs font-medium transition-colors ${
                      preset === value
                        ? "border-primary bg-primary text-primary-foreground"
                        : "border-border bg-transparent text-muted-foreground hover:text-foreground hover:border-foreground/40"
                    }`}
                  >
                    {label}
                  </button>
                </Tooltip>
              ))}
            </div>
            <p className="text-xs text-muted-foreground leading-snug">
              {preset === "autonomous" && "Network actions need approval. Everything else runs."}
              {preset === "supervised" && "Network and irreversible actions need approval. Reversible local-only actions run."}
              {preset === "locked" && "Reversible local-only actions run with a rollback snapshot. Everything else needs approval."}
            </p>
          </div>

          <div className="flex flex-col gap-1.5">
            <div className="flex items-center justify-between">
              <Label>Profile</Label>
              <Link to="/settings/profiles" className="text-xs text-muted-foreground hover:text-foreground">
                More…
              </Link>
            </div>
            <Combobox
              ariaLabel="Profile"
              placeholder="Select profile…"
              disabled={customRecipe}
              items={launchProfiles.map((p) => ({
                value: p.id,
                label: p.name,
                disabled: !p.available,
                description: p.unavailableReason || p.description,
              }))}
              value={activeProfile?.id ?? null}
              onChange={(id) => {
                const next = launchProfiles.find((p) => p.id === id);
                if (next) selectProfile(next);
              }}
            />
            {customRecipe
              ? <p className="text-xs text-muted-foreground leading-snug">Not used: the chosen workflow sets each step's agent.</p>
              : activeProfile && (activeProfile.available
                ? <p className="text-xs text-muted-foreground leading-snug">{activeProfile.description}</p>
                : <p role="alert" className="text-xs text-destructive leading-snug">{activeProfile.unavailableReason || "This profile is unavailable."}</p>)}
          </div>

          <div className="flex flex-col gap-1.5">
            <Label>Execution Mode</Label>
            <div className="flex gap-2">
              {(
                [
                  { value: "standard" as const, label: "Standard", tip: "The agent works through the change on its own." },
                  { value: "plan" as const, label: "Plan First", tip: "You approve the exact plan before implementation starts." },
                ]
              ).map(({ value, label, tip }) => (
                <Tooltip key={value} content={tip}>
                  <button
                    type="button"
                    disabled={customRecipe}
                    aria-pressed={!customRecipe && mode === value}
                    onClick={() => setModeOverride(value)}
                    className={`flex-1 rounded-md border px-3 py-1.5 sm:py-1.5 min-h-[44px] sm:min-h-0 text-xs font-medium transition-colors disabled:opacity-40 ${
                      mode === value
                        ? "border-primary bg-primary text-primary-foreground"
                        : "border-border bg-transparent text-muted-foreground hover:text-foreground hover:border-foreground/40"
                    }`}
                  >
                    {label}
                  </button>
                </Tooltip>
              ))}
            </div>
            <p className="text-xs text-muted-foreground leading-snug">
              {customRecipe
                ? "Not used: the chosen workflow controls planning and approvals."
                : mode === "standard"
                  ? "The agent gathers context, then implements."
                  : "You approve the exact plan before implementation starts."}
            </p>
          </div>

          {showSdkSelector && (
            <Combobox
              label="Agent SDK"
              placeholder="Select SDK…"
              items={enabledSdks.map((s) => ({
                value: s.id,
                label: s.name,
                disabled: s.status !== "ready",
                description: sdkStatusDescription(s),
              }))}
              value={activeSdk}
              onChange={handleSdkChange}
            />
          )}
          {activeSdk === "copilot" && (copilotCredentials.length > 0 || copilotCredentialId) && (
            <div className="space-y-1.5">
              <Label htmlFor="copilot-inference-account">Copilot inference account</Label>
              <select
                id="copilot-inference-account"
                value={copilotCredentialId ?? ""}
                onChange={(event) => setCopilotCredentialId(event.target.value || null)}
                className="h-9 w-full rounded-md border border-input bg-background px-3 text-sm shadow-sm focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
              >
                <option value="">Ambient Copilot login</option>
                {copilotCredentials.map((credential) => (
                  <option key={credential.id} value={credential.id}>{credential.label}</option>
                ))}
              </select>
              <p className="text-xs text-muted-foreground">
                Register encrypted credentials in Settings &gt; Integrations. Labels are not verified billing identities.
                Selection is fixed for this job and its helpers. Git and gh authentication stay unchanged.
              </p>
              {accountModelsError && <p role="alert" className="text-xs text-destructive">Selected account unavailable. No ambient fallback.</p>}
            </div>
          )}

          {sdkNotReady && (
            <p className="text-xs text-amber-600 dark:text-amber-400 -mt-1">
              {currentSdkInfo.hint || `${currentSdkInfo.name} is not authenticated.`}
            </p>
          )}

          <Combobox
            label="Model"
            placeholder={modelsLoading ? "Loading…" : models.length === 0 ? "No models available" : "Select model…"}
            items={models}
            value={model}
            onChange={setModel}
          />
          {modelHint && (
            <p className="text-[0.75rem] text-muted-foreground -mt-1">{modelHint}</p>
          )}

          <hr className="border-border" />

          <button
            type="button"
            onClick={() => setShowAdvanced(!showAdvanced)}
            aria-expanded={showAdvanced}
            className="flex items-center gap-1.5 text-xs text-muted-foreground hover:text-foreground transition-colors w-fit"
          >
            {showAdvanced ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
            Advanced options
          </button>

          <div hidden={!showAdvanced}>
            <RecipeLaunchPicker onChange={setRecipeSelection} onCustomChange={setCustomRecipe} />
          </div>

          {showAdvanced && (
            <div className="flex flex-col gap-3">
              <div className="flex flex-col gap-1.5">
                <Tooltip content="The branch or commit to base the agent's work on (defaults to the repo's current HEAD)">
                  <Label className="cursor-help w-fit">Base Reference</Label>
                </Tooltip>
                <Input
                  placeholder="e.g., main"
                  value={baseRef}
                  onChange={(e) => {
                    setBaseRef(e.currentTarget.value);
                    setBaseRefEdited(true);
                  }}
                />
              </div>
              <div className="flex flex-col gap-1.5">
                <Tooltip content="Name for the working branch the agent creates — auto-generated from your prompt if left empty">
                  <Label className="cursor-help w-fit">Branch Name</Label>
                </Tooltip>
                <div className="relative">
                  <Input
                    placeholder={branchSuggesting ? "Generating…" : "Auto-generated if empty"}
                    value={branch}
                    onChange={(e) => {
                      setBranch(e.currentTarget.value);
                      setBranchEdited(true);
                    }}
                  />
                </div>
              </div>

              <hr className="border-border" />

              <SidecarPicker
                selected={selectedSidecars}
                onSelectionChange={setSelectedSidecars}
                onInlineDefinitions={setInlineSidecars}
                inlineDefinitions={inlineSidecars}
              />

            </div>
          )}

          {!submitting && createRequirements.length > 0 && (
            <p id="create-job-requirements" className="text-xs text-muted-foreground text-right" data-testid="create-job-requirements">
              {`To create a job, ${createRequirements.join(", ")}.`}
            </p>
          )}

          <div className="flex justify-end gap-2 mt-1">
            <Button variant="ghost" onClick={() => navigate("/")}>
              Cancel
            </Button>
            <Button
              disabled={createRequirements.length > 0}
              loading={submitting}
              aria-describedby={!submitting && createRequirements.length > 0 ? "create-job-requirements" : undefined}
              onClick={handleSubmit}
            >
              <PlaneTakeoff size={16} />
              {submitting && !suggestedNamesRef.current ? "Naming…" : "Create Job"}
            </Button>
          </div>
        </fieldset>
      </div>
    </div>
  );
}
