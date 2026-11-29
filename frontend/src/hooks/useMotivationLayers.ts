/**
 * Hook: useMotivationLayers
 *
 * Fetches job-level motivation data and injects Monaco view zones
 * with "WHY THIS CHANGED" blocks after each changed symbol.
 */

import { useEffect, useRef, useState } from "react";
import { fetchJobMotivations } from "../api/client";
import type { DiffFileModel, FileMotivation, HunkMotivation, JobMotivationsResponse } from "../api/types";
import { editorHunkRanges } from "../lib/diffEditorLines";

/** Escape HTML special characters to prevent XSS when inserting into innerHTML. */
function escapeHtml(str: string): string {
  return str
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

interface ViewZoneLike {
  afterLineNumber: number;
  heightInPx: number;
  domNode: HTMLElement;
  suppressMouseDown: boolean;
}

interface ViewZoneAccessorLike {
  removeZone(id: string): void;
  addZone(zone: ViewZoneLike): string;
}

interface MotivationEditorLike {
  changeViewZones(callback: (accessor: ViewZoneAccessorLike) => void): void;
}

interface DiffEditorLike {
  getModifiedEditor(): MotivationEditorLike | null;
}

interface UseMotivationLayersOpts {
  jobId: string;
  file: DiffFileModel | undefined;
  enabled: boolean;
  editorRef: React.MutableRefObject<DiffEditorLike | null>;
  editorReady: boolean;
  /** If step-level motivations are already available, use those instead */
  stepFileMotivations?: Record<string, FileMotivation>;
  stepHunkMotivations?: Record<string, HunkMotivation>;
}

export function useMotivationLayers({
  jobId,
  file,
  enabled,
  editorRef,
  editorReady,
  stepFileMotivations,
  stepHunkMotivations,
}: UseMotivationLayersOpts) {
  const [jobMotivations, setJobMotivations] = useState<JobMotivationsResponse | null>(null);
  const viewZoneIdsRef = useRef<string[]>([]);

  // Fetch job-level motivations once (only if step-level not provided)
  useEffect(() => {
    if (stepFileMotivations) return;
    let cancelled = false;
    fetchJobMotivations(jobId)
      .then((res) => { if (!cancelled) setJobMotivations(res); })
      .catch(() => { if (!cancelled) setJobMotivations(null); });
    return () => { cancelled = true; };
  }, [jobId, stepFileMotivations]);

  // Inject view zones
  useEffect(() => {
    const editor = editorRef.current;
    if (!editor || !editorReady) return;
    const modifiedEditor = editor.getModifiedEditor();
    if (!modifiedEditor) return;

    modifiedEditor.changeViewZones((accessor: ViewZoneAccessorLike) => {
      viewZoneIdsRef.current.forEach((id: string) => accessor.removeZone(id));
      viewZoneIdsRef.current = [];

      if (!enabled || !file) return;

      // Determine which motivation source to use
      const fileMots = stepFileMotivations || jobMotivations?.fileMotivations || {};
      const hunkMots = stepHunkMotivations || jobMotivations?.hunkMotivations || {};

      // Collect motivation zones for this file
      const filePath = file.path;
      const zones: { afterLine: number; title: string; why: string }[] = [];

      // Editor lines, not file lines: the editor model is the hunks concatenated.
      const ranges = editorHunkRanges(file);

      // File-level motivation — place after the last line of the last hunk
      const fileMot = fileMots[filePath];
      if (fileMot && fileMot.why) {
        const lastRange = ranges[ranges.length - 1];
        if (lastRange) {
          zones.push({
            afterLine: lastRange.endLine,
            title: fileMot.title || "Why this changed",
            why: fileMot.why,
          });
        }
      }

      // Hunk-level motivations, keyed "<filePath>#<hunkKey>" — place after the hunk
      file.hunks.forEach((hunk, hi) => {
        const range = ranges[hi];
        if (!hunk.hunkKey || !range) return;
        const mot = hunkMots[`${filePath}#${hunk.hunkKey}`];
        if (mot && mot.why) {
          zones.push({
            afterLine: range.endLine,
            title: mot.title || "Why this changed",
            why: mot.why,
          });
        }
      });

      if (zones.length === 0) return;

      const newIds: string[] = [];
      for (const z of zones) {
        const domNode = document.createElement("div");
        domNode.className = "motivation-zone";
        domNode.innerHTML = `
          <div class="mot-label">${escapeHtml(z.title)}</div>
          <div class="mot-text">${escapeHtml(z.why)}</div>
        `;

        const textLines = Math.max(1, Math.ceil(z.why.length / 80));
        const heightInPx = 3 + (textLines * 20);

        const id = accessor.addZone({
          afterLineNumber: z.afterLine,
          heightInPx,
          domNode,
          suppressMouseDown: true,
        });
        newIds.push(id);
      }
      viewZoneIdsRef.current = newIds;
    });
  }, [file, enabled, editorReady, editorRef, jobMotivations, stepFileMotivations, stepHunkMotivations]);
}
