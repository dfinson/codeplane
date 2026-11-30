import { useEffect, useState } from "react";
import { fetchCancelPreview } from "../api/client";
import type { CancelPreviewResponse } from "../api/types";
import { StateBadge } from "./StateBadge";

interface CancelCascadePreviewProps {
  jobId: string;
  /** Fetch only while the confirm dialog is open, so each opening shows the current tree. */
  open: boolean;
}

type PreviewState =
  | { status: "loading" }
  | { status: "error" }
  | { status: "ready"; preview: CancelPreviewResponse };

/** Lists the active child jobs that cancelling this job will also cancel. */
export function CancelCascadePreview({ jobId, open }: CancelCascadePreviewProps) {
  const [state, setState] = useState<PreviewState>({ status: "loading" });

  useEffect(() => {
    if (!open) {
      setState({ status: "loading" });
      return;
    }
    let cancelled = false;
    setState({ status: "loading" });
    fetchCancelPreview(jobId)
      .then((preview) => {
        if (!cancelled) setState({ status: "ready", preview });
      })
      .catch(() => {
        if (!cancelled) setState({ status: "error" });
      });
    return () => { cancelled = true; };
  }, [jobId, open]);

  if (state.status === "loading") {
    return <p className="text-sm text-muted-foreground">Checking for active child jobs…</p>;
  }
  if (state.status === "error") {
    return (
      <p role="alert" className="text-sm text-amber-500">
        Couldn't check for child jobs. Any active child jobs will still be canceled with this one.
      </p>
    );
  }

  const { cascade } = state.preview;
  if (cascade.length === 0) {
    return <p className="text-sm text-muted-foreground">No active child jobs will be affected.</p>;
  }
  return (
    <div className="space-y-2">
      <p className="text-sm font-medium">
        {cascade.length === 1
          ? "1 active child job will also be canceled:"
          : `${cascade.length} active child jobs will also be canceled:`}
      </p>
      <ul aria-label="Child jobs that will also be canceled" className="max-h-48 space-y-1 overflow-y-auto">
        {cascade.map((node) => (
          <li
            key={node.id}
            className="flex items-center gap-2 text-sm"
            style={{ paddingLeft: `${Math.max(0, node.depth - 1) * 12}px` }}
          >
            <StateBadge state={node.state} />
            <span className="truncate">{node.title || node.id}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}
