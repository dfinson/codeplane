import { useCallback, useState } from "react";
import { FolderOpen, GitBranch } from "lucide-react";
import { browseDirectories, pickFolder } from "../api/client";
import { Button } from "./ui/button";
import { Input } from "./ui/input";

interface BrowseEntry {
  name: string;
  path: string;
  isGitRepo: boolean;
}

interface DirectoryFieldProps {
  label: string;
  value: string;
  onChange: (value: string) => void;
}

/** True when the server refused the native picker because the browser is not
 *  on the machine running CodePlane (remote or mobile use). */
export function isNativePickerUnavailable(err: unknown): boolean {
  return typeof err === "object" && err !== null && (err as { status?: number }).status === 409;
}

export function DirectoryField({ label, value, onChange }: DirectoryFieldProps) {
  const [picking, setPicking] = useState(false);
  const [listerOpen, setListerOpen] = useState(false);
  const [browseParent, setBrowseParent] = useState<string | null>(null);
  const [browseCurrent, setBrowseCurrent] = useState("");
  const [browseItems, setBrowseItems] = useState<BrowseEntry[]>([]);
  const [browseLoading, setBrowseLoading] = useState(false);
  const [browseError, setBrowseError] = useState<string | null>(null);

  const loadBrowse = useCallback(async (path?: string) => {
    setBrowseLoading(true);
    setBrowseError(null);
    try {
      const res = await browseDirectories(path);
      setBrowseCurrent(res.current);
      setBrowseParent(res.parent);
      setBrowseItems(res.items);
    } catch (err) {
      setBrowseError(err instanceof Error ? err.message : "Failed to browse directories");
    } finally {
      setBrowseLoading(false);
    }
  }, []);

  const openLister = useCallback(() => {
    setListerOpen(true);
    void loadBrowse(value || undefined);
  }, [loadBrowse, value]);

  const handleBrowse = useCallback(async () => {
    setPicking(true);
    setBrowseError(null);
    try {
      const res = await pickFolder(value || undefined);
      if (res.path) onChange(res.path);
    } catch (err) {
      if (isNativePickerUnavailable(err)) openLister();
      else setBrowseError(err instanceof Error ? err.message : "Could not open the folder picker");
    } finally {
      setPicking(false);
    }
  }, [onChange, openLister, value]);

  const id = `dir-${label.toLowerCase().replace(/[^a-z0-9]+/g, "-")}`;

  return (
    <div className="space-y-2">
      <label htmlFor={id} className="text-xs text-muted-foreground">{label}</label>
      <div className="flex items-center gap-2">
        <Input
          id={id}
          value={value}
          onChange={(event) => onChange(event.target.value)}
          placeholder="Choose a folder"
          className="font-mono text-xs"
        />
        <Button type="button" variant="secondary" onClick={() => void handleBrowse()} loading={picking}>
          <FolderOpen size={12} />
          Browse…
        </Button>
      </div>
      {!listerOpen && (
        <button type="button" className="text-[0.75rem] text-muted-foreground underline-offset-2 hover:underline" onClick={openLister}>
          Browse in app instead
        </button>
      )}
      {browseError && (
        <div className="flex items-center justify-between gap-2 text-xs text-red-500">
          <p>{browseError}</p>
          {listerOpen && (
            <Button type="button" size="sm" variant="outline" onClick={() => void loadBrowse(browseCurrent || value || undefined)} disabled={browseLoading}>
              Retry
            </Button>
          )}
        </div>
      )}
      {listerOpen && (
        <div className="rounded-md border border-border">
          <div className="flex items-center justify-between gap-2 border-b border-border px-3 py-1.5 text-xs">
            <span className="truncate font-mono text-muted-foreground" title={browseCurrent}>{browseCurrent || "~"}</span>
            <div className="flex shrink-0 items-center gap-1.5">
              <Button type="button" size="sm" variant="secondary" onClick={() => onChange(browseCurrent)} disabled={!browseCurrent || browseLoading}>
                Use this folder
              </Button>
              <Button type="button" size="sm" variant="ghost" onClick={() => setListerOpen(false)}>
                Close
              </Button>
            </div>
          </div>
          <div className="max-h-48 overflow-y-auto divide-y divide-border">
            {browseParent !== null && (
              <button
                type="button"
                className="w-full text-left px-3 py-1.5 text-xs text-muted-foreground hover:bg-accent/50"
                onClick={() => void loadBrowse(browseParent)}
                disabled={browseLoading}
              >
                .. (up one folder)
              </button>
            )}
            {browseLoading ? (
              <p className="px-3 py-2 text-xs text-muted-foreground">Loading...</p>
            ) : browseItems.length === 0 ? (
              <p className="px-3 py-2 text-xs text-muted-foreground">No subfolders</p>
            ) : (
              browseItems.map((item) => (
                <div key={item.path} className="flex items-center justify-between gap-2 px-3 py-1.5 text-xs">
                  <button
                    type="button"
                    className="flex-1 min-w-0 text-left truncate hover:text-foreground text-muted-foreground"
                    onClick={() => void loadBrowse(item.path)}
                  >
                    {item.name}
                  </button>
                  <div className="flex items-center gap-1.5 shrink-0">
                    {item.isGitRepo && (
                      <span className="flex items-center gap-1 text-[0.75rem] text-green-500">
                        <GitBranch size={10} /> git
                      </span>
                    )}
                    <Button
                      type="button"
                      size="sm"
                      variant="secondary"
                      onClick={() => onChange(item.path)}
                      disabled={value === item.path}
                    >
                      {value === item.path ? "Selected" : "Use"}
                    </Button>
                  </div>
                </div>
              ))
            )}
          </div>
        </div>
      )}
    </div>
  );
}
