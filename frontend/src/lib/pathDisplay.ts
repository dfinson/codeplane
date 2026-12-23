export interface RepositoryPathDisplay {
  display: string;
  raw: string;
}

interface NormalizedPath {
  value: string;
  absolute: boolean;
  windows: boolean;
  escaped: boolean;
}

function normalizePath(raw: string): NormalizedPath {
  const slashed = raw.replace(/\\/g, "/");
  const windowsDrive = /^[A-Za-z]:\//.test(slashed);
  const windowsUnc = slashed.startsWith("//");
  const windows = windowsDrive || windowsUnc;
  const absolute = windows || slashed.startsWith("/");
  const prefix = windowsDrive ? slashed.slice(0, 2).toUpperCase() : windowsUnc ? "//" : absolute ? "/" : "";
  const remainder = windowsDrive ? slashed.slice(2) : windowsUnc ? slashed.slice(2) : absolute ? slashed.slice(1) : slashed;
  const segments: string[] = [];
  let escaped = false;

  for (const segment of remainder.split("/")) {
    if (!segment || segment === ".") continue;
    if (segment === "..") {
      if (segments.length === 0) {
        escaped = true;
      } else {
        segments.pop();
      }
      continue;
    }
    segments.push(segment);
  }

  const joined = segments.join("/");
  const value = windowsDrive ? `${prefix}/${joined}` : windowsUnc ? `${prefix}${joined}` : absolute ? `/${joined}` : joined;
  return { value: value.replace(/\/$/, ""), absolute, windows, escaped };
}

export function repositoryRelativePath(rawPath: string, worktreeRoot?: string | null): string | null {
  if (!rawPath) return null;
  const candidate = normalizePath(rawPath);
  if (candidate.escaped) return null;
  if (!candidate.absolute) return candidate.value || ".";
  if (!worktreeRoot) return null;

  const root = normalizePath(worktreeRoot);
  if (!root.absolute || root.escaped || root.windows !== candidate.windows) return null;
  const candidateForCompare = candidate.windows ? candidate.value.toLowerCase() : candidate.value;
  const rootForCompare = root.windows ? root.value.toLowerCase() : root.value;
  if (candidateForCompare === rootForCompare) return ".";
  const boundary = rootForCompare === "/" ? "/" : `${rootForCompare}/`;
  if (!candidateForCompare.startsWith(boundary)) return null;
  return candidate.value.slice(boundary.length) || ".";
}

export function repositoryPathDisplay(
  rawPath: string,
  worktreeRoot?: string | null,
): RepositoryPathDisplay | null {
  const relative = repositoryRelativePath(rawPath, worktreeRoot);
  return relative == null ? null : { display: relative, raw: rawPath };
}

function leafName(path: string): string {
  const parts = path.split(/[/\\]+/).filter(Boolean);
  return parts[parts.length - 1] ?? path;
}

/**
 * A path as it may appear in the UI: relative to the worktree when inside it,
 * otherwise only its final segment. Never the absolute path.
 */
export function displayPath(rawPath: string | null | undefined, worktreeRoot?: string | null): string {
  if (!rawPath) return "";
  const collapsed = rawPath.replace(/\\+/g, "/");
  const relative = repositoryRelativePath(collapsed, worktreeRoot?.replace(/\\+/g, "/"));
  return relative && relative !== "." ? relative : leafName(collapsed);
}

// Windows drive paths (including JSON-escaped backslashes) and POSIX paths under a
// filesystem root. Other slash-led text such as API routes (`/api/jobs/1`) is left alone.
const POSIX_ROOTS = "home|Users|tmp|var|private|etc|opt|usr|mnt|media|root|srv|workspace|workspaces|Volumes|nix|run|data|app|build|code|src";
const ABSOLUTE_PATH = new RegExp(
  "(?:\\b[A-Za-z]:(?:\\\\+|/)[^\\s\"'`<>|*?,;]*)" +
    `|(?:(?<=^|[\\s"'\`=([{,])/(?:${POSIX_ROOTS})(?:/[^\\s"'\`<>|*?,;]*)+)`,
  "g",
);

