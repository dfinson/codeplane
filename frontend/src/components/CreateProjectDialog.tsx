import { useCallback, useLayoutEffect, useRef, useState } from "react";
import { FolderGit2, FolderOpen, GitBranch, Link2, Plus, Trash2 } from "lucide-react";
import { toast } from "sonner";
import {
  createProject,
  createRepo,
  pickFolder,
  registerRepo,
  unregisterRepo,
} from "../api/client";
import type { ProjectResponse } from "../api/types";
import { Button } from "./ui/button";
import { Input } from "./ui/input";
import { DirectoryField, isNativePickerUnavailable } from "./DirectoryField";
import { pathBasename } from "../lib/paths";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogDescription,
  DialogBody,
  DialogFooter,
} from "./ui/dialog";

type AddRepoMode = "none" | "existing" | "clone" | "local";

interface CreateProjectDialogProps {
  open: boolean;
  onClose: () => void;
  onCreated: (project: ProjectResponse) => void;
}

function joinPath(parent: string, child: string): string {
  const separator = parent.includes("\\") ? "\\" : "/";
  if (parent.endsWith("/") || parent.endsWith("\\")) return `${parent}${child}`;
  return `${parent}${separator}${child}`;
}

function suggestCloneFolderName(source: string): string {
  const trimmed = source.trim().replace(/[\\/]+$/, "");
  const lastSegment = trimmed.split(/[\\/]/).pop() ?? "repo";
  return lastSegment.endsWith(".git") ? lastSegment.slice(0, -4) : lastSegment;
}

