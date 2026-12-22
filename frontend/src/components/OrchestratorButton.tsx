import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { Crown } from "lucide-react";
import { toast } from "sonner";
import { useStore } from "../store";
import { startProjectCoordinator } from "../api/client";
import { scopedPath } from "../hooks/useScope";
import { isCoordinator } from "../lib/jobRole";
import { LIVE_STATES } from "../lib/jobStates";
import { Button } from "./ui/button";
import { Tooltip } from "./ui/tooltip";

/**
 * The project's orchestrator sits beside the work it coordinates rather than
 * on the board as another task. Opens the running orchestrator session, or starts one.
 */
export function OrchestratorButton({ projectId }: { projectId: string }) {
  const navigate = useNavigate();
  const [starting, setStarting] = useState(false);
  const coordinator = useStore((state) =>
    Object.values(state.jobs)
      .filter((job) => isCoordinator(job) && job.projectId === projectId && !job.archivedAt)
      .sort((a, b) => Date.parse(b.updatedAt) - Date.parse(a.updatedAt))[0],
  );
  const live = !!coordinator && LIVE_STATES.has(coordinator.state);
  const sessionUrl = (id: string) => `${scopedPath(projectId, "agents")}/${encodeURIComponent(id)}`;

  async function open() {
    if (coordinator) {
      navigate(sessionUrl(coordinator.id));
      return;
    }
    setStarting(true);
    try {
      const { jobId } = await startProjectCoordinator(projectId);
      navigate(sessionUrl(jobId));
    } catch (error) {
      toast.error(error instanceof Error ? error.message : String(error));
    } finally {
      setStarting(false);
    }
  }

  return (
    <Tooltip content={coordinator
      ? "Open the orchestrator that coordinates this project's work and surfaces its decisions"
      : "Start an orchestrator to coordinate this project's work, dependencies and decisions"}>
      <Button size="sm" variant="secondary" onClick={() => void open()} loading={starting}>
        <span className="relative inline-flex">
          <Crown size={14} aria-hidden="true" />
          {live && <span aria-hidden="true" className="absolute -right-1 -top-1 h-1.5 w-1.5 rounded-full bg-emerald-400" />}
        </span>
        {coordinator ? "Orchestrator" : "Start orchestrator"}
        {live && <span className="sr-only">(running)</span>}
      </Button>
    </Tooltip>
  );
}
