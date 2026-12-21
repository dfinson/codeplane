import { Suspense } from "react";
import { Link, Route, Routes, useSearchParams } from "react-router-dom";
import { Maximize2 } from "lucide-react";
import { useStore } from "../store";
import { Sheet } from "./ui/sheet";
import { Spinner } from "./ui/spinner";
import { lazyRetry } from "../lib/lazyRetry";

const JobDetailScreen = lazyRetry(() =>
  import("./JobDetailScreen").then((module) => ({ default: module.JobDetailScreen })),
);

/**
 * Contextual inspector: `?inspect=<jobId>` opens the full job view (live chat,
 * TOC, diffs, artifacts) beside the current screen so the board, filters and
 * scope stay in place. The job view itself is unchanged; it is rendered at a
 * virtual `/jobs/:jobId` location so its route params resolve as on the full page.
 */
export function JobInspector() {
  const [params, setParams] = useSearchParams();
  const jobId = params.get("inspect");
  const title = useStore((s) => (jobId ? s.jobs[jobId]?.title : null));

  const close = () => setParams((current) => {
    const next = new URLSearchParams(current);
    next.delete("inspect");
    return next;
  });

  if (!jobId) return null;
  return (
    <Sheet
      open
      onClose={close}
      title={<span className="block max-w-[40rem] truncate">{title || jobId}</span>}
      className="w-[min(72rem,94vw)] sm:w-[min(72rem,94vw)]"
      bodyClassName="p-0 overflow-y-auto md:overflow-hidden md:flex md:flex-col"
      headerActions={(
        <Link
          to={`/jobs/${encodeURIComponent(jobId)}`}
          className="inline-flex items-center gap-1.5 rounded-md px-2 py-1 text-xs text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
        >
          <Maximize2 size={12} />
          Open full page
        </Link>
      )}
    >
      <Suspense fallback={<div className="flex justify-center py-20"><Spinner size="lg" /></div>}>
        <Routes location={`/jobs/${encodeURIComponent(jobId)}`}>
          <Route path="/jobs/:jobId" element={<JobDetailScreen key={jobId} />} />
        </Routes>
      </Suspense>
    </Sheet>
  );
}
