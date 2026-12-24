import { useCallback, useEffect, useRef, useState } from "react";
import { useParams, Link, useNavigate } from "react-router-dom";
import { ExternalLink, FolderOpen, GitBranch, Globe, Plus, Trash2 } from "lucide-react";
import { useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import {
  fetchProject,
  fetchRepoDetail,
  fetchTrackerLinks,
  fetchCredentials,
  createTrackerLink,
  detachTrackerLink,
  updateProject,
  deleteProject,
  openRepoFolder,
} from "../api/client";
import type { Credential } from "../api/client";
import type { ProjectResponse, RepoDetailResponse, TrackerLinkResponse } from "../api/types";
import { Spinner } from "./ui/spinner";
import { Button } from "./ui/button";
import { Input } from "./ui/input";
import { ConfirmDialog } from "./ui/confirm-dialog";
import { useUpsertProject } from "../hooks/useProjects";
import { pathBasename } from "../lib/paths";
import { PROJECTS_QUERY_KEY } from "../lib/queryKeys";
import { DirectoryField } from "./DirectoryField";
import { PlainEnglishPolicies } from "./PlainEnglishPolicies";

/** Turns a git remote (https, ssh:// or scp-style git@host:owner/repo) into a browsable https URL. */
export function remoteWebUrl(remote: string): string | null {
  const trimmed = remote.trim();
  let url: string | null = null;
  const scp = /^[\w.-]+@([^:/]+):(.+)$/.exec(trimmed);
  if (scp) {
    url = `https://${scp[1]}/${scp[2]}`;
  } else {
    try {
      const parsed = new URL(trimmed);
      if (!["http:", "https:", "ssh:", "git:"].includes(parsed.protocol)) return null;
      url = `https://${parsed.hostname}${parsed.pathname}`;
    } catch {
      return null;
    }
  }
  return url.replace(/\.git$/, "").replace(/\/$/, "");
}

async function openInFileExplorer(path: string) {
  try {
    await openRepoFolder(path);
  } catch (error) {
    toast.error(`Could not open the folder: ${String(error)}`);
  }
}

export function RepoSettings() {
  const { projectId, repoPath } = useParams<{ projectId: string; repoPath?: string }>();
  const upsertProject = useUpsertProject();
  const navigate = useNavigate();
  const queryClient = useQueryClient();

  const [loading, setLoading] = useState(true);
  const [detail, setDetail] = useState<RepoDetailResponse | null>(null);
  const [project, setProject] = useState<ProjectResponse | null>(null);
  const [projectName, setProjectName] = useState("");
  const [repoPaths, setRepoPaths] = useState<string[]>([]);
  const [trackerLinks, setTrackerLinks] = useState<TrackerLinkResponse[]>([]);
  const [credentials, setCredentials] = useState<Credential[]>([]);
  const [selectedCredentialId, setSelectedCredentialId] = useState("");
  const [externalRef, setExternalRef] = useState("");
  const [newRepoPath, setNewRepoPath] = useState("");
  const [saving, setSaving] = useState(false);
  const [addingRepo, setAddingRepo] = useState(false);
  const [attachingTracker, setAttachingTracker] = useState(false);
  const [repoToRemove, setRepoToRemove] = useState<string | null>(null);
  const [deleteConfirmOpen, setDeleteConfirmOpen] = useState(false);
  const [trackerLinkToDetach, setTrackerLinkToDetach] = useState<TrackerLinkResponse | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const loadGeneration = useRef(0);
  const currentProjectId = useRef(projectId);
  currentProjectId.current = projectId;

  const load = useCallback(async (generation: number) => {
    if (!projectId) return;
    setLoading(true);
    setLoadError(null);
    setProject(null);
    setDetail(null);
    setProjectName("");
    setRepoPaths([]);
    setTrackerLinks([]);
    setCredentials([]);
    setSelectedCredentialId("");
    try {
      const [proj, credentialsResp] = await Promise.all([
        fetchProject(projectId),
        fetchCredentials(),
      ]);
      if (generation !== loadGeneration.current) return;
      const nextCredentials = (credentialsResp.credentials ?? []).filter(
        ({ provider }) => provider === "github" || provider === "jira" || provider === "azure_devops",
      );
      setCredentials(nextCredentials);
      setSelectedCredentialId((current) => current || nextCredentials[0]?.id || "");
      setProject(proj);
      setProjectName(proj.name);
      setRepoPaths(proj.repoPaths);
      const [repoDetail, trackerResp] = await Promise.all([
        repoPath && proj.repoPaths.includes(repoPath) ? fetchRepoDetail(repoPath) : Promise.resolve(null),
        fetchTrackerLinks(proj.id),
      ]);
      if (generation !== loadGeneration.current) return;
      setDetail(repoDetail);
      setTrackerLinks(trackerResp.trackerLinks ?? []);
    } catch {
      if (generation !== loadGeneration.current) return;
      setProject(null);
      setDetail(null);
      setProjectName("");
      setRepoPaths([]);
      setTrackerLinks([]);
      setCredentials([]);
      setSelectedCredentialId("");
      setLoadError("Project details could not be loaded. Check the Project ID and try again.");
      toast.error("Failed to load Project details");
    } finally {
      if (generation === loadGeneration.current) setLoading(false);
    }
  }, [projectId, repoPath]);

  useEffect(() => {
    const generation = ++loadGeneration.current;
    void load(generation);
    return () => { loadGeneration.current += 1; };
  }, [load]);

  const applyUpdated = useCallback((updated: ProjectResponse) => {
    setProject(updated);
    setProjectName(updated.name);
    setRepoPaths(updated.repoPaths);
    upsertProject(updated);
  }, [upsertProject]);

  const saveName = useCallback(async () => {
    if (!project || project.id !== projectId) return;
    const savingProjectId = project.id;
    const trimmedName = projectName.trim();
    if (!trimmedName) {
      toast.error("Give the Project a name.");
      return;
    }
    setSaving(true);
    try {
      const updated = await updateProject(project.id, { name: trimmedName });
      if (currentProjectId.current !== savingProjectId) return;
      applyUpdated(updated);
      toast.success("Project renamed");
    } catch (error) {
      toast.error(String(error));
    } finally {
      setSaving(false);
    }
  }, [applyUpdated, project, projectId, projectName]);

  const addRepository = useCallback(async () => {
    if (!project) return;
    const trimmed = newRepoPath.trim();
    if (!trimmed) {
      toast.error("Choose a repository folder first.");
      return;
    }
    if (project.repoPaths.includes(trimmed)) {
      toast.error("That repository is already in this Project.");
      return;
    }
    setAddingRepo(true);
    try {
      const updated = await updateProject(project.id, {
        repoPaths: [...project.repoPaths, trimmed],
        confirmRepoRemoval: false,
      });
      applyUpdated(updated);
      setNewRepoPath("");
      toast.success(`Added ${pathBasename(trimmed)}`);
    } catch (error) {
      toast.error(String(error));
    } finally {
      setAddingRepo(false);
    }
  }, [applyUpdated, newRepoPath, project]);

  const confirmRemoveRepository = useCallback(async () => {
    if (!project || !repoToRemove) return;
    try {
      const updated = await updateProject(project.id, {
        repoPaths: project.repoPaths.filter((path) => path !== repoToRemove),
        confirmRepoRemoval: true,
      });
      applyUpdated(updated);
      toast.success(`Removed ${pathBasename(repoToRemove)}`);
      setRepoToRemove(null);
      if (repoPath === repoToRemove) {
        navigate(`/projects/id/${encodeURIComponent(project.id)}/settings`, { replace: true });
      }
    } catch (error) {
      toast.error(String(error));
      throw error;
    }
  }, [applyUpdated, navigate, project, repoPath, repoToRemove]);

  const confirmDeleteProject = useCallback(async () => {
    if (!project) return;
    try {
      await deleteProject(project.id);
      queryClient.setQueryData<ProjectResponse[]>(PROJECTS_QUERY_KEY, (current = []) =>
        current.filter((item) => item.id !== project.id));
      void queryClient.invalidateQueries({ queryKey: PROJECTS_QUERY_KEY });
      toast.success(`Deleted ${project.name}`);
      navigate("/projects", { replace: true });
    } catch (error) {
      toast.error(String(error));
      throw error;
    }
  }, [navigate, project, queryClient]);

  const credentialMap = Object.fromEntries(credentials.map((credential) => [credential.id, credential]));

  const attachTrackerLink = useCallback(async () => {
    if (!project || !selectedCredentialId.trim() || !externalRef.trim()) {
      toast.error("Choose a credential and enter a board or project reference.");
      return;
    }
    setAttachingTracker(true);
    try {
      await createTrackerLink(project.id, {
        credentialId: selectedCredentialId,
        externalRef: externalRef.trim(),
      });
      setExternalRef("");
      const trackerResp = await fetchTrackerLinks(project.id);
      setTrackerLinks(trackerResp.trackerLinks ?? []);
      toast.success("Board link attached");
    } catch (error) {
      toast.error(String(error));
    } finally {
      setAttachingTracker(false);
    }
  }, [externalRef, project, selectedCredentialId]);

  const confirmDetachTrackerLink = useCallback(async () => {
    if (!project || !trackerLinkToDetach) return;
    try {
      await detachTrackerLink(project.id, trackerLinkToDetach.id);
      setTrackerLinks((links) => links.filter((link) => link.id !== trackerLinkToDetach.id));
      setTrackerLinkToDetach(null);
      toast.success("Board link detached");
    } catch (error) {
      toast.error(String(error));
      throw error;
    }
  }, [project, trackerLinkToDetach]);

  if (loading) {
    return (
      <div className="flex items-center justify-center h-64">
        <Spinner size="lg" />
      </div>
    );
  }

  if (loadError) {
    return (
      <div role="alert" className="max-w-4xl rounded-lg border border-red-500/40 bg-card p-8 text-center">
        <h2 className="text-lg font-semibold">Unable to load Project settings</h2>
        <p className="mt-2 text-sm text-muted-foreground">{loadError}</p>
      </div>
    );
  }

  return (
    <div className="max-w-4xl space-y-5">
      {!project ? (
        <div className="rounded-lg border border-border bg-card p-8 text-center text-muted-foreground">
          Project details unavailable
        </div>
      ) : (
        <div className="space-y-4">
          <div className="rounded-lg border border-border bg-card p-5 space-y-5">
            <h3 className="text-sm font-semibold">Project</h3>

            <form
              className="space-y-2"
              onSubmit={(event) => { event.preventDefault(); void saveName(); }}
            >
              <label htmlFor="project-name" className="text-xs text-muted-foreground">Name</label>
              <div className="flex gap-2">
                <Input
                  id="project-name"
                  value={projectName}
                  onChange={(event) => setProjectName(event.target.value)}
                  placeholder="Project name"
                />
                <Button
                  type="submit"
                  size="sm"
                  loading={saving}
                  disabled={projectName.trim() === project.name}
                >
                  Rename
                </Button>
              </div>
            </form>

            <div className="space-y-2">
              <div className="flex items-center justify-between gap-2">
                <span className="text-xs text-muted-foreground">Repositories</span>
                <span className="text-xs text-muted-foreground">{repoPaths.length} total</span>
              </div>
              <ul className="divide-y divide-border rounded-md border border-border">
                {repoPaths.map((path) => (
                  <li key={path} className="flex items-center gap-2 px-3 py-2">
                    <div className="min-w-0 flex-1">
                      <Link
                        to={`/projects/id/${encodeURIComponent(project.id)}/repos/${encodeURIComponent(path)}/settings`}
                        className="block truncate text-sm font-medium hover:underline"
                        title="Open repository details"
                      >
                        {pathBasename(path)}
                      </Link>
                      <p className="truncate font-mono text-xs text-muted-foreground" title={path}>{path}</p>
                    </div>
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      aria-label={`Open ${pathBasename(path)} in file explorer`}
                      title="Open in file explorer"
                      onClick={() => void openInFileExplorer(path)}
                    >
                      <FolderOpen size={14} />
                    </Button>
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      aria-label={`Remove ${pathBasename(path)}`}
                      disabled={repoPaths.length === 1}
                      title={repoPaths.length === 1 ? "A Project needs at least one repository" : "Remove from Project"}
                      onClick={() => setRepoToRemove(path)}
                    >
                      <Trash2 size={14} />
                    </Button>
                  </li>
                ))}
              </ul>
              <div className="flex items-end gap-2 pt-1">
                <div className="min-w-0 flex-1">
                  <DirectoryField label="Add a repository" value={newRepoPath} onChange={setNewRepoPath} />
                </div>
                <Button type="button" variant="secondary" onClick={addRepository} loading={addingRepo}>
                  <Plus size={14} />
                  Add
                </Button>
              </div>
            </div>
          </div>

          <div className="rounded-lg border border-border bg-card p-5 space-y-4">
            <div className="flex items-center justify-between gap-3">
              <h3 className="text-sm font-semibold">Integrations & board sync</h3>
              <Link to="/settings" className="text-xs text-primary hover:underline">Manage integrations</Link>
            </div>

            {credentials.length === 0 ? (
              <div className="space-y-2">
                <p className="text-xs text-muted-foreground">No board or org integrations attached to this Project yet.</p>
                <p className="text-xs text-muted-foreground">
                  Register credentials in Settings → Integrations, then attach their board/project refs here.
                </p>
              </div>
            ) : (
              <div className="space-y-3">
                <div className="grid gap-2 sm:grid-cols-[minmax(0,1fr)_minmax(0,1.3fr)_auto]">
                  <select
                    value={selectedCredentialId}
                    onChange={(event) => setSelectedCredentialId(event.target.value)}
                    className="h-9 rounded-md border border-border bg-background px-2 text-xs text-foreground"
                    aria-label="Select tracker credential"
                  >
                    {credentials.map((credential) => (
                      <option key={credential.id} value={credential.id}>
                        {credential.label}
                      </option>
                    ))}
                  </select>
                  <Input
                    value={externalRef}
                    onChange={(event) => setExternalRef(event.target.value)}
                    placeholder="ORG/project or board ref"
                    aria-label="Board or org ref"
                  />
                  <Button onClick={attachTrackerLink} loading={attachingTracker} className="whitespace-nowrap">
                    <Plus size={12} />
                    Attach
                  </Button>
                </div>
                <div className="text-[0.75rem] text-muted-foreground">
                  Example: <span className="font-mono">acme/project-board</span> or <span className="font-mono">PROJ-42</span>
                </div>
              </div>
            )}

            {trackerLinks.length === 0 ? (
              <p className="text-xs text-muted-foreground">No linked boards or org refs yet.</p>
            ) : (
              <div className="space-y-2">
                {trackerLinks.map((link) => (
                  <div key={link.id} className="rounded-md border border-border bg-background px-3 py-2">
                    <div className="flex items-center justify-between gap-3">
                      <p className="text-xs font-medium">{link.externalRef}</p>
                      <div className="flex items-center gap-2">
                        <span className="text-[0.75rem] text-muted-foreground">
                          {credentialMap[link.credentialId]?.label ?? link.credentialId}
                        </span>
                        <button
                          type="button"
                          aria-label={`Detach ${link.externalRef}`}
                          className="text-muted-foreground hover:text-red-500"
                          onClick={() => setTrackerLinkToDetach(link)}
                        >
                          <Trash2 size={12} />
                        </button>
                      </div>
                    </div>
                    <p className="text-[0.75rem] text-muted-foreground">
                      {link.summary?.lastSyncedAt ? `Last synced ${new Date(link.summary.lastSyncedAt).toLocaleString()}` : "Awaiting sync"}
                    </p>
                  </div>
                ))}
              </div>
            )}
          </div>

          {detail && repoPath && (
            <div className="rounded-lg border border-border bg-card p-5 space-y-4">
              <h3 className="text-sm font-semibold">Repository Information</h3>
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-4 text-sm">
                <div>
                  <p className="text-xs text-muted-foreground mb-1">Folder</p>
                  <button
                    type="button"
                    className="inline-flex items-center gap-1.5 text-left font-mono text-xs text-primary hover:underline"
                    title={`Open ${detail.path} in file explorer`}
                    onClick={() => void openInFileExplorer(detail.path)}
                  >
                    <FolderOpen size={12} className="shrink-0" />
                    <span className="break-all">{detail.path}</span>
                  </button>
                </div>
                {detail.originUrl && (
                  <div>
                    <p className="text-xs text-muted-foreground mb-1 flex items-center gap-1">
                      <Globe size={10} /> Remote
                    </p>
                    {remoteWebUrl(detail.originUrl) ? (
                      <a
                        href={remoteWebUrl(detail.originUrl) ?? undefined}
                        target="_blank"
                        rel="noreferrer"
                        className="inline-flex items-center gap-1.5 font-mono text-xs text-primary hover:underline"
                      >
                        <span className="break-all">{detail.originUrl}</span>
                        <ExternalLink size={12} className="shrink-0" />
                      </a>
                    ) : (
                      <p className="font-mono text-xs text-foreground break-all">{detail.originUrl}</p>
                    )}
                  </div>
                )}
                {detail.baseBranch && (
                  <div>
                    <p className="text-xs text-muted-foreground mb-1 flex items-center gap-1">
                      <GitBranch size={10} /> Default Branch
                    </p>
                    <p className="text-foreground">{detail.baseBranch}</p>
                  </div>
                )}
                {detail.currentBranch && (
                  <div>
                    <p className="text-xs text-muted-foreground mb-1 flex items-center gap-1">
                      <GitBranch size={10} /> Current Branch
                    </p>
                    <p className="text-foreground">{detail.currentBranch}</p>
                  </div>
                )}
                {detail.platform && (
                  <div>
                    <p className="text-xs text-muted-foreground mb-1">Platform</p>
                    <p className="text-foreground capitalize">{detail.platform}</p>
                  </div>
                )}
              </div>
            </div>
          )}

          {detail && repoPath && (
            <div className="rounded-lg border border-border bg-card p-5 space-y-3">
              <h3 className="text-sm font-semibold">Repository Activity</h3>
              <div className="flex items-center gap-3">
                <span className="text-sm text-muted-foreground">
                  {detail?.activeJobCount ?? 0} active jobs using this repository
                </span>
              </div>
            </div>
          )}
          {!repoPath && (
            <PlainEnglishPolicies scope="project" scopeId={project.id} className="rounded-lg border border-border bg-card p-5" />
          )}
          <div className="rounded-lg border border-red-500/40 bg-card p-5 space-y-3">
            <h3 className="text-sm font-semibold">Delete project</h3>
            <p className="text-sm text-muted-foreground">
              Removes this Project from CodePlane. Repository folders on disk are not touched.
              Its finished and archived jobs are deleted with it. Blocked only while a job is still running.
            </p>
            <Button type="button" variant="destructive" onClick={() => setDeleteConfirmOpen(true)}>
              <Trash2 size={14} />
              Delete project
            </Button>
          </div>

          <ConfirmDialog
            open={repoToRemove !== null}
            onClose={() => setRepoToRemove(null)}
            onConfirm={confirmRemoveRepository}
            title={`Remove ${repoToRemove ? pathBasename(repoToRemove) : "repository"} from this Project?`}
            description="The folder on disk is not touched. Removal is blocked while active jobs or planned tasks use this repository."
            confirmLabel="Remove"
          >
            <p className="text-sm text-muted-foreground">Historical Jobs remain in Job History and are never deleted.</p>
          </ConfirmDialog>
          <ConfirmDialog
            open={deleteConfirmOpen}
            onClose={() => setDeleteConfirmOpen(false)}
            onConfirm={confirmDeleteProject}
            title={`Delete ${project.name}?`}
            description="Its finished and archived jobs, planned tasks, board links and catalog settings are deleted. Repository folders on disk are not touched."
            confirmLabel="Delete project"
          />
          <ConfirmDialog
            open={trackerLinkToDetach !== null}
            onClose={() => setTrackerLinkToDetach(null)}
            onConfirm={confirmDetachTrackerLink}
            title="Detach tracker link?"
            description="This removes the TrackerLink from this Project. The global credential remains available."
            confirmLabel="Detach tracker link"
          >
            <p className="text-sm text-muted-foreground">
              {trackerLinkToDetach?.externalRef}
            </p>
          </ConfirmDialog>
        </div>
      )}
    </div>
  );
}