function pathRewriter(worktreeRoot?: string | null) {
  return (match: string) => {
    const trailing = /[.)\]}:]+$/.exec(match)?.[0] ?? "";
    const path = trailing ? match.slice(0, -trailing.length) : match;
    return displayPath(path, worktreeRoot) + trailing;
  };
}

type PathReplacer = (match: string) => string;

function replaceWorktreePaths(text: string, worktreeRoot: string | null | undefined, replacer: (rewrite: PathReplacer) => PathReplacer): string {
  if (!text || !worktreeRoot) return text;
  const root = normalizePath(worktreeRoot);
  if (!root.absolute || root.escaped) return text;
  const rewrite = replacer(pathRewriter(worktreeRoot));
  const variants = root.windows ? [root.value, root.value.replace(/\//g, "\\"), root.value.replace(/\//g, "\\\\")] : [root.value];
  let result = text;
  for (const variant of variants) {
    const escaped = variant.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    // The leading boundary keeps a matching substring inside a URL or longer path untouched.
    result = result.replace(
      new RegExp(`(?<![\\w.~:/\\\\-])${escaped}(?![\\w.-])(?:[\\\\/][^\\s"'\`<>|*?,;]*)?`, root.windows ? "gi" : "g"),
      rewrite,
    );
  }
  return result;
}

/**
 * Rewrite only paths under the job's worktree, leaving every other path alone.
 * Use for file contents, where other absolute paths (a `#!/usr/bin/env` line,
 * a configured install location) are part of the file and must stay verbatim.
 */
export function hideWorktreeRoot(text: string, worktreeRoot?: string | null): string {
  return replaceWorktreePaths(text, worktreeRoot, (rewrite) => rewrite);
}

/** Rewrite every absolute path inside free text with {@link displayPath}. Use for tool output and prose. */
export function hideAbsolutePaths(text: string, worktreeRoot?: string | null): string {
  if (!text) return text;
  return hideWorktreeRoot(text, worktreeRoot).replace(ABSOLUTE_PATH, pathRewriter(worktreeRoot));
}

export interface TextSegment {
  text: string;
  /** The verbatim path when this segment is a shortened absolute path. */
  raw?: string;
}

/**
 * Split free text into plain runs and shortened absolute paths, keeping each
 * original path so the UI can offer it in a tooltip.
 */
export function splitAbsolutePaths(text: string, worktreeRoot?: string | null): TextSegment[] {
  if (!text) return [{ text }];
  const found: TextSegment[] = [];
  const collect = (rewrite: PathReplacer): PathReplacer => (match) => {
    const display = rewrite(match);
    if (display === match) return match;
    const trailing = /[.)\]}:]+$/.exec(match)?.[0] ?? "";
    found.push({ text: display.slice(0, display.length - trailing.length), raw: match.slice(0, match.length - trailing.length) });
    return `\uE000${found.length - 1}\uE001${trailing}`;
  };
  const marked = replaceWorktreePaths(text, worktreeRoot, collect).replace(ABSOLUTE_PATH, collect(pathRewriter(worktreeRoot)));
  if (found.length === 0) return [{ text }];
  const segments: TextSegment[] = [];
  // Private-use code points mark where each shortened path sits in the rewritten text.
  for (const part of marked.split(/(\uE000\d+\uE001)/)) {
    const ref = /^\uE000(\d+)\uE001$/.exec(part);
    const hit = ref ? found[Number(ref[1])] : undefined;
    if (hit) segments.push(hit);
    else if (part) segments.push({ text: part });
  }
  return segments;
}

/** Deep-copy a JSON value with {@link hideAbsolutePaths} applied to every string. */
export function hideAbsolutePathsDeep<T>(value: T, worktreeRoot?: string | null): T {
  if (typeof value === "string") return hideAbsolutePaths(value, worktreeRoot) as T;
  if (Array.isArray(value)) return value.map((v) => hideAbsolutePathsDeep(v, worktreeRoot)) as T;
  if (value && typeof value === "object") {
    return Object.fromEntries(
      Object.entries(value as Record<string, unknown>).map(([k, v]) => [k, hideAbsolutePathsDeep(v, worktreeRoot)]),
    ) as T;
  }
  return value;
}
