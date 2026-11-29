/**
 * Cross-platform path helpers.
 *
 * Paths returned by the backend reflect the server's OS: POSIX paths use "/"
 * as the separator, but on Windows `pathlib.Path` renders absolute paths with
 * "\" (e.g. "C:\\Users\\dave\\myrepo"). Naively doing `path.split("/").pop()`
 * to get a display name is a no-op on those paths, since there's no "/" to
 * split on — the full path leaks into the UI instead of just the leaf name.
 */

/** True when two diff paths name the same file, tolerating a relative vs. prefixed form. */
export function diffPathsMatch(a: string, b: string): boolean {
  const na = a.replace(/\\/g, "/");
  const nb = b.replace(/\\/g, "/");
  return na === nb || na.endsWith(`/${nb}`) || nb.endsWith(`/${na}`);
}

/**
 * Find `target` among diff paths. An exact match wins; otherwise the partial
 * match covering the most of the path wins, and a tie at the top is ambiguous.
 */
export function findDiffPath(paths: readonly string[], target: string): { index: number; ambiguous: boolean } {
  const nt = target.replace(/\\/g, "/");
  const exact = paths.findIndex((p) => p.replace(/\\/g, "/") === nt);
  if (exact >= 0) return { index: exact, ambiguous: false };
  let best = -1;
  let bestScore = -1;
  let tied = false;
  paths.forEach((p, i) => {
    if (!diffPathsMatch(p, target)) return;
    const score = Math.min(p.replace(/\\/g, "/").length, nt.length);
    if (score > bestScore) {
      best = i;
      bestScore = score;
      tied = false;
    } else if (score === bestScore) {
      tied = true;
    }
  });
  if (best < 0) return { index: -1, ambiguous: false };
  return tied ? { index: -1, ambiguous: true } : { index: best, ambiguous: false };
}

/** Return the final path segment, splitting on both "/" and "\". */
export function pathBasename(path: string | null | undefined): string {
  if (!path) return "";
  const parts = path.split(/[/\\]/).filter(Boolean);
  return parts.length > 0 ? (parts[parts.length - 1] ?? path) : path;
}