export function CreateProjectDialog({ open, onClose, onCreated }: CreateProjectDialogProps) {
  const [name, setName] = useState("");
  const [repoPaths, setRepoPaths] = useState<string[]>([]);
  const [stagedRepoPaths, setStagedRepoPaths] = useState<string[]>([]);
  const [mode, setMode] = useState<AddRepoMode>("none");
  const [picking, setPicking] = useState(false);
  const [existingRepoPath, setExistingRepoPath] = useState("");
  const [cloneSource, setCloneSource] = useState("");
  const [cloneDestination, setCloneDestination] = useState("");
  const [cloneFolderName, setCloneFolderName] = useState("");
  const [initPath, setInitPath] = useState("");
  const [initName, setInitName] = useState("");
  const [addingRepo, setAddingRepo] = useState(false);
  const [creating, setCreating] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const formGeneration = useRef(0);
  const repoOperation = useRef({ generation: 0, target: "", active: false });
  const repoTarget = JSON.stringify([mode, cloneSource, cloneDestination, cloneFolderName, initPath, initName]);
  const formTarget = JSON.stringify([name, repoPaths]);

  const resetState = useCallback(() => {
    setName("");
    setRepoPaths([]);
    setStagedRepoPaths([]);
    setMode("none");
    setExistingRepoPath("");
    setCloneSource("");
    setCloneDestination("");
    setCloneFolderName("");
    setInitPath("");
    setInitName("");
    setError(null);
  }, []);

  useLayoutEffect(() => {
    formGeneration.current += 1;
    setCreating(false);
    if (open) resetState();
    return () => { formGeneration.current += 1; };
  }, [open, resetState]);

  useLayoutEffect(() => {
    formGeneration.current += 1;
    setCreating(false);
  }, [formTarget]);

  useLayoutEffect(() => {
    repoOperation.current = { generation: repoOperation.current.generation + 1, target: repoTarget, active: false };
    setAddingRepo(false);
    return () => { repoOperation.current.generation += 1; };
  }, [open, repoTarget]);

  const beginRepoOperation = useCallback(() => {
    if (repoOperation.current.active) return null;
    const operation = { generation: repoOperation.current.generation + 1, target: repoTarget, active: true };
    repoOperation.current = operation;
    return { ...operation };
  }, [repoTarget]);

  const currentRepoOperation = useCallback((operation: { generation: number; target: string }) => {
    return repoOperation.current.generation === operation.generation && repoOperation.current.target === operation.target;
  }, []);

  function addRepoPath(path: string) {
    const trimmed = path.trim();
    if (!trimmed) return;
    setRepoPaths((items) => (items.includes(trimmed) ? items : [...items, trimmed]));
    setName((current) => current || pathBasename(trimmed));
  }

  async function compensateRegistrations(paths: string[]) {
    const results = await Promise.allSettled(paths.map((path) => unregisterRepo(path)));
    return paths.filter((_, index) => results[index]?.status === "rejected");
  }

  function removeRepoPath(path: string) {
    setRepoPaths((items) => items.filter((item) => item !== path));
    if (stagedRepoPaths.includes(path)) {
      setStagedRepoPaths((items) => items.filter((item) => item !== path));
      void compensateRegistrations([path]).then((failed) => {
        if (failed.length > 0) toast.error(`Could not undo repository registration for ${pathBasename(path)}.`);
      });
    }
  }

  const handleAddExisting = useCallback(() => {
    if (!existingRepoPath.trim()) {
      setError("Choose a folder to add.");
      return;
    }
    setError(null);
    addRepoPath(existingRepoPath);
    setExistingRepoPath("");
    setMode("none");
  }, [existingRepoPath]);

  const handlePickExisting = useCallback(async () => {
    setPicking(true);
    setError(null);
    try {
      const res = await pickFolder();
      if (!res.path) return;
      if (!res.isGitRepo) {
        setError(`${pathBasename(res.path)} is not a git repository. Pick a repository folder, or use "New empty repository".`);
        return;
      }
      addRepoPath(res.path);
    } catch (err) {
      if (isNativePickerUnavailable(err)) setMode("existing");
      else setError(err instanceof Error ? err.message : "Could not open the folder picker");
    } finally {
      setPicking(false);
    }
  }, []);

  const handleAddViaClone = useCallback(async () => {
    if (!cloneSource.trim()) {
      setError("Enter a repository URL to clone.");
      return;
    }
    if (!cloneDestination.trim()) {
      setError("Choose a local destination for the cloned repository.");
      return;
    }
    const folderName = (cloneFolderName.trim() || suggestCloneFolderName(cloneSource)).trim();
    if (!folderName) {
      setError("Enter a folder name for the cloned repository.");
      return;
    }
    if (folderName === "." || folderName === ".." || /[\\/]/.test(folderName)) {
      setError("Folder name must be a single directory.");
      return;
    }

    const operation = beginRepoOperation();
    if (!operation) return;
    setAddingRepo(true);
    setError(null);
    try {
      const targetPath = joinPath(cloneDestination.trim(), folderName);
      const res = await registerRepo(cloneSource.trim(), targetPath, "clone");
      if (!currentRepoOperation(operation)) {
        if (res.registered) {
          const failed = await compensateRegistrations([res.path]);
          if (failed.length) toast.error(`Could not undo repository registration for ${pathBasename(res.path)}.`);
        }
        toast.info(`Clone completed in ${pathBasename(res.path)}. Files remain, but the changed Project form was not updated.`);
        return;
      }
      addRepoPath(res.path);
      if (res.registered) {
        setStagedRepoPaths((items) => (items.includes(res.path) ? items : [...items, res.path]));
      }
      setCloneSource("");
      setCloneDestination("");
      setCloneFolderName("");
      setMode("none");
    } catch (err) {
      const reason = err instanceof Error ? err.message : "Failed to clone repository";
      if (currentRepoOperation(operation)) setError(reason);
      else toast.error(`Earlier clone request: ${reason}`);
    } finally {
      if (currentRepoOperation(operation)) {
        repoOperation.current.active = false;
        setAddingRepo(false);
      }
    }
  }, [cloneDestination, cloneFolderName, cloneSource, beginRepoOperation, currentRepoOperation]);

  const handleAddViaInit = useCallback(async () => {
    if (!initPath.trim()) {
      setError("Choose a parent directory for the new repository.");
      return;
    }
    const operation = beginRepoOperation();
    if (!operation) return;
    setAddingRepo(true);
    setError(null);
    try {
      const res = await createRepo(initPath.trim(), initName.trim() || undefined);
      if (!currentRepoOperation(operation)) {
        const failed = await compensateRegistrations([res.path]);
        if (failed.length) toast.error(`Could not undo repository registration for ${pathBasename(res.path)}.`);
        toast.info(`Repository created in ${pathBasename(res.path)}. Files remain, but the changed Project form was not updated.`);
        return;
      }
      addRepoPath(res.path);
      setStagedRepoPaths((items) => (items.includes(res.path) ? items : [...items, res.path]));
      setInitPath("");
      setInitName("");
      setMode("none");
    } catch (err) {
      const reason = err instanceof Error ? err.message : "Failed to create repository";
      if (currentRepoOperation(operation)) setError(reason);
      else toast.error(`Earlier repository creation request: ${reason}`);
    } finally {
      if (currentRepoOperation(operation)) {
        repoOperation.current.active = false;
        setAddingRepo(false);
      }
    }
  }, [initName, initPath, beginRepoOperation, currentRepoOperation]);

  const handleCreate = useCallback(async () => {
    if (creating) return;
    const trimmedName = name.trim();
    if (!trimmedName) {
      setError("Project name is required.");
      return;
    }
    if (repoPaths.length === 0) {
      setError("Add at least one repository before creating the Project.");
      return;
    }
    setCreating(true);
    setError(null);
    const generation = ++formGeneration.current;
    try {
      const project = await createProject({ name: trimmedName, repoPaths });
      const cleanupFailures = await compensateRegistrations(stagedRepoPaths);
      if (cleanupFailures.length > 0) {
        toast.error(
          `Project saved, but standalone repository registration remains for: ${cleanupFailures.join(", ")}`,
        );
      }
      if (formGeneration.current !== generation) {
        toast.info(`Project "${project.name}" was created. The current form was not changed.`);
        return;
      }
      setStagedRepoPaths([]);
      onCreated(project);
      onClose();
    } catch (err) {
      const failed = await compensateRegistrations(stagedRepoPaths);
      const reason = err instanceof Error ? err.message : "Failed to create Project";
      const retained = stagedRepoPaths.length > 0
        ? ` Repository files remain at: ${stagedRepoPaths.join(", ")}. Remove them manually if unwanted.`
        : "";
      const rollback = failed.length > 0
        ? ` Registration rollback also failed for: ${failed.join(", ")}.`
        : "";
      if (formGeneration.current === generation) {
        setStagedRepoPaths([]);
        setError(`${reason}.${retained}${rollback}`);
      } else {
        toast.error(`Earlier Project creation request: ${reason}.${retained}${rollback}`);
      }
    } finally {
      if (formGeneration.current === generation) setCreating(false);
    }
  }, [name, repoPaths, stagedRepoPaths, onCreated, onClose, creating]);

  const handleClose = useCallback(async () => {
    const generation = ++formGeneration.current;
    repoOperation.current.generation += 1;
    setStagedRepoPaths([]);
    if (stagedRepoPaths.length > 0) {
      const failed = await compensateRegistrations(stagedRepoPaths);
      if (failed.length > 0) {
        toast.error(`Could not undo repository registration for: ${failed.join(", ")}`);
      }
      toast.info(`Repository files remain at: ${stagedRepoPaths.join(", ")}`);
    }
    if (formGeneration.current === generation) onClose();
  }, [onClose, stagedRepoPaths]);

  return (
    <Dialog open={open} onOpenChange={(o) => !o && !creating && !addingRepo && void handleClose()}>
      <DialogContent className="max-w-2xl">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <FolderGit2 size={16} className="text-muted-foreground" />
            New Project
          </DialogTitle>
          <DialogDescription>
            Add the repositories you want to work on together. You can add more later.
          </DialogDescription>
        </DialogHeader>

        <DialogBody className="space-y-5">
          <div className="space-y-1.5">
            <label htmlFor="create-project-name" className="text-xs text-muted-foreground">
              Project name
            </label>
            <Input
              id="create-project-name"
              value={name}
              onChange={(event) => setName(event.target.value)}
              placeholder="Filled in from the first repository"
            />
          </div>

          <div className="space-y-2">
            <div className="flex items-center justify-between gap-2">
              <span className="text-xs text-muted-foreground">Repositories</span>
              <span className="text-[0.75rem] text-muted-foreground">{repoPaths.length} added</span>
            </div>
            {repoPaths.length === 0 ? (
              <p className="rounded-md border border-dashed border-border px-3 py-4 text-center text-xs text-muted-foreground">
                No repositories yet. Add a folder from this computer, clone one, or start a new one.
              </p>
            ) : (
              <ul className="divide-y divide-border rounded-md border border-border">
                {repoPaths.map((path) => (
                  <li key={path} className="flex items-center gap-3 px-3 py-2">
                    <GitBranch size={14} className="shrink-0 text-muted-foreground" />
                    <div className="min-w-0 flex-1">
                      <p className="truncate text-sm font-medium">{pathBasename(path)}</p>
                      <p className="truncate font-mono text-[0.75rem] text-muted-foreground" title={path}>{path}</p>
                    </div>
                    <button
                      type="button"
                      aria-label={`Remove ${pathBasename(path)}`}
                      className="rounded p-1 text-muted-foreground hover:bg-accent hover:text-foreground"
                      onClick={() => removeRepoPath(path)}
                    >
                      <Trash2 size={14} />
                    </button>
                  </li>
                ))}
              </ul>
            )}
            <div className="flex flex-wrap gap-2">
              <Button type="button" variant="secondary" onClick={() => void handlePickExisting()} loading={picking}>
                <FolderOpen size={12} />
                Add existing folder…
              </Button>
              <Button type="button" variant={mode === "clone" ? "secondary" : "outline"} onClick={() => setMode((current) => (current === "clone" ? "none" : "clone"))}>
                <Link2 size={12} />
                Clone from URL
              </Button>
              <Button type="button" variant={mode === "local" ? "secondary" : "outline"} onClick={() => setMode((current) => (current === "local" ? "none" : "local"))}>
                <Plus size={12} />
                New empty repository
              </Button>
            </div>
          </div>

          {mode === "existing" && (
            <div className="space-y-3 rounded-lg border border-border bg-background p-3">
              <p className="text-xs text-muted-foreground">
                The system folder picker is only available on the computer running CodePlane. Type a path or browse here instead.
              </p>
              <DirectoryField label="Repository folder" value={existingRepoPath} onChange={setExistingRepoPath} />
              <Button type="button" variant="secondary" onClick={handleAddExisting}>
                <Plus size={12} />
                Add repository
              </Button>
            </div>
          )}

          {mode === "clone" && (
            <div className="space-y-3 rounded-lg border border-border bg-background p-3">
              <Input
                value={cloneSource}
                onChange={(event) => setCloneSource(event.target.value)}
                placeholder="https://github.com/owner/repo.git"
                aria-label="Repository URL"
              />
              <DirectoryField label="Clone into folder" value={cloneDestination} onChange={setCloneDestination} />
              <Input
                value={cloneFolderName}
                onChange={(event) => setCloneFolderName(event.target.value)}
                placeholder={cloneSource ? `Folder name (default: ${suggestCloneFolderName(cloneSource)})` : "Folder name (optional)"}
                aria-label="Folder name override"
              />
              <Button type="button" variant="secondary" onClick={handleAddViaClone} loading={addingRepo}>
                <Plus size={12} />
                Clone repository
              </Button>
            </div>
          )}

          {mode === "local" && (
            <div className="space-y-3 rounded-lg border border-border bg-background p-3">
              <DirectoryField label="Create inside folder" value={initPath} onChange={setInitPath} />
              <Input
                value={initName}
                onChange={(event) => setInitName(event.target.value)}
                placeholder="Repository name"
                aria-label="Repository name"
              />
              <Button type="button" variant="secondary" onClick={handleAddViaInit} loading={addingRepo}>
                <Plus size={12} />
                Create repository
              </Button>
            </div>
          )}

          {error && <p className="text-sm text-red-500">{error}</p>}
        </DialogBody>

        <DialogFooter>
          <Button variant="ghost" onClick={() => void handleClose()} disabled={creating || addingRepo}>
            Cancel
          </Button>
          <Button onClick={handleCreate} loading={creating}>
            Create Project
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
