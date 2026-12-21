import { Link, Outlet } from "react-router-dom";
import { AlertTriangle } from "lucide-react";
import { useProjects } from "../hooks/useProjects";
import { useScope } from "../hooks/useScope";
import { Button } from "./ui/button";
import { Spinner } from "./ui/spinner";

/**
 * Renders a project-scoped view only once the project's repositories are
 * known. Until then the scope has no repositories, and every scoped view
 * would show an empty project instead of its real contents.
 */
export function ProjectScopeGate() {
  const { status } = useScope();
  const { refetch } = useProjects();

  if (status === "loading") {
    return <div className="flex justify-center py-20"><Spinner size="lg" /></div>;
  }
  if (status === "error") {
    return (
      <div role="alert" className="flex flex-col items-center gap-3 py-16 text-center text-sm">
        <AlertTriangle size={20} className="text-destructive" aria-hidden="true" />
        <p className="text-foreground">Couldn't load this project.</p>
        <Button size="sm" variant="outline" onClick={() => void refetch()}>Retry</Button>
      </div>
    );
  }
  if (status === "missing") {
    return (
      <div className="flex flex-col items-center gap-3 py-16 text-center">
        <h1 className="text-lg font-semibold text-foreground">Project not found</h1>
        <Link to="/projects" className="text-sm text-primary hover:underline">Go to Projects</Link>
      </div>
    );
  }
  return <Outlet />;
}
