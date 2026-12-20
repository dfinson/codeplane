/**
 * Scale a pixel size designed against a 16px root to the current responsive root font size.
 * For libraries that only accept numeric pixel sizes (Monaco, xterm, Recharts).
 */
export function scaledPx(px: number): number {
  if (typeof document === "undefined") return px;
  const root = parseFloat(getComputedStyle(document.documentElement).fontSize);
  return Number.isFinite(root) && root > 0 ? Math.round((px * root) / 16) : px;
}
